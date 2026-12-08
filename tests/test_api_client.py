from __future__ import annotations

import pytest

from conftest import build_loop
from core.config import (
    LLMSettings,
    Settings,
    effective_context_window,
    effective_output_tokens,
    load_settings,
)
from core.llm import api_client
from core.llm.api_client import (
    AnthropicClient,
    GeminiClient,
    GroqClient,
    OpenAICompatibleClient,
    build_api_client,
    resolve_api_key,
)
from core.llm.integrator import NovaIntegrator
from core.llm.types import LLMResult, LLMUnavailable
from core.security.redact import redact_secrets

FAKE_KEY = "test-key-123456"
# Real Anthropic keys look like this, so the redactor must catch them in errors.
CLAUDE_KEY = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz"


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text="", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("sin json")
        return self._payload


class _FakeRequests:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(
            {"url": url, "json": json, "headers": headers or {}, "timeout": timeout}
        )
        return self.response


@pytest.fixture
def fake_http(monkeypatch):
    def install(response):
        fake = _FakeRequests(response)
        monkeypatch.setattr(api_client, "_requests", lambda: fake)
        return fake

    return install


def _gemini_response(text="Hola mundo"):
    return _FakeResponse(
        payload={
            "candidates": [
                {
                    "content": {"parts": [{"text": text[:5]}, {"text": text[5:]}]},
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7},
        }
    )


def test_gemini_payload_is_translated_and_key_stays_in_header(fake_http):
    http = fake_http(_gemini_response())
    client = GeminiClient(FAKE_KEY, model="gemini-x", min_interval=0)

    result = client.chat(
        [
            {"role": "system", "content": "Sé breve."},
            {"role": "user", "content": "Hola"},
            {"role": "assistant", "content": "Hola."},
            {"role": "user", "content": "¿Qué tal?"},
        ],
        max_tokens=321,
        temperature=0.1,
    )

    call = http.calls[0]
    assert call["url"].endswith("/models/gemini-x:generateContent")
    assert FAKE_KEY not in call["url"]
    assert "key=" not in call["url"]
    assert call["headers"]["x-goog-api-key"] == FAKE_KEY
    assert call["json"]["systemInstruction"]["parts"][0]["text"] == "Sé breve."
    assert [item["role"] for item in call["json"]["contents"]] == ["user", "model", "user"]
    assert call["json"]["generationConfig"] == {"temperature": 0.1, "maxOutputTokens": 321}
    assert result.text == "Hola mundo"
    assert result.backend == "gemini"
    assert result.prompt_tokens == 11
    assert result.completion_tokens == 7
    assert result.meta["finish_reason"] == "STOP"


def test_groq_payload_and_usage(fake_http):
    http = fake_http(
        _FakeResponse(
            payload={
                "choices": [
                    {"message": {"content": "Listo"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            }
        )
    )
    client = GroqClient(FAKE_KEY, model="llama-x", min_interval=0)

    result = client.chat(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hola"}],
        temperature=0.3,
    )

    call = http.calls[0]
    assert call["url"].endswith("/chat/completions")
    assert FAKE_KEY not in call["url"]
    assert call["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
    assert call["json"]["model"] == "llama-x"
    assert call["json"]["messages"][0] == {"role": "system", "content": "sys"}
    assert call["json"]["stream"] is False
    assert call["json"]["max_tokens"] == 1024
    assert result.text == "Listo"
    assert result.backend == "groq"
    assert (result.prompt_tokens, result.completion_tokens) == (5, 2)


def test_auth_error_is_clear_and_redacted(fake_http):
    leaked = "gsk_" + "A" * 30
    fake_http(
        _FakeResponse(
            status_code=401,
            payload={"error": {"message": f"invalid key {leaked}"}},
        )
    )
    client = GeminiClient(FAKE_KEY, model="gemini-x", min_interval=0)

    with pytest.raises(LLMUnavailable) as excinfo:
        client.chat([{"role": "user", "content": "hola"}])

    message = str(excinfo.value)
    assert "clave" in message and "401" in message
    assert leaked not in message
    assert "[REDACTED]" in message


def test_rate_limit_mentions_free_plan_and_retry(fake_http, monkeypatch):
    sleeps = []
    monkeypatch.setattr(api_client.time, "sleep", lambda seconds: sleeps.append(seconds))
    fake_http(
        _FakeResponse(
            status_code=429,
            payload={"error": {"message": "quota"}},
            headers={"Retry-After": "30"},
        )
    )
    client = GroqClient(FAKE_KEY, model="llama-x", min_interval=0)

    with pytest.raises(LLMUnavailable) as excinfo:
        client.chat([{"role": "user", "content": "hola"}])

    message = str(excinfo.value)
    assert "plan gratuito" in message
    assert "30s" in message
    assert any(seconds >= 30 for seconds in sleeps)


def test_groq_honors_the_free_token_per_minute_budget(fake_http, monkeypatch):
    sleeps = []
    monkeypatch.setattr(api_client.time, "sleep", lambda seconds: sleeps.append(seconds))
    fake_http(
        _FakeResponse(
            payload={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 100},
            }
        )
    )
    client = GroqClient(
        FAKE_KEY, model="llama-x", min_interval=0, max_tokens_per_minute=500
    )

    client.chat([{"role": "user", "content": "hola"}], max_tokens=64)
    assert sleeps == []
    client.chat([{"role": "user", "content": "hola"}], max_tokens=64)

    assert any(seconds > 0 for seconds in sleeps)


def test_blocked_prompt_raises_instead_of_faking_an_answer(fake_http):
    fake_http(_FakeResponse(payload={"promptFeedback": {"blockReason": "SAFETY"}}))
    client = GeminiClient(FAKE_KEY, model="gemini-x", min_interval=0)

    with pytest.raises(LLMUnavailable) as excinfo:
        client.chat([{"role": "user", "content": "hola"}])

    assert "bloqueó" in str(excinfo.value)


def test_resolve_api_key_prefers_env_file_over_process(tmp_path):
    (tmp_path / ".env").write_text(
        "NOVA_GROQ_API_KEY=from-dotenv-123\nGROQ_API_KEY=ignored\n", encoding="utf-8"
    )
    value = resolve_api_key("groq", str(tmp_path), env={"GROQ_API_KEY": "from-process-123"})
    assert value == "from-dotenv-123"


def test_resolve_api_key_accepts_plain_fallback_and_rejects_garbage():
    assert (
        resolve_api_key("gemini", "", env={"GEMINI_API_KEY": "plain-key-123"})
        == "plain-key-123"
    )
    with pytest.raises(LLMUnavailable) as excinfo:
        resolve_api_key("gemini", "", env={"NOVA_GEMINI_API_KEY": " bad key "})
    assert "formato" in str(excinfo.value)


def test_missing_key_names_the_env_variable():
    with pytest.raises(LLMUnavailable) as excinfo:
        resolve_api_key("gemini", "", env={})
    assert "NOVA_GEMINI_API_KEY" in str(excinfo.value)


def test_gsk_keys_are_redacted():
    secret = "gsk_" + "B" * 30
    cleaned = redact_secrets(f"fallo con {secret}")
    assert secret not in cleaned
    assert "[REDACTED]" in cleaned


def test_api_backend_uses_larger_effective_windows():
    cloud = LLMSettings(backend="gemini", context_window=2048, max_tokens=512)
    assert effective_context_window(cloud) == 16384
    assert effective_output_tokens(cloud) == 1024
    local = LLMSettings(backend="llama_cpp", context_window=2048, max_tokens=512)
    assert effective_context_window(local) == 2048
    assert effective_output_tokens(local) == 512


def test_load_settings_reads_nested_api_block(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "llm:\n"
        "  backend: google\n"
        "  api:\n"
        "    model: gemini-x\n"
        "    max_tokens: 2048\n"
        "    max_tokens_per_minute: 12000\n"
        "    min_interval_sec: 6\n"
        "    timeout_sec: 90\n"
        "    context_window: 8192\n",
        encoding="utf-8",
    )
    settings = load_settings(str(tmp_path), str(config))
    assert settings.llm.backend == "gemini"
    assert settings.llm.api_model == "gemini-x"
    assert settings.llm.api_max_tokens == 2048
    assert settings.llm.api_max_tokens_per_minute == 12000
    assert settings.llm.api_min_interval_sec == 6.0
    assert settings.llm.api_timeout_sec == 90
    assert settings.llm.api_context_window == 8192


def test_integrator_routes_cloud_backend_and_reports_status(tmp_path, monkeypatch):
    captured = {}

    class _FakeApi:
        def chat(self, messages, max_tokens=None, temperature=None, timeout=None):
            return LLMResult(text="respuesta-api", backend="gemini")

    def fake_build(provider, api_key, **kwargs):
        captured.update({"provider": provider, "api_key": api_key, **kwargs})
        return _FakeApi()

    monkeypatch.setattr("core.llm.integrator.resolve_api_key", lambda *a, **k: FAKE_KEY)
    monkeypatch.setattr("core.llm.integrator.build_api_client", fake_build)

    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="gemini", api_model="gemini-x", api_min_interval_sec=0),
    )
    gateway = NovaIntegrator(settings)

    assert gateway.context_window == 16384
    result = gateway.chat([{"role": "user", "content": "hola"}])
    assert result.text == "respuesta-api"
    assert captured["provider"] == "gemini"
    assert captured["model"] == "gemini-x"
    assert captured["context_window"] == 16384
    status = gateway.api_status()
    assert status["enabled"] is True
    assert status["configured"] is True
    assert status["provider"] == "gemini"
    assert FAKE_KEY not in repr(status)


def test_integrator_routes_openai_compatible_backend(tmp_path, monkeypatch):
    captured = {}

    class _FakeApi:
        def chat(self, messages, max_tokens=None, temperature=None, timeout=None):
            return LLMResult(text="ok", backend="openai")

    def fake_build(provider, api_key, **kwargs):
        captured.update({"provider": provider, "api_key": api_key, **kwargs})
        return _FakeApi()

    monkeypatch.setattr("core.llm.integrator.resolve_api_key", lambda *a, **k: FAKE_KEY)
    monkeypatch.setattr("core.llm.integrator.build_api_client", fake_build)

    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(
            backend="openai",
            api_model="deepseek-chat",
            api_base_url="https://api.deepseek.com/v1",
            api_min_interval_sec=0,
        ),
    )
    gateway = NovaIntegrator(settings)

    assert gateway.api_status()["provider"] == "openai"
    assert gateway.chat([{"role": "user", "content": "hola"}]).text == "ok"
    assert captured["provider"] == "openai"
    assert captured["model"] == "deepseek-chat"
    assert captured["base_url"] == "https://api.deepseek.com/v1"


def test_integrator_fails_loudly_when_key_is_missing(tmp_path, monkeypatch):
    def missing(*args, **kwargs):
        raise LLMUnavailable("Falta la clave de Gemini. Añade NOVA_GEMINI_API_KEY a .env.")

    monkeypatch.setattr("core.llm.integrator.resolve_api_key", missing)
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="gemini", api_min_interval_sec=0),
    )
    gateway = NovaIntegrator(settings)

    with pytest.raises(LLMUnavailable) as excinfo:
        gateway.chat([{"role": "user", "content": "hola"}])
    assert "NOVA_GEMINI_API_KEY" in str(excinfo.value)

    status = gateway.api_status()
    assert status["enabled"] is True
    assert status["configured"] is False
    assert status["key_env"] == "NOVA_GEMINI_API_KEY"


