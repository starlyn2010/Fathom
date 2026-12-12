from __future__ import annotations

import base64

import pytest

from conftest import build_loop
from core.config import LLMSettings, Settings
from core.llm import api_client
from core.llm.api_client import (
    GeminiClient,
    OpenAICompatibleClient,
    _clean_messages,
    _estimate_tokens,
    _gemini_payload,
)
from core.llm.images import (
    MAX_IMAGES,
    ImageError,
    data_url,
    load_image,
    load_images,
)
from core.llm.integrator import NovaIntegrator
from core.llm.types import LLMResult, LLMUnavailable
from fathom import repl_attach_image
from orchestrator import Orchestrator

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
JPEG_HEAD = b"\xff\xd8\xff\xe0" + b"\x00" * 12
FAKE_KEY = "test-key-123456"


def write_image(tmp_path, name="pixel.png", data=PNG_1X1):
    path = tmp_path / name
    path.write_bytes(data)
    return path


class RecordingGateway:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat(self, messages, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        text = self.responses.pop(0) if self.responses else "<final>ok</final>"
        return LLMResult(text=text, prompt_tokens=10, completion_tokens=5, duration=0.0)


class _FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload
        self.text = ""
        self.headers = {}

    def json(self):
        return self._payload


class _FakeRequests:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        return _FakeResponse(self.payload)


def test_a_valid_png_becomes_a_base64_payload(tmp_path):
    path = write_image(tmp_path)
    image = load_image(str(path))

    assert image["mime"] == "image/png"
    assert base64.b64decode(image["data"]) == PNG_1X1
    assert data_url(image).startswith("data:image/png;base64,")


def test_bad_paths_extensions_and_contents_are_rejected(tmp_path):
    with pytest.raises(ImageError) as missing:
        load_image(str(tmp_path / "nope.png"))
    assert "No existe" in str(missing.value)

    bitmap = tmp_path / "photo.bmp"
    bitmap.write_bytes(b"BM" + b"\x00" * 20)
    with pytest.raises(ImageError) as extension:
        load_image(str(bitmap))
    assert "Formato no soportado" in str(extension.value)

    empty = write_image(tmp_path, "empty.png", b"")
    with pytest.raises(ImageError) as blank:
        load_image(str(empty))
    assert "vacía" in str(blank.value)

    text = write_image(tmp_path, "fake.png", b"esto no es una imagen")
    with pytest.raises(ImageError) as not_image:
        load_image(str(text))
    assert "no parece una imagen" in str(not_image.value)


def test_the_extension_must_match_the_magic_bytes(tmp_path):
    disguised = write_image(tmp_path, "trampa.png", JPEG_HEAD)
    with pytest.raises(ImageError) as excinfo:
        load_image(str(disguised))
    assert "no coincide" in str(excinfo.value)
    assert "image/jpeg" in str(excinfo.value)


def test_files_over_the_size_cap_are_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr("core.llm.images.MAX_IMAGE_BYTES", 16)
    path = write_image(tmp_path)
    with pytest.raises(ImageError) as excinfo:
        load_image(str(path))
    assert "supera" in str(excinfo.value)


def test_load_images_caps_the_count_and_ignores_blanks(tmp_path):
    path = write_image(tmp_path)
    assert load_images([]) == []
    assert load_images(["", "   "]) == []

    too_many = [str(path)] * (MAX_IMAGES + 1)
    with pytest.raises(ImageError) as excinfo:
        load_images(too_many)
    assert f"Máximo {MAX_IMAGES}" in str(excinfo.value)


def test_data_url_rejects_half_built_images():
    with pytest.raises(ImageError):
        data_url({"mime": "image/png", "data": ""})
    with pytest.raises(ImageError):
        data_url({})


def test_openai_payload_attaches_images_to_the_last_user_message(tmp_path):
    image = load_image(str(write_image(tmp_path)))
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "mira esto"},
        {"role": "assistant", "content": "vale"},
        {"role": "user", "content": "y esto"},
    ]
    cleaned = _clean_messages(messages, [image])

    assert cleaned[0] == {"role": "system", "content": "sys"}
    assert cleaned[1] == {"role": "user", "content": "mira esto"}
    last = cleaned[-1]
    assert isinstance(last["content"], list)
    assert last["content"][0] == {"type": "text", "text": "y esto"}
    assert last["content"][1] == {
        "type": "image_url",
        "image_url": {"url": data_url(image)},
    }


def test_gemini_payload_uses_inline_data_for_images(tmp_path):
    image = load_image(str(write_image(tmp_path)))
    payload = _gemini_payload(
        [{"role": "user", "content": "¿qué es?"}], 128, 0.2, [image]
    )

    parts = payload["contents"][-1]["parts"]
    assert parts[0] == {"text": "¿qué es?"}
    assert parts[1] == {
        "inline_data": {"mime_type": "image/png", "data": image["data"]}
    }


