"""Project command hooks, opt-in and fail-closed.

`.fathom/hooks.json` maps events to shell commands. Each command receives one JSON
object on stdin and may answer with `allow`, `ask` or `deny`, plus optional
rewritten arguments. Hook commands may only narrow what the policy allows:
`allow` never bypasses a policy denial or an `.env`/private-key wall, `deny`
always wins, and a broken blocking hook blocks the action instead of being
ignored.

Events (a deterministic subset of Claude Code's set):

* ``PreToolUse``/``PostToolUse``: matcher is the tool name; can rewrite args,
  ask or deny.
* ``UserPromptSubmit``: runs before the model sees the message; plain stdout
  becomes bounded context, ``deny``/exit 2 refuses the turn without calling the
  model.
* ``Stop``: runs when the model is about to finish; ``deny`` (or exit 2) forces
  one more turn, once per run, so a hook cannot loop forever.
* ``SubagentStop``: matcher is the subagent role; ``deny`` marks the subagent
  result as blocked.
* ``SessionStart``: runs once per session, before its first turn; stdout becomes
  context for that first turn. It cannot block, so a broken hook never kills
  the session.
"""

from __future__ import annotations

import fnmatch
import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.security.redact import redact_secrets
from core.security.runner import run_argv, run_command

EVENTS = (
    "PreToolUse",
    "PostToolUse",
    "UserPromptSubmit",
    "Stop",
    "SubagentStop",
    "SessionStart",
    "PreCompact",
    "SessionEnd",
    "Notification",
)
TOOL_EVENTS = ("PreToolUse", "PostToolUse")
# A hook that crashes here blocks the action (fail closed). Stop/SubagentStop
# failures are only recorded, like Claude Code's non-2 exit codes. PreCompact is
# blocking too: a broken hook must not silently rewrite the conversation.
BLOCKING_EVENTS = ("PreToolUse", "UserPromptSubmit", "PreCompact")
CONTEXT_EVENTS = ("UserPromptSubmit", "SessionStart", "PreCompact")
# These filter by `matcher`: tool name, subagent role or compact/end trigger.
MATCHED_EVENTS = TOOL_EVENTS + ("SubagentStop", "PreCompact", "SessionEnd")
ACTIONS = {"allow", "ask", "deny"}
HOOK_FILE = os.path.join(".fathom", "hooks.json")
MAX_HOOKS = 20
MAX_TIMEOUT_SEC = 15
MAX_OUTPUT_CHARS = 4096
MAX_CONTEXT_CHARS = 2000


@dataclass
class HookResult:
    decision: str = ""
    reason: str = ""
    arguments: Optional[Dict[str, Any]] = None
    context: str = ""
    ran: int = 0
    errors: List[str] = field(default_factory=list)

    @property
    def denied(self) -> bool:
        return self.decision == "deny"

    @property
    def asked(self) -> bool:
        return self.decision == "ask"


@dataclass
class _Hook:
    event: str
    matcher: str
    command: str
    timeout_sec: int
    argv: List[str] = field(default_factory=list)
    url: str = ""
    allow_local: bool = False


def _matches(matcher: str, tool: str) -> bool:
    for part in str(matcher or "*").split("|"):
        candidate = part.strip() or "*"
        if fnmatch.fnmatchcase(tool, candidate):
            return True
    return False