def test_http_base_url_must_use_https():
    with pytest.raises(LLMUnavailable):
        GeminiClient(FAKE_KEY, base_url="http://example.com", min_interval=0)
    with pytest.raises(LLMUnavailable):
        OpenAICompatibleClient(
            FAKE_KEY, model="m", base_url="http://example.com/v1", min_interval=0
        )


def test_loopback_http_base_url_is_allowed(fake_http):
    http = fake_http(
        _FakeResponse(
            payload={
                "choices": [{"message": {"content": "local"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            }
        )
    )
    client = OpenAICompatibleClient(
        FAKE_KEY,
        model="local-model",
        base_url="http://127.0.0.1:1234/v1",
        min_interval=0,
    )
    result = client.chat([{"role": "user", "content": "hola"}])

    call = http.calls[0]
    assert call["url"] == "http://127.0.0.1:1234/v1/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
    assert call["json"]["model"] == "local-model"
    assert result.backend == "openai"
    assert result.text == "local"


def test_openai_compatible_requires_a_model():
    with pytest.raises(LLMUnavailable) as excinfo:
        OpenAICompatibleClient(FAKE_KEY, model="", min_interval=0)
    assert "modelo" in str(excinfo.value)

    built = build_api_client("openai", FAKE_KEY, model="deepseek-chat", min_interval=0)
    assert isinstance(built, OpenAICompatibleClient)
    assert built.provider == "openai"
    assert built.base_url == "https://api.openai.com/v1"


def test_openai_compatible_errors_use_its_own_label(fake_http):
    fake_http(
        _FakeResponse(
            status_code=401,
            payload={"error": {"message": "invalid key"}},
        )
    )
    client = OpenAICompatibleClient(FAKE_KEY, model="m", min_interval=0)
    with pytest.raises(LLMUnavailable) as excinfo:
        client.chat([{"role": "user", "content": "hola"}])
    message = str(excinfo.value)
    assert "API compatible con OpenAI" in message
    assert "401" in message


def test_settings_accept_openai_compatible_aliases_and_loopback_base(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "llm:\n"
        "  backend: openrouter\n"
        "  api:\n"
        "    provider: custom\n"
        "    model: deepseek-chat\n"
        "    base_url: http://127.0.0.1:1234/v1\n"
        "    key_env: NOVA_LOCAL_KEY\n",
        encoding="utf-8",
    )
    settings = load_settings(str(tmp_path), str(config))
    assert settings.llm.backend == "openai"
    assert settings.llm.api_provider == "openai"
    assert settings.llm.api_base_url == "http://127.0.0.1:1234/v1"
    assert effective_context_window(settings.llm) == 16384

    config.write_text(
        "llm:\n  api:\n    base_url: http://example.com/v1\n", encoding="utf-8"
    )
    settings = load_settings(str(tmp_path), str(config))
    assert settings.llm.api_base_url == ""


def test_cloud_backend_runs_a_tool_task_end_to_end(workspace, monkeypatch):
    calls = []
    answers = [
        '<action>{"tool":"write_file","args":{"path":"api.txt","content":"hola api"}}</action>',
        "<final>Listo: api.txt creado.</final>",
    ]

    class _Sequence:
        def post(self, url, json=None, headers=None, timeout=None):
            calls.append({"url": url, "json": json, "headers": headers or {}})
            index = min(len(calls) - 1, len(answers) - 1)
            return _FakeResponse(
                payload={
                    "candidates": [
                        {
                            "content": {"parts": [{"text": answers[index]}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 10,
                        "candidatesTokenCount": 5,
                    },
                }
            )

    monkeypatch.setattr(api_client, "_requests", lambda: _Sequence())
    monkeypatch.setattr("core.llm.integrator.resolve_api_key", lambda *a, **k: FAKE_KEY)

    settings = Settings(
        base_path=str(workspace),
        llm=LLMSettings(backend="gemini", api_min_interval_sec=0),
    )
    gateway = NovaIntegrator(settings)
    loop, _, _, _, _ = build_loop(gateway, workspace)

    result = loop.start("crea api.txt con hola api")

    assert result.status == "success"
    assert (workspace / "api.txt").read_text(encoding="utf-8") == "hola api"
    assert len(calls) == 2
    assert all("x-goog-api-key" in call["headers"] for call in calls)
    assert all(FAKE_KEY not in call["url"] for call in calls)


def _anthropic_response(text="Hola", blocks=None):
    parts = blocks if blocks is not None else [{"type": "text", "text": text}]
    return _FakeResponse(
        payload={
            "content": parts,
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 9, "output_tokens": 3},
        }
    )


def test_anthropic_payload_moves_system_out_of_messages(fake_http):
    http = fake_http(_anthropic_response(blocks=[
        {"type": "text", "text": "Ho"},
        {"type": "text", "text": "la"},
    ]))
    client = AnthropicClient(FAKE_KEY, model="claude-x", min_interval=0)

    result = client.chat(
        [
            {"role": "system", "content": "Sé breve."},
            {"role": "user", "content": "Hola"},
            {"role": "assistant", "content": "Hola."},
            {"role": "user", "content": "¿Qué tal?"},
        ],
        max_tokens=256,
        temperature=0.3,
    )

    call = http.calls[0]
    assert call["url"].endswith("/messages")
    assert FAKE_KEY not in call["url"]
    assert call["headers"]["x-api-key"] == FAKE_KEY
    assert call["headers"]["anthropic-version"] == "2023-06-01"
    assert call["json"]["system"] == "Sé breve."
    assert [item["role"] for item in call["json"]["messages"]] == [
        "user",
        "assistant",
        "user",
    ]
    assert call["json"]["max_tokens"] == 256
    assert call["json"]["temperature"] == 0.3
    assert call["json"]["model"] == "claude-x"
    assert result.text == "Hola"
    assert result.backend == "anthropic"
    assert result.prompt_tokens == 9
    assert result.completion_tokens == 3
    assert result.meta["finish_reason"] == "end_turn"


def test_anthropic_merges_consecutive_same_role_turns(fake_http):
    http = fake_http(_anthropic_response())
    client = AnthropicClient(FAKE_KEY, model="claude-x", min_interval=0)

    client.chat(
        [
            {"role": "system", "content": "regla uno"},
            {"role": "system", "content": "regla dos"},
            {"role": "user", "content": "primero"},
            {"role": "user", "content": "segundo"},
        ]
    )

    payload = http.calls[0]["json"]
    assert len(payload["messages"]) == 1
    content = payload["messages"][0]["content"]
    assert content.startswith("primero") and "segundo" in content
    assert "regla uno" in payload["system"] and "regla dos" in payload["system"]


def test_anthropic_sends_images_as_base64_sources(fake_http):
    http = fake_http(_anthropic_response())
    client = AnthropicClient(FAKE_KEY, model="claude-x", min_interval=0)

    client.chat(
        [{"role": "user", "content": "mira"}],
        images=[{"mime": "image/png", "data": "AAAA"}],
    )

    blocks = http.calls[0]["json"]["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": "mira"}
    assert blocks[1]["source"] == {
        "type": "base64",
        "media_type": "image/png",
        "data": "AAAA",
    }


def test_anthropic_rejects_a_broken_image_without_calling_http(fake_http):
    client = AnthropicClient(FAKE_KEY, model="claude-x", min_interval=0)
    with pytest.raises(LLMUnavailable):
        client.chat([{"role": "user", "content": "mira"}], images=[{"mime": "", "data": ""}])


def test_anthropic_error_uses_its_own_label(fake_http):
    fake_http(
        _FakeResponse(
            status_code=401,
            payload={"error": {"message": f"invalid api key {CLAUDE_KEY}"}},
        )
    )
    client = AnthropicClient(CLAUDE_KEY, model="claude-x", min_interval=0)
    with pytest.raises(LLMUnavailable) as excinfo:
        client.chat([{"role": "user", "content": "hola"}])
    message = str(excinfo.value)
    assert "Anthropic" in message and "401" in message
    assert CLAUDE_KEY not in message


def test_build_api_client_accepts_claude_alias():
    built = build_api_client("claude", FAKE_KEY, min_interval=0)
    assert isinstance(built, AnthropicClient)
    assert built.provider == "anthropic"
    assert built.base_url == "https://api.anthropic.com/v1"
    assert built.model == "claude-sonnet-4-5"

    with pytest.raises(LLMUnavailable):
        AnthropicClient("", min_interval=0)


def test_settings_accept_anthropic_backend_alias(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "llm:\n"
        "  backend: claude\n"
        "  api:\n"
        "    provider: anthropic-claude\n"
        "    model: claude-sonnet-4-5\n",
        encoding="utf-8",
    )
    settings = load_settings(str(tmp_path), str(config))
    assert settings.llm.backend == "anthropic"
    assert settings.llm.api_provider == "anthropic"
    assert effective_context_window(settings.llm) == 16384


def test_integrator_routes_anthropic_backend(tmp_path, monkeypatch):
    captured = {}

    class _FakeApi:
        def chat(self, messages, max_tokens=None, temperature=None, timeout=None):
            return LLMResult(text="ok", backend="anthropic")

    def fake_build(provider, api_key, **kwargs):
        captured.update({"provider": provider, "api_key": api_key, **kwargs})
        return _FakeApi()

    monkeypatch.setattr("core.llm.integrator.resolve_api_key", lambda *a, **k: FAKE_KEY)
    monkeypatch.setattr("core.llm.integrator.build_api_client", fake_build)

    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="anthropic", api_model="claude-x", api_min_interval_sec=0),
    )
    gateway = NovaIntegrator(settings)

    assert gateway.api_status()["provider"] == "anthropic"
    assert gateway.chat([{"role": "user", "content": "hola"}]).text == "ok"
    assert captured["provider"] == "anthropic"
    assert captured["model"] == "claude-x"
    assert FAKE_KEY not in repr(gateway.api_status())