def test_estimate_tokens_reserves_a_flat_cost_per_image():
    messages = [{"role": "user", "content": "hola"}]
    text_only = _estimate_tokens(messages, 64)
    with_images = _estimate_tokens(messages, 64, [{"mime": "image/png", "data": "x"}])
    assert with_images - text_only == api_client.IMAGE_TOKEN_ESTIMATE
    assert api_client.IMAGE_TOKEN_ESTIMATE >= 512


def test_openai_client_sends_image_parts_over_http(tmp_path, monkeypatch):
    image = load_image(str(write_image(tmp_path)))
    fake = _FakeRequests(
        {
            "choices": [{"message": {"content": "veo un píxel"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 4},
        }
    )
    monkeypatch.setattr(api_client, "_requests", lambda: fake)
    client = OpenAICompatibleClient(FAKE_KEY, model="vision-model", min_interval=0)

    result = client.chat([{"role": "user", "content": "describe"}], images=[image])

    body = fake.calls[0]["json"]["messages"][0]
    assert isinstance(body["content"], list)
    assert body["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert result.text == "veo un píxel"


def test_loop_sends_images_only_on_the_first_generation(workspace, tmp_path):
    image = load_image(str(write_image(tmp_path)))
    gateway = RecordingGateway(
        [
            '<action>{"tool":"read_file","args":{"path":"a.txt"}}</action>',
            "<final>Ya está.</final>",
        ]
    )
    loop, _, _, _, _ = build_loop(gateway, workspace)
    result = loop.start("lee a.txt y explica la imagen", images=[image])

    assert result.status == "success"
    assert gateway.calls[0]["kwargs"]["images"] == [image]
    assert "images" not in gateway.calls[1]["kwargs"]
    assert "image_url" not in repr(gateway.calls[-1]["messages"])


def test_local_backend_refuses_images_instead_of_dropping_them(tmp_path):
    gateway = NovaIntegrator(Settings(base_path=str(tmp_path), llm=LLMSettings(backend="llama_cpp")))

    with pytest.raises(LLMUnavailable) as excinfo:
        gateway.chat([{"role": "user", "content": "mira"}], images=[{"mime": "image/png", "data": "x"}])
    assert "no procesa imágenes" in str(excinfo.value)
    assert "--image" in str(excinfo.value)


def test_cloud_backend_forwards_images_to_the_client(tmp_path, monkeypatch):
    captured = {}

    class _FakeApi:
        def chat(self, messages, max_tokens=None, temperature=None, timeout=None, images=None):
            captured["images"] = images
            return LLMResult(text="ok", backend="gemini")

    monkeypatch.setattr("core.llm.integrator.resolve_api_key", lambda *a, **k: FAKE_KEY)
    monkeypatch.setattr(
        "core.llm.integrator.build_api_client", lambda *a, **k: _FakeApi()
    )
    settings = Settings(
        base_path=str(tmp_path), llm=LLMSettings(backend="gemini", api_min_interval_sec=0)
    )
    image = {"mime": "image/png", "data": "abc"}

    result = NovaIntegrator(settings).chat([{"role": "user", "content": "mira"}], images=[image])

    assert result.text == "ok"
    assert captured["images"] == [image]


def test_repl_image_command_adds_lists_and_clears(tmp_path):
    png = str(write_image(tmp_path))

    pending, message = repl_attach_image([], f'"{png}"', "gemini")
    assert pending == [png]
    assert "adjunta" in message and "(1/4)" in message

    pending, message = repl_attach_image(pending, "", "gemini")
    assert pending == [png]
    assert "pendientes" in message

    pending, message = repl_attach_image(pending, "limpiar", "gemini")
    assert pending == [] and "borradas" in message

    kept, message = repl_attach_image([], png, "llama_cpp")
    assert kept == [] and "no procesa imágenes" in message

    kept, message = repl_attach_image([], str(tmp_path / "falta.png"), "gemini")
    assert kept == [] and "no se adjuntó" in message

    full = [png] * 4
    kept, message = repl_attach_image(full, png, "gemini")
    assert kept == full and "máximo" in message


def test_orchestrator_refuses_images_for_local_and_accepts_them_for_cloud(tmp_path):
    def image_list():
        return [str(write_image(tmp_path))]

    local = Orchestrator.__new__(Orchestrator)
    local.settings = Settings(base_path=str(tmp_path), llm=LLMSettings(backend="llama_cpp"))
    assert local._load_request_images([]) == []
    with pytest.raises(ImageError) as excinfo:
        local._load_request_images(image_list())
    assert "proyector multimodal" in str(excinfo.value)

    cloud = Orchestrator.__new__(Orchestrator)
    cloud.settings = Settings(base_path=str(tmp_path), llm=LLMSettings(backend="gemini"))
    loaded = cloud._load_request_images(image_list())
    assert len(loaded) == 1 and loaded[0]["mime"] == "image/png"

    cloud.settings = Settings(base_path=str(tmp_path), llm=LLMSettings(backend="gemini"))
    with pytest.raises(ImageError):
        cloud._load_request_images([str(tmp_path / "falta.png")])