class HookRunner:
    def __init__(self, root: str, enabled: bool = False, config_path: str = "", host_check=None):
        self.root = os.path.realpath(os.path.abspath(root))
        self.enabled = bool(enabled)
        self.config_path = config_path
        self.path = config_path or os.path.join(self.root, HOOK_FILE)
        # Set by the orchestrator: the project's network allowlist, when it has one.
        self.host_check = host_check
        self.sent_http = 0
        self.hooks: Dict[str, List[_Hook]] = {event: [] for event in EVENTS}
        self.load_error = ""
        self.errors: List[str] = []
        self.reload()

    # ── Configuration ────────────────────────────────────────────────
    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self.reload()

    def set_root(self, root: str) -> str:
        """Follow the project: hooks are read from, and run inside, the new folder."""
        self.root = os.path.realpath(os.path.abspath(root))
        if not self.config_path:
            self.path = os.path.join(self.root, HOOK_FILE)
        self.reload()
        return self.root

    def reload(self) -> None:
        self.hooks = {event: [] for event in EVENTS}
        self.errors = []
        self.load_error = ""
        if not self.enabled:
            return
        try:
            real = os.path.realpath(self.path)
            if os.path.commonpath([self.root, real]) != self.root:
                self.load_error = "hooks.json fuera del workspace."
                return
            if not os.path.isfile(real):
                return
            if os.path.getsize(real) > 64_000:
                self.load_error = "hooks.json demasiado grande."
                return
            with open(real, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception as exc:
            self.load_error = f"No se pudo leer hooks.json: {type(exc).__name__}"
            return

        raw = data.get("hooks") if isinstance(data, dict) and isinstance(data.get("hooks"), dict) else data
        if not isinstance(raw, dict):
            self.load_error = "hooks.json debe ser un objeto con eventos como 'PreToolUse'."
            return
        unknown = sorted(key for key in raw if str(key) not in EVENTS)
        if unknown:
            # A typo here means the hook never runs; say it instead of staying quiet.
            self.errors.append(
                "eventos desconocidos en hooks.json (se ignoran): " + ", ".join(unknown[:8])
            )
        for event in EVENTS:
            entries = raw.get(event)
            if not isinstance(entries, list):
                continue
            for item in entries[:MAX_HOOKS]:
                if not isinstance(item, dict):
                    continue
                raw_url = str(item.get("url") or "").strip()
                raw_command = item.get("command")
                argv: List[str] = []
                if isinstance(raw_command, list):
                    argv = [str(piece) for piece in raw_command if str(piece).strip()]
                    command = " ".join(argv)
                else:
                    command = str(raw_command or "").strip()
                if raw_url and command:
                    self.errors.append(f"{event}: un hook no puede tener command y url a la vez.")
                    continue
                if raw_url:
                    try:
                        from core.tools.web import validate_hook_url

                        raw_url = validate_hook_url(
                            raw_url, bool(item.get("allow_local")), self.host_check
                        )
                    except Exception as exc:
                        self.errors.append(f"{event}: url de hook rechazada: {str(exc)[:160]}")
                        continue
                    command = ""
                elif not command or len(command) > 1000:
                    self.errors.append(f"{event}: comando vacío o demasiado largo.")
                    continue
                try:
                    timeout = int(item.get("timeout_sec", 10) or 10)
                except (TypeError, ValueError):
                    timeout = 10
                self.hooks[event].append(
                    _Hook(
                        event=event,
                        matcher=str(item.get("matcher", "*")).strip() or "*",
                        command=command,
                        timeout_sec=max(1, min(timeout, MAX_TIMEOUT_SEC)),
                        argv=argv,
                        url=raw_url,
                        allow_local=bool(item.get("allow_local")),
                    )
                )

    def describe(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "path": self.path,
            "hooks": {event: len(items) for event, items in self.hooks.items()},
            "http": sum(1 for items in self.hooks.values() for hook in items if hook.url),
            "enviados": self.sent_http,
            "error": self.load_error,
            "warnings": list(self.errors),
        }

    # ── Execution ────────────────────────────────────────────────────
    def pre(self, tool: str, arguments: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> HookResult:
        return self._run_event("PreToolUse", tool, arguments, context)

    def post(self, tool: str, arguments: Dict[str, Any], observation: Dict[str, Any]) -> HookResult:
        payload_context = {"observation": observation}
        return self._run_event("PostToolUse", tool, arguments, payload_context)

    def prompt(self, text: str, session_id: str = "") -> HookResult:
        return self._run_event(
            "UserPromptSubmit", "", {"prompt": text}, {"session_id": session_id}
        )

    def stop(self, final_text: str, session_id: str = "") -> HookResult:
        return self._run_event(
            "Stop", "", {"final": final_text}, {"session_id": session_id}
        )

    def subagent_stop(self, role: str, summary: str, session_id: str = "") -> HookResult:
        return self._run_event(
            "SubagentStop", role, {"summary": summary}, {"session_id": session_id}
        )

    def session_start(self, session_id: str = "") -> HookResult:
        return self._run_event("SessionStart", "", {}, {"session_id": session_id})

    def pre_compact(
        self, session_id: str = "", trigger: str = "manual", removed: int = 0
    ) -> HookResult:
        """Ask before a conversation is compacted.

        The matcher is the trigger (`manual`/`auto`), `deny` cancels the
        compaction, and anything the hook prints on stdout is kept as durable
        context: it goes into the summary the next turns read.
        """
        return self._run_event(
            "PreCompact",
            str(trigger or "manual").strip().lower(),
            {"messages_removed": max(0, int(removed))},
            {"session_id": session_id},
        )

    def session_end(self, session_id: str = "", trigger: str = "shutdown") -> HookResult:
        """Cleanup notice when Nova closes. A failing hook never blocks a shutdown."""
        return self._run_event(
            "SessionEnd", str(trigger or "shutdown"), {}, {"session_id": session_id}
        )

    def notification(self, message: str, session_id: str = "") -> HookResult:
        """Informational event: desktop notifications, logs, whatever the project wants."""
        return self._run_event(
            "Notification", "", {"message": str(message or "")[:400]}, {"session_id": session_id}
        )

    def run(self, event: str, tool: str = "", arguments: Optional[Dict[str, Any]] = None,
            context: Optional[Dict[str, Any]] = None) -> HookResult:
        if event not in EVENTS:
            return HookResult(errors=[f"evento desconocido: {event}."])
        return self._run_event(event, tool, arguments or {}, context)

    def _run_event(
        self,
        event: str,
        tool: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]],
    ) -> HookResult:
        result = HookResult()
        if not self.enabled:
            return result
        blocking = event in BLOCKING_EVENTS
        accepts_context = event in CONTEXT_EVENTS
        current = dict(arguments or {})
        ask = False
        ask_reason = ""
        contexts: List[str] = []
        context_chars = 0
        for hook in self.hooks.get(event, []):
            if event in MATCHED_EVENTS and not _matches(hook.matcher, tool):
                continue
            outcome = self._invoke(hook, tool, current, context, accepts_context)
            result.ran += 1
            if outcome.check_failed:
                result.errors.append(outcome.reason)
                if blocking:
                    return HookResult(
                        decision="deny",
                        reason=f"El hook {event} falló y se bloqueó la acción: {outcome.reason}",
                        ran=result.ran,
                        errors=result.errors,
                    )
                continue
            if outcome.arguments is not None:
                current = outcome.arguments
                result.arguments = current
            if outcome.decision == "deny":
                result.decision = "deny"
                result.reason = outcome.reason or "acción denegada por un hook."
                result.arguments = current
                return result
            if outcome.decision == "ask":
                if event in TOOL_EVENTS:
                    if not ask:
                        ask = True
                        ask_reason = outcome.reason
                else:
                    # UserPromptSubmit/Stop have no interactive approval channel:
                    # fail closed instead of silently ignoring the request.
                    return HookResult(
                        decision="deny",
                        reason=(
                            f"El hook {event} pidió confirmación, pero ese evento no admite "
                            f"aprobación interactiva: {outcome.reason or 'revisión humana'}"
                        ),
                        ran=result.ran,
                        errors=result.errors,
                    )
            if outcome.context and context_chars < MAX_CONTEXT_CHARS:
                piece = outcome.context[: MAX_CONTEXT_CHARS - context_chars]
                contexts.append(piece)
                context_chars += len(piece)
        if ask:
            result.decision = "ask"
            result.reason = ask_reason or "un hook pide confirmación humana."
        result.context = "\n\n".join(contexts)
        return result

    def _invoke(
        self,
        hook: _Hook,
        tool: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]],
        accepts_context: bool = False,
    ):
        payload = {
            "event": hook.event,
            "tool": tool,
            "arguments": arguments,
            "cwd": self.root,
        }
        if context:
            payload.update({key: value for key, value in context.items() if key != "arguments"})
        try:
            stdin_text = json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError):
            return _Outcome(check_failed=True, reason="argumentos no serializables.")
        if hook.url:
            return self._invoke_http(hook, stdin_text)
        try:
            if hook.argv:
                command_result = run_argv(
                    hook.argv,
                    self.root,
                    timeout=hook.timeout_sec,
                    max_output=MAX_OUTPUT_CHARS,
                    stdin_text=stdin_text,
                )
            else:
                command_result = run_command(
                    hook.command,
                    self.root,
                    timeout=hook.timeout_sec,
                    max_output=MAX_OUTPUT_CHARS,
                    stdin_text=stdin_text,
                )
        except Exception as exc:
            return _Outcome(check_failed=True, reason=f"no se pudo ejecutar: {type(exc).__name__}")
        if command_result.timed_out:
            return _Outcome(check_failed=True, reason=f"timeout tras {hook.timeout_sec}s.")
        output = redact_secrets(command_result.output or "").strip()
        if command_result.returncode == 2:
            return _Outcome(decision="deny", reason=output[:300] or "denegado por el hook (exit 2).")
        if command_result.returncode != 0:
            return _Outcome(
                check_failed=True,
                reason=f"exit {command_result.returncode}: {output[:200] or 'sin salida'}",
            )
        if not output:
            return _Outcome()
        decision, reason, rewritten, extra_context = self._parse_output(
            output, allow_plain_context=accepts_context
        )
        if decision is None and reason and not extra_context:
            return _Outcome(check_failed=True, reason=reason)
        return _Outcome(
            decision=decision or "",
            reason=reason,
            arguments=rewritten,
            context=extra_context,
        )

    def _invoke_http(self, hook: _Hook, stdin_text: str) -> "_Outcome":
        """POST the event to a project webhook and read its verdict from the body.

        The payload is redacted before it leaves the machine: a hook endpoint is
        a third party, and a key that appeared in the tool arguments must not
        travel with it.
        """
        from core.tools.web import post_json

        try:
            body = redact_secrets(stdin_text)[:MAX_OUTPUT_CHARS]
            status, text = post_json(hook.url, body, timeout=hook.timeout_sec)
        except Exception as exc:
            detail = redact_secrets(str(exc) or type(exc).__name__)
            return _Outcome(check_failed=True, reason=f"fallo el hook HTTP: {detail[:160]}")
        self.sent_http += 1
        output = redact_secrets(text or "").strip()
        if not 200 <= status < 300:
            return _Outcome(
                check_failed=True,
                reason=f"el hook HTTP respondió {status}: {output[:180] or 'sin cuerpo'}",
            )
        if status == 204 or not output:
            return _Outcome()
        decision, reason, rewritten, extra_context = self._parse_output(
            output, allow_plain_context=hook.event in CONTEXT_EVENTS
        )
        if decision is None and reason and not extra_context:
            return _Outcome(check_failed=True, reason=f"cuerpo inválido del hook HTTP: {reason}")
        return _Outcome(
            decision=decision or "",
            reason=reason,
            arguments=rewritten,
            context=extra_context,
        )

    @staticmethod
    def _parse_output(output: str, allow_plain_context: bool = False):
        """Return (decision|None, reason, rewritten arguments, context)."""
        text = output.strip()
        if text.startswith("{"):
            try:
                data = json.loads(text)
            except ValueError:
                return None, "salida JSON inválida.", None, ""
            if not isinstance(data, dict):
                return None, "la salida JSON debe ser un objeto.", None, ""
            decision = str(data.get("decision") or data.get("action") or "").strip().lower()
            if decision == "block":  # Claude Code's Stop/SubagentStop spelling
                decision = "deny"
            reason = str(data.get("reason") or "").strip()[:400]
            arguments = data.get("arguments") or data.get("updated_arguments")
            if arguments is not None and not isinstance(arguments, dict):
                return None, "los argumentos reescritos deben ser un objeto.", None, ""
            if decision and decision not in ACTIONS:
                return None, f"decisión desconocida: {decision}.", None, ""
            context = data.get("context") or data.get("additional_context") or ""
            if not isinstance(context, str):
                return None, "el contexto del hook debe ser texto.", None, ""
            return (decision or None), reason, arguments, context.strip()[:MAX_CONTEXT_CHARS]
        head, _, tail = text.partition(" ")
        decision = head.strip().lower().rstrip(":.")
        if decision not in ACTIONS:
            if allow_plain_context:
                return None, "", None, text[:MAX_CONTEXT_CHARS]
            return None, f"salida no reconocida: {text[:120]}", None, ""
        return decision, tail.strip()[:400], None, ""


@dataclass
class _Outcome:
    decision: str = ""
    reason: str = ""
    arguments: Optional[Dict[str, Any]] = None
    context: str = ""
    check_failed: bool = False

