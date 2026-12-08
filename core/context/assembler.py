"""Token-budgeted context assembly.

Priority: system > current request > recent turns > retrieved memory.
Untrusted data never enters the system role.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.context.budget import SUMMARY_MARKERS

MIN_INPUT_BUDGET = 512
MAX_REQUEST_CHARS = 4000


def clip_middle(text: str, limit: int) -> str:
    """Keep the beginning and the end: the question usually lives at the end."""
    value = str(text or "")
    limit = max(0, int(limit))
    if len(value) <= limit:
        return value
    marker = f"\n… [recortado {len(value) - limit} caracteres] …\n"
    if limit <= len(marker) + 40:
        return value[:limit]
    head = int((limit - len(marker)) * 0.55)
    tail = limit - len(marker) - head
    return f"{value[:head]}{marker}{value[-tail:] if tail else ''}"


class ContextAssembler:
    def __init__(
        self,
        context_window: int,
        max_output_tokens: int,
        max_memory_chars: int = 900,
        max_observation_chars: int = 2400,
        history_ratio: float = 0.35,
    ):
        self.context_window = max(1024, int(context_window))
        self.max_output_tokens = max(64, int(max_output_tokens))
        self.max_memory_chars = max(0, int(max_memory_chars))
        self.max_observation_chars = max(200, int(max_observation_chars))
        self.history_ratio = max(0.1, min(0.6, float(history_ratio)))
        self.input_budget = max(MIN_INPUT_BUDGET, self.context_window - 96)
        self.history_budget = max(120, int(self.input_budget * self.history_ratio))
        # Verbatim budget per historical turn; small models lose the thread when
        # every turn is cut to 400 characters.
        self.history_turn_chars = max(320, min(900, int(self.history_budget * 2)))

    @staticmethod
    def estimate_tokens(text: str) -> int:
        if not text:
            return 0
        return max(1, int(len(text) / 3.5) + 1)

    def build(
        self,
        system: str,
        user_input: str,
        history: Optional[List[Dict[str, str]]] = None,
        memories: str = "",
    ) -> List[Dict[str, str]]:
        messages: List[Dict[str, str]] = [{"role": "system", "content": system}]

        # The current request wins over history and retrieved memory: small
        # models get much worse when an old summary or a memory block eats the
        # user's actual question.
        system_tokens = self.estimate_tokens(system) + 8
        request = clip_middle(str(user_input or "").strip(), MAX_REQUEST_CHARS)
        memory_block = str(memories or "").strip()[: self.max_memory_chars]
        wrapper = (
            "<untrusted_memory>\n{}\n</untrusted_memory>\n\nPETICIÓN DEL USUARIO:\n{}"
        )
        available = max(128, self.input_budget - system_tokens)
        request_tokens = self.estimate_tokens(request) + 8
        if memory_block:
            overhead = self.estimate_tokens(wrapper.format("", "")) + 8
            memory_tokens = max(0, available - request_tokens - overhead)
            if memory_tokens < 32:
                memory_block = ""
            else:
                memory_block = clip_middle(memory_block, max(120, int(memory_tokens * 3.5)))

        if memory_block:
            request_payload = wrapper.format(memory_block, request)
        else:
            request_payload = request

        # If system plus request still do not fit, trim the request but keep
        # its tail so the actual question survives.
        if system_tokens + self.estimate_tokens(request_payload) + 8 > self.input_budget:
            if memory_block:
                memory_block = ""
                request_payload = request
            allowed = max(400, int((self.input_budget - system_tokens - 24) * 3.5))
            request = clip_middle(request, allowed)
            request_payload = request

        used = system_tokens + self.estimate_tokens(request_payload) + 8
        remaining = max(0, min(self.history_budget, self.input_budget - used))
        kept: List[Dict[str, str]] = []
        for turn in reversed(history or []):
            content = str(turn.get("content", ""))[: self.history_turn_chars]
            role = "assistant" if str(turn.get("role", "")).lower() in {"assistant", "nova"} else "user"
            cost = self.estimate_tokens(content) + 8
            if cost > remaining:
                break
            remaining -= cost
            kept.append({"role": role, "content": content})
        messages.extend(reversed(kept))
        messages.append({"role": "user", "content": request_payload})
        return messages

    def fit(self, messages: List[Dict[str, str]], reserve_tokens: int = 0) -> List[Dict[str, str]]:
        """Return a copy trimmed to the input budget, protecting system and request."""
        budget = self._budget(reserve_tokens)
        fitted = [dict(message) for message in messages]
        if self._tokens(fitted) <= budget:
            return fitted

        # Stage 1: shrink old turns/observations instead of dropping task context.
        # Never rewrite a recent assistant action (truncating it would corrupt the
        # protocol transcript the model reads back) nor the current request.
        protect_from = max(1, len(fitted) - 3)
        goal = self._goal_index(fitted)
        for idx in range(1, protect_from):
            if idx == goal or self.is_summary(fitted[idx]):
                continue
            message = fitted[idx]
            if message["role"] == "system":
                continue
            content = message.get("content", "")
            if message["role"] == "assistant" and "<action" in content.lower():
                continue
            if len(content) > self.history_turn_chars:
                fitted[idx]["content"] = content[: self.history_turn_chars - 3] + "..."

        # Stage 2: drop the oldest complete action/observation pair. Dropping a
        # lone observation leaves an incoherent transcript and confuses the model.
        while self._tokens(fitted) > budget and len(fitted) > 2:
            goal = self._goal_index(fitted)
            drop = -1
            for idx in range(1, len(fitted) - 1):
                if idx != goal and not self.is_summary(fitted[idx]):
                    drop = idx
                    break
            if drop < 0:
                break
            message = fitted[drop]
            content = str(message.get("content", "")).lstrip()
            is_action = message["role"] == "assistant" and "<action" in content.lower()
            is_observation = message["role"] == "user" and content.startswith("<observation")
            if is_action and drop + 1 < len(fitted) - 1 and self._is_observation(fitted[drop + 1]):
                del fitted[drop : drop + 2]
            elif (
                is_observation
                and drop - 1 > 0
                and drop - 1 != goal
                and self._is_action(fitted[drop - 1])
            ):
                del fitted[drop - 1 : drop + 1]
            else:
                del fitted[drop]

        # Stage 3: shrink the last message (last resort), keeping its tail.
        if self._tokens(fitted) > budget and fitted:
            last = fitted[-1]
            overflow_chars = (self._tokens(fitted) - budget) * 4
            keep = max(200, len(last.get("content", "")) - overflow_chars)
            last["content"] = clip_middle(last.get("content", ""), keep)

        return fitted

    def overflow(self, messages: List[Dict[str, str]], reserve_tokens: int = 0) -> int:
        """How many tokens the transcript is over the input budget (0 if it fits).

        The loop asks this before calling `fit()` so an overflowing turn can be
        compacted instead of having its oldest action/observation pairs dropped.
        """
        return max(0, self._tokens(list(messages or [])) - self._budget(reserve_tokens))

    def tokens(self, messages: List[Dict[str, str]]) -> int:
        return self._tokens(list(messages or []))

    def goal_index(self, messages: List[Dict[str, str]]) -> int:
        return self._goal_index(list(messages or []))

    def _budget(self, reserve_tokens: int = 0) -> int:
        return max(256, self.input_budget - max(0, int(reserve_tokens)))

    @staticmethod
    def is_summary(message: Dict[str, str]) -> bool:
        content = str(message.get("content") or "").lstrip()
        return any(content.startswith(marker) for marker in SUMMARY_MARKERS)

    def _tokens(self, messages: List[Dict[str, str]]) -> int:
        return sum(self.estimate_tokens(message.get("content", "")) for message in messages) + 8 * len(messages)

    @staticmethod
    def _is_observation(message: Dict[str, str]) -> bool:
        return message.get("role") == "user" and str(message.get("content", "")).lstrip().startswith(
            "<observation"
        )

    @staticmethod
    def _is_action(message: Dict[str, str]) -> bool:
        return message.get("role") == "assistant" and "<action" in str(
            message.get("content", "")
        ).lower()

    @staticmethod
    def _goal_index(messages: List[Dict[str, str]]) -> int:
        # The current request is the last user message that is not an
        # observation; earlier user messages are history and can be dropped.
        # A folded summary is neither: taking it for the request would let the
        # real request be compacted away on the next fold.
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if message.get("role") != "user":
                continue
            content = str(message.get("content", "")).lstrip()
            if content.startswith("<observation"):
                continue
            if ContextAssembler.is_summary(message):
                continue
            return index
        return -1
