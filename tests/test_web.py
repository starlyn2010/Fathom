import ssl

import pytest

from core.agent import protocol
from core.tools import web


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/win.ini",
        "http://localhost/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://192.168.1.10/",
        "http://169.254.169.254/latest/meta-data/",
        "https://user:pass@example.com/",
        "http://example.com:8080/",
    ],
)
def test_unsafe_urls_are_rejected(url):
    with pytest.raises(web.WebError):
        web.validate_url(url)


def test_ssl_context_requires_verification():
    context = web._ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname


def test_html_is_reduced_to_text():
    title, text = web.html_to_text(
        "<html><head><title>Hola</title><style>x{}</style></head>"
        "<body><script>alert(1)</script><h1>Título</h1><p>Uno</p><p>Dos &amp; tres</p></body></html>"
    )
    assert title == "Hola"
    assert "Título" in text and "Dos & tres" in text
    assert "alert" not in text and "x{}" not in text


def test_search_parser_reads_results_and_unwraps_redirects():
    parser = web._ResultParser()
    parser.feed(
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fdoc">'
        "Documentación</a>"
        '<a class="result__snippet">Resumen útil</a>'
    )
    parser.close()
    assert parser.results[0]["title"] == "Documentación"
    assert parser.results[0]["url"] == "https://example.org/doc"
    assert parser.results[0]["snippet"] == "Resumen útil"


def test_fetch_observation_is_tagged_untrusted():
    text = protocol.format_observation(
        "fetch_url",
        {"status": "success", "url": "https://example.org", "title": "Doc", "text": "contenido"},
        500,
    )
    assert "<untrusted_web>" in text
    assert "https://example.org" in text
    assert "contenido" in text
