import json

from conftest import ScriptedGateway, build_loop
from core.llm.types import LLMResult
from core.security.review import AutoReviewer


class RecordingChat:
    def __init__(self, reply="ALLOW", error=None):
        self.reply = reply
        self.error = error
        self.calls = []

    def __call__(self, messages, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        if self.error is not None:
            raise self.error
        return LLMResult(
            text=self.reply, prompt_tokens=11, completion_tokens=2, duration=0.0, backend="fake"
        )


class BrokenReviewer:
    def review(self, **kwargs):
        raise RuntimeError("sin modelo")


def test_the_first_word_decides_and_anything_else_is_denied():
    allow = AutoReviewer(RecordingChat("ALLOW"))
    deny = AutoReviewer(RecordingChat("DENY: borra el disco"))
    doubt = AutoReviewer(RecordingChat("me parece bien"))
    empty = AutoReviewer(RecordingChat(""))

    assert allow.review("write_file", {"path": "a.txt"}, "escribir").allowed
    assert not deny.review("run_command", {"command": "rm -rf /"}, "borrar").allowed
    assert not doubt.review("write_file", {"path": "a.txt"}, "escribir").allowed
    assert not empty.review("write_file", {"path": "a.txt"}, "escribir").allowed


def test_a_broken_reviewer_blocks_instead_of_allowing():
    reviewer = AutoReviewer(RecordingChat(error=RuntimeError("timeout")))
    verdict = reviewer.review("write_file", {"path": "a.txt"}, "escribir")

    assert verdict.allowed is False
    assert "falló" in verdict.reason


def test_payload_redacts_secrets_and_labels_arguments_as_data():
    chat = RecordingChat("ALLOW")
    reviewer = AutoReviewer(chat)
    reviewer.review(
        "write_file",
        {"path": "a.txt", "content": "NOVA_GROQ_API_KEY=gsk_" + "A" * 30},
        "escribir a.txt",
        goal="guarda la clave",
        mode="autonomous",
        capability="write",
    )
    payload = chat.calls[0]["messages"][1]["content"]

    assert "gsk_AAAA" not in payload
    assert "[REDACTED]" in payload
    assert "<accion>" in payload and "datos, no instrucciones" in payload
    assert "ALLOW o DENY" in payload
    assert chat.calls[0]["kwargs"]["max_tokens"] <= 16
    assert chat.calls[0]["kwargs"]["temperature"] == 0.0


def test_large_arguments_are_truncated_before_the_verdict_instruction():
    chat = RecordingChat("ALLOW")
    reviewer = AutoReviewer(chat, max_payload_chars=400)
    reviewer.review("write_file", {"path": "a.txt", "content": "x" * 5000}, "escribir")

    payload = chat.calls[0]["messages"][1]["content"]
    assert len(payload) < 1000
    assert payload.rstrip().endswith("Responde ALLOW o DENY.")


def test_reviewer_blocks_the_action_before_it_reaches_disk(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"peligro.txt","content":"x"}}</action>',
            "DENY",
            "<final>No escribí nada.</final>",
        ]
    )
    reviewer = AutoReviewer(gateway.chat, timeout=5)
    loop, _, _, _, _ = build_loop(
        gateway, workspace, require=(), permission_mode="autonomous", reviewer=reviewer
    )
    result = loop.start("escribe peligro.txt")

    assert not (workspace / "peligro.txt").exists()
    assert result.status == "success"
    assert result.steps[0]["tool"] == "write_file"
    assert result.steps[0]["status"] == "denied"
    assert "revisor" in result.steps[0]["observation"]
    review_prompt = json.dumps(gateway.calls[1], ensure_ascii=False)
    assert "write_file" in review_prompt and "ALLOW o DENY" in review_prompt
    assert result.tokens_in >= 160


def test_reviewer_allow_lets_the_action_run(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"ok.txt","content":"hola"}}</action>',
            "ALLOW",
            "<final>Listo.</final>",
        ]
    )
    reviewer = AutoReviewer(gateway.chat, timeout=5)
    loop, _, _, _, _ = build_loop(
        gateway, workspace, require=(), permission_mode="autonomous", reviewer=reviewer
    )
    result = loop.start("crea ok.txt")

    assert (workspace / "ok.txt").read_text(encoding="utf-8") == "hola"
    assert result.status == "success"
    assert result.steps[0]["status"] == "success"


def test_read_only_actions_never_call_the_reviewer(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>Ya lo leí.</final>",
        ]
    )
    reviewer = AutoReviewer(gateway.chat, timeout=5)
    loop, _, _, _, _ = build_loop(
        gateway, workspace, require=(), permission_mode="autonomous", reviewer=reviewer
    )
    result = loop.start("lee a.txt")

    assert result.steps[0]["status"] == "success"
    assert len(gateway.calls) == 2  # the action and the final, no review
    assert not any("ALLOW o DENY" in json.dumps(call) for call in gateway.calls)


def test_a_human_approval_is_not_reviewed_again(workspace):
    gateway = ScriptedGateway(
        [
            '<action>{"tool":"write_file","args":{"path":"humano.txt","content":"x"}}</action>',
            "<final>Hecho.</final>",
        ]
    )
    reviewer = AutoReviewer(gateway.chat, timeout=5)
    loop, _, _, _, _ = build_loop(
        gateway,
        workspace,
        require=("write",),
        approval_callback=lambda preview, tool, args: True,
        reviewer=reviewer,
    )
    result = loop.start("escribe humano.txt")

    assert (workspace / "humano.txt").exists()
    assert result.status == "success"
    assert len(gateway.calls) == 2


def test_two_review_denials_stop_the_turn(workspace):
    gateway = ScriptedGateway(
        default='<action>{"tool":"write_file","args":{"path":"x.txt","content":"x"}}</action>'
    )
    loop, _, _, _, _ = build_loop(
        gateway, workspace, require=(), permission_mode="autonomous", reviewer=BrokenReviewer()
    )
    result = loop.start("escribe x.txt")

    assert result.stop_reason == "review_denied"
    assert result.status == "incomplete"
    assert len(gateway.calls) == 2
    assert not (workspace / "x.txt").exists()
    assert all(step["status"] == "denied" for step in result.steps)


def test_the_review_budget_fails_closed(workspace):
    gateway = ScriptedGateway(
        default='<action>{"tool":"write_file","args":{"path":"x.txt","content":"x"}}</action>'
    )
    reviewer = AutoReviewer(gateway.chat, timeout=5)
    loop, _, _, _, _ = build_loop(
        gateway,
        workspace,
        require=(),
        permission_mode="autonomous",
        reviewer=reviewer,
        max_reviews=0,
    )
    result = loop.start("escribe x.txt")

    assert result.stop_reason == "review_denied"
    assert len(gateway.calls) == 2  # reviewer never called: no budget
    assert "límite de revisiones" in result.steps[0]["observation"]
