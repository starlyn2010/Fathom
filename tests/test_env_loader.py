from __future__ import annotations

import os

from core.security.env_loader import parse_env_text, read_nova_env


def test_parse_env_text_keeps_only_nova_keys():
    text = (
        "# comentario\n"
        "NOVA_GITHUB_TOKEN=ghp_1234567890\n"
        'NOVA_SLACK_KEY="x y"\n'
        "export NOVA_EXPORTED=ok\n"
        "GITHUB_TOKEN=leak\n"
        "NOVA-BAD=no\n"
        "malformed line\n"
    )
    values = parse_env_text(text)
    assert values == {
        "NOVA_GITHUB_TOKEN": "ghp_1234567890",
        "NOVA_SLACK_KEY": "x y",
        "NOVA_EXPORTED": "ok",
    }


def test_read_nova_env_never_mutates_environ(tmp_path, monkeypatch):
    monkeypatch.delenv("NOVA_TEST_READER", raising=False)
    monkeypatch.delenv("GITHUB_TEST_TOKEN", raising=False)
    (tmp_path / ".env").write_text(
        "NOVA_TEST_READER=abc\nGITHUB_TEST_TOKEN=leak\n", encoding="utf-8"
    )
    values = read_nova_env(str(tmp_path))
    assert values == {"NOVA_TEST_READER": "abc"}
    assert "NOVA_TEST_READER" not in os.environ
    assert "GITHUB_TEST_TOKEN" not in os.environ


def test_read_nova_env_missing_or_oversized(tmp_path):
    assert read_nova_env(str(tmp_path)) == {}
    big = tmp_path / ".env"
    big.write_text("NOVA_BIG=" + "x" * 300_000, encoding="utf-8")
    assert read_nova_env(str(tmp_path)) == {}


def test_connector_reads_only_nova_keys(tmp_path, monkeypatch):
    import connectors.base as base

    (tmp_path / ".env").write_text(
        "NOVA_DUMMY_API_KEY=connector-secret\nGITHUB_TOKEN=leak\n", encoding="utf-8"
    )
    monkeypatch.setattr(base, "PROJECT_ROOT", str(tmp_path))

    class Dummy(base.BaseConnector):
        NAME = "dummy"
        REQUIRED_KEYS = ["api_key"]

        def _execute(self, request):
            return self._ok("ok")

    connector = Dummy()
    assert connector._cfg("api_key") == "connector-secret"
    assert connector._cfg("missing", "fallback") == "fallback"
    assert connector.health_check()["status"] == "success"
    assert "GITHUB_TOKEN" not in os.environ
    assert "NOVA_DUMMY_API_KEY" not in os.environ


def test_connector_sees_updated_env_without_cache(tmp_path, monkeypatch):
    import connectors.base as base

    env_file = tmp_path / ".env"
    env_file.write_text("NOVA_DUMMY_TOKEN=one\n", encoding="utf-8")
    monkeypatch.setattr(base, "PROJECT_ROOT", str(tmp_path))

    class Dummy(base.BaseConnector):
        NAME = "dummy"
        REQUIRED_KEYS = ["token"]

        def _execute(self, request):
            return self._ok("ok")

    assert Dummy()._cfg("token") == "one"
    env_file.write_text("NOVA_DUMMY_TOKEN=two\n", encoding="utf-8")
    assert Dummy()._cfg("token") == "two"
