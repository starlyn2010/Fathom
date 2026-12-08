"""Un `llama-server` del propio equipo es un backend compatible con OpenAI sin clave.

Es la única vía real para LFM3: la rueda `llama-cpp-python` se queda en 0.3.36 y esa
versión no conoce la arquitectura, mientras que llama.cpp v0.9.0 sí. Nova ya aceptaba
`http://127.0.0.1`, pero exigía clave en el constructor y por eso obligaba a meter texto
falso en `.env`. Estos tests fijan las dos promesas nuevas (sin clave en loopback, clave
obligada fuera de loopback) y que un servidor local no se autoimponga el ritmo ni los
timeouts cortos que la nube necesita.
"""
from __future__ import annotations

import pytest

from core import health
from core.config import LLMSettings, PolicySettings, Settings, load_settings
from core.llm import api_client
from core.llm.api_client import OpenAICompatibleClient
from core.llm.integrator import NovaIntegrator
from core.llm.types import LLMResult, LLMUnavailable

LOCAL = "http://127.0.0.1:8080/v1"
REMOTO = "https://api.example.com/v1"


class _Respuesta:
    status_code = 200
    headers: dict = {}

    def json(self):
        return {
            "choices": [{"message": {"content": "hola desde lfm3"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 4},
        }


class _Http:
    """Registra lo que sale por la red y responde siempre bien."""

    def __init__(self):
        self.llamadas = []

    def __call__(self, url, payload, headers, timeout, label):
        self.llamadas.append({"url": url, "payload": payload, "headers": dict(headers)})
        return _Respuesta()


def _cliente(base_url=LOCAL, api_key="", model="lfm3-1.7b"):
    return OpenAICompatibleClient(api_key, model=model, base_url=base_url, min_interval=0.0)


def _pregunta(cliente):
    return cliente.chat([{"role": "user", "content": "prueba"}], timeout=5)


def test_un_servidor_local_no_necesita_clave():
    cliente = _cliente()

    assert cliente.es_local is True
    assert cliente.base_url == LOCAL


def test_los_tres_alias_de_loopback_valen():
    for base in ("http://127.0.0.1:8080/v1", "http://localhost:8080/v1", "http://[::1]:18080/v1"):
        assert _cliente(base_url=base).es_local is True, base


def test_sin_clave_no_viaja_ninguna_autorizacion(monkeypatch):
    fake = _Http()
    monkeypatch.setattr(api_client, "_http_post", fake)

    resultado = _pregunta(_cliente())

    assert resultado.text == "hola desde lfm3"
    assert "Authorization" not in fake.llamadas[0]["headers"]


def test_con_clave_la_autorizacion_sigue_viajando(monkeypatch):
    fake = _Http()
    monkeypatch.setattr(api_client, "_http_post", fake)

    _pregunta(_cliente(api_key="sk-local-123456"))

    assert fake.llamadas[0]["headers"]["Authorization"] == "Bearer sk-local-123456"


def test_el_ruta_de_chat_completions_sale_de_la_base_local(monkeypatch):
    fake = _Http()
    monkeypatch.setattr(api_client, "_http_post", fake)

    _pregunta(_cliente())

    assert fake.llamadas[0]["url"] == f"{LOCAL}/chat/completions"


def test_un_endpoint_remoto_sin_clave_sigue_exigiendola():
    try:
        _cliente(base_url=REMOTO)
    except LLMUnavailable as exc:
        assert "clave" in str(exc)
    else:
        raise AssertionError("un proveedor de nube sin clave tiene que negarse a existir")


@pytest.mark.parametrize("proveedor", ["gemini", "groq", "anthropic"])
def test_solo_el_dialecto_openai_admite_un_servidor_sin_clave(proveedor):
    """El resto de proveedores son de nube: sin clave no existen, con o sin base_url."""
    try:
        api_client.build_api_client(proveedor, "", model="cualquiera")
    except LLMUnavailable as exc:
        assert "clave" in str(exc)
    else:
        raise AssertionError(f"{proveedor} se ha construido sin clave")


def test_http_fuera_del_loopback_se_rechaza_por_certificado_no_por_clave():
    try:
        _cliente(base_url="http://192.168.1.20:8080/v1")
    except LLMUnavailable as exc:
        assert "https" in str(exc)
    else:
        raise AssertionError("mandar la clave por http a una red del barrio está prohibido")


def test_la_config_no_pide_ritmo_ni_timeout_cortos_a_un_servidor_local(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "llm:\n"
        "  backend: openai-compatible\n"
        f"  api:\n"
        f"    base_url: {LOCAL}\n"
        "    model: LFM3-1.7B\n",
        encoding="utf-8",
    )

    llm = load_settings(str(tmp_path), str(config)).llm

    assert llm.backend == "openai"
    assert llm.api_base_url == LOCAL
    # Un llama.cpp propio no tasa, y a ~10 tokens/s una respuesta larga pasa de 60 s.
    assert llm.api_min_interval_sec == 0.0
    assert llm.api_timeout_sec == 300


def test_la_config_de_la_nube_conserva_el_ritmo_y_el_timeout_cortos(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "llm:\n"
        "  backend: openai\n"
        "  api:\n"
        f"    base_url: {REMOTO}\n"
        "    model: deepseek-chat\n",
        encoding="utf-8",
    )

    llm = load_settings(str(tmp_path), str(config)).llm

    assert llm.api_min_interval_sec == 4.0
    assert llm.api_timeout_sec == 60


def test_sin_base_url_no_se_trata_como_local_unque_no_haya_url(tmp_path):
    """Quien no pone dirección usa la del proveedor de nube, con su ritmo y sus 60 s.

    Sin este test, considerar «local» a una config sin `base_url` sale gratis: daría 300 s
    de timeout y cero ritmo a Groq o a OpenAI, que sí limitan al usuario.
    """
    config = tmp_path / "config.yaml"
    config.write_text("llm:\n  backend: groq\n  api:\n    model: llama-3.3-70b\n", encoding="utf-8")

    llm = load_settings(str(tmp_path), str(config)).llm

    assert llm.api_base_url == ""
    assert llm.api_min_interval_sec == 4.0
    assert llm.api_timeout_sec == 60


def test_el_usuario_puede_fijar_su_ritmo_aunque_el_servidor_sea_local(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "llm:\n"
        "  backend: openai\n"
        "  api:\n"
        f"    base_url: {LOCAL}\n"
        "    model: LFM3-1.7B\n"
        "    min_interval_sec: 3\n"
        "    timeout_sec: 90\n",
        encoding="utf-8",
    )

    llm = load_settings(str(tmp_path), str(config)).llm

    assert llm.api_min_interval_sec == 3.0
    assert llm.api_timeout_sec == 90


def test_el_integrador_no_pide_clave_cuando_la_base_es_local(tmp_path, monkeypatch):
    captured = {}

    class _Fake:
        def chat(self, messages, max_tokens=None, temperature=None, timeout=None, **kwargs):
            return LLMResult(text="hola desde lfm3", backend="openai")

    def fake_build(provider, api_key, **kwargs):
        captured.update({"provider": provider, "api_key": api_key})
        return _Fake()

    def sin_clave(*a, **k):
        raise LLMUnavailable("Falta la clave de OpenAI.")

    monkeypatch.setattr("core.llm.integrator.build_api_client", fake_build)
    monkeypatch.setattr("core.llm.integrator.resolve_api_key", sin_clave)
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(
            backend="openai", api_model="LFM3-1.7B", api_base_url=LOCAL,
            api_min_interval_sec=0,
        ),
        policy=PolicySettings(workspace_root=str(tmp_path)),
    )

    resultado = NovaIntegrator(settings).chat([{"role": "user", "content": "hola"}])

    assert captured["api_key"] == ""
    assert resultado.text == "hola desde lfm3"


def test_el_doctor_no_exige_clave_a_un_servidor_local(tmp_path):
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="openai", api_model="LFM3-1.7B", api_base_url=LOCAL),
        policy=PolicySettings(workspace_root=str(tmp_path)),
    )

    check = health.check_credentials(settings, str(tmp_path), {})

    assert check.status == "ok"
    assert "local" in check.detail


def test_el_doctor_adivina_el_proveedor_openai_por_la_url_local(tmp_path):
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="api", api_model="LFM3-1.7B", api_base_url=LOCAL),
        policy=PolicySettings(workspace_root=str(tmp_path)),
    )

    assert health.check_credentials(settings, str(tmp_path), {}).status == "ok"


def test_el_estado_de_la_api_no_promete_una_clave_que_no_usa(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "core.llm.integrator.resolve_api_key",
        lambda *a, **k: (_ for _ in ()).throw(LLMUnavailable("Falta la clave de OpenAI.")),
    )
    settings = Settings(
        base_path=str(tmp_path),
        llm=LLMSettings(backend="openai", api_model="LFM3-1.7B", api_base_url=LOCAL),
        policy=PolicySettings(workspace_root=str(tmp_path)),
    )

    estado = NovaIntegrator(settings).api_status()

    assert estado["configured"] is True
    assert estado["local"] is True
    assert estado["key_env"] == ""
