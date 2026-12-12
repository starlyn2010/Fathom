"""Dependency-free web access for Nova: safe fetch plus DuckDuckGo search.

The model is untrusted, so every URL is validated before the machine connects:
only http(s), standard ports, and hosts that resolve exclusively to public IPs.
HTML is reduced to readable text and capped so a 4 GB laptop never buffers a
whole site.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import zlib
from html.parser import HTMLParser
from typing import Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote_plus, unquote, urlparse
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

from core.security import tls

MAX_URL_CHARS = 2048
MAX_BYTES = 1_500_000
MAX_TEXT = 8000
MAX_REDIRECTS = 3
FETCH_TIMEOUT = 12
SEARCH_TIMEOUT = 8
ALLOWED_PORTS = {80, 443}
ALLOWED_TYPES = {
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "text/markdown",
    "application/json",
}
BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home.arpa")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 Nova/3.2"
)


class WebError(Exception):
    pass


# ── URL safety ───────────────────────────────────────────────────────
def _host_is_public(host: str) -> bool:
    name = (host or "").strip().strip("[]").lower().rstrip(".")
    if not name or name == "localhost" or name.endswith(BLOCKED_SUFFIXES):
        return False
    try:
        infos = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    if not infos:
        return False
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            return False
        if not address.is_global:
            return False
    return True


def validate_url(raw: str) -> str:
    url = str(raw or "").strip()
    if not url or len(url) > MAX_URL_CHARS:
        raise WebError("URL vacía o demasiado larga.")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise WebError("Solo se permiten URLs http/https.")
    if parsed.username or parsed.password:
        raise WebError("URL bloqueada: no se permiten credenciales embebidas.")
    if not parsed.hostname:
        raise WebError("URL sin host válido.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise WebError("Puerto inválido.") from exc
    if (port or (443 if parsed.scheme == "https" else 80)) not in ALLOWED_PORTS:
        raise WebError("URL bloqueada: solo puertos 80 y 443.")
    if not _host_is_public(parsed.hostname):
        raise WebError("URL bloqueada: host privado, local o no resoluble.")
    return url


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
HOOK_MAX_BYTES = 8192
HOOK_TIMEOUT = 8


def validate_hook_url(raw: str, allow_local: bool = False, host_check=None) -> str:
    """URL of an HTTP hook. Public hosts by default; loopback only when asked.

    ``allow_local`` is an explicit opt-in in ``.fathom/hooks.json`` for CI
    webhooks running on this machine: it accepts a loopback literal only, on any
    port, and never goes through DNS (so no rebinding to a private range).
    """
    url = str(raw or "").strip()
    if not url or len(url) > MAX_URL_CHARS:
        raise WebError("URL de hook vacía o demasiado larga.")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise WebError("Los hooks solo aceptan URLs http/https.")
    if parsed.username or parsed.password:
        raise WebError("URL de hook bloqueada: no se permiten credenciales embebidas.")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise WebError("URL de hook sin host válido.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise WebError("Puerto de hook inválido.") from exc
    if allow_local:
        if host not in LOOPBACK_HOSTS:
            raise WebError("allow_local solo vale para 127.0.0.1, localhost o ::1.")
        if port is None or port < 1 or port > 65535:
            raise WebError("El hook local necesita un puerto explícito.")
        return url
    if callable(host_check) and not host_check(host):
        # First, and without DNS: the project's own allowlist decides, so a host
        # that would not resolve cannot mask a refusal.
        raise WebError("URL de hook fuera de la allowlist de red del proyecto.")
    if (port or (443 if parsed.scheme == "https" else 80)) not in ALLOWED_PORTS:
        raise WebError("URL de hook bloqueada: solo puertos 80 y 443.")
    if not _host_is_public(host):
        raise WebError("URL de hook bloqueada: host privado, local o no resoluble.")
    return url


def post_json(url: str, body: str, timeout: int = HOOK_TIMEOUT) -> tuple:
    """One POST of a JSON body, no redirects, capped response. Returns (status, text)."""
    request = Request(
        url,
        data=body.encode("utf-8"),
        method="POST",
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain;q=0.9,*/*;q=0.1",
            "Accept-Encoding": "identity",
        },
    )
    opener = build_opener(_NoRedirect, HTTPSHandler(context=_ssl_context()))
    try:
        response = opener.open(request, timeout=max(1, int(timeout or HOOK_TIMEOUT)))
    except HTTPError as exc:
        raw = exc.read(HOOK_MAX_BYTES + 1) if hasattr(exc, "read") else b""
        return int(exc.code or 0), _decode(raw, exc.headers.get("Content-Type", "") if exc.headers else "")
    except (URLError, OSError, ValueError) as exc:
        aviso = tls.certificate_problem(exc, urlparse(url).hostname or "")
        if aviso:
            raise WebError(aviso) from exc
        raise WebError(f"No se pudo contactar el hook: {type(exc).__name__}") from exc
    try:
        status = int(response.getcode() or 0)
        raw = response.read(HOOK_MAX_BYTES + 1)
        text = _decode(raw, response.headers.get("Content-Type", ""))
    finally:
        try:
            response.close()
        except Exception:
            pass
    return status, text


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _ssl_context():
    """Prefer certifi's CA bundle: Windows Python often ships an empty store."""
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return context
    try:
        context.load_verify_locations(cafile=certifi.where())
    except (OSError, ssl.SSLError):
        pass
    return context


def _open(url: str, timeout: int):
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            "Accept-Language": "es,en;q=0.8",
            "Accept-Encoding": "identity",
        },
    )
    return build_opener(_NoRedirect, HTTPSHandler(context=_ssl_context())).open(
        request, timeout=timeout
    )


def _read_body(response, limit: int) -> bytes:
    """Read at most limit bytes, inflating gzip/deflate without zip bombs."""
    raw = response.read(limit + 1)
    encoding = (response.headers.get("Content-Encoding") or "").lower()
    if encoding not in {"gzip", "x-gzip", "deflate"}:
        return raw
    wbits = 16 + zlib.MAX_WBITS if "gzip" in encoding else zlib.MAX_WBITS
    try:
        return zlib.decompressobj(wbits).decompress(raw, limit + 1)
    except zlib.error:
        return raw


def _decode(raw: bytes, charset: str) -> str:
    for candidate in (charset, "utf-8", "latin-1"):
        if not candidate:
            continue
        try:
            return raw.decode(candidate, errors="replace")
        except LookupError:
            continue
    return raw.decode("utf-8", errors="replace")


def _collapse(text: str) -> str:
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head", "nav", "footer", "aside", "form"}
    BLOCK = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "pre", "blockquote", "table", "ul", "ol",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.title_parts: List[str] = []
        self._skipping = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "title":
            self._in_title = True
        elif tag in self.SKIP:
            self._skipping += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag in self.SKIP and self._skipping:
            self._skipping -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif self._skipping == 0 and data.strip():
            self.parts.append(data)

    def title(self) -> str:
        return _collapse("".join(self.title_parts))[:300]

    def text(self) -> str:
        return _collapse("".join(self.parts))


def html_to_text(html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return "", _collapse(re.sub(r"<[^>]+>", " ", html))
    return parser.title(), parser.text()


# ── Fetch ────────────────────────────────────────────────────────────
def fetch_url(
    raw_url: str,
    timeout: int = FETCH_TIMEOUT,
    max_bytes: int = MAX_BYTES,
    host_guard=None,
) -> Dict:
    """Fetch a public URL and return readable text. Raises WebError on refusal.

    ``host_guard`` (optional) is called with the host of every redirect target;
    returning False refuses the hop. The first URL was already authorized by
    the caller's policy, so it is not re-checked here.
    """
    url = validate_url(raw_url)
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        try:
            response = _open(current, timeout)
        except HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers else None
            exc.close()
            if exc.code in {301, 302, 303, 307, 308} and location:
                if hop >= MAX_REDIRECTS:
                    raise WebError("Demasiadas redirecciones.") from None
                next_url = validate_url(_absolute(location, current))
                if host_guard is not None and not host_guard(urlparse(next_url).hostname or ""):
                    raise WebError(
                        "Redirección bloqueada: el host de destino no está en la allowlist de red."
                    )
                current = next_url
                continue
            raise WebError(f"El servidor respondió HTTP {exc.code}.") from None
        except (URLError, socket.timeout, OSError) as exc:
            aviso = tls.certificate_problem(exc, urlparse(current).hostname or "")
            if aviso:
                raise WebError(aviso) from None
            raise WebError(f"No se pudo conectar: {exc}") from None

        with response:
            content_type = response.headers.get_content_type()
            if content_type not in ALLOWED_TYPES:
                raise WebError(f"Tipo de contenido no permitido: {content_type}.")
            charset = response.headers.get_content_charset() or "utf-8"
            raw = _read_body(response, max_bytes)
            final_url = response.geturl()
        truncated = len(raw) > max_bytes
        body = _decode(raw[:max_bytes], charset)
        if content_type in {"text/html", "application/xhtml+xml"}:
            title, text = html_to_text(body)
        else:
            title, text = "", _collapse(body)
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT] + "\n[... texto truncado]"
            truncated = True
        return {
            "status": "success",
            "url": final_url,
            "title": title,
            "text": text,
            "content_type": content_type,
            "truncated": truncated,
        }
    raise WebError("No se pudo completar la petición.")


def _absolute(location: str, base: str) -> str:
    from urllib.parse import urljoin

    if location.startswith("//"):
        return f"{urlparse(base).scheme}:{location}"
    return urljoin(base, location)


# ── Search ───────────────────────────────────────────────────────────
class _ResultParser(HTMLParser):
    """Collects DuckDuckGo result links and snippets from HTML or Lite."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: List[Dict[str, str]] = []
        self._capture: str = ""
        self._tag: str = ""
        self._buffer: List[str] = []
        self._href: str = ""

    @staticmethod
    def _classes(attrs) -> str:
        for key, value in attrs:
            if key == "class" and value:
                return str(value)
        return ""

    def handle_starttag(self, tag: str, attrs) -> None:
        classes = self._classes(attrs)
        if tag == "a" and ("result__a" in classes or "result-link" in classes):
            self._start("title", tag)
            self._href = dict(attrs).get("href", "") or ""
        elif "result__snippet" in classes or "result-snippet" in classes:
            self._start("snippet", tag)

    def handle_endtag(self, tag: str) -> None:
        if self._capture and tag == self._tag:
            self._finish()

    def handle_data(self, data: str) -> None:
        if self._capture:
            self._buffer.append(data)

    def _start(self, kind: str, tag: str) -> None:
        if self._capture:
            self._finish()
        self._capture, self._tag, self._buffer = kind, tag, []
        if kind == "title":
            self._href = ""

    def _finish(self) -> None:
        text = _collapse("".join(self._buffer))
        if self._capture == "title" and text:
            self.results.append({"title": text[:200], "url": _result_url(self._href), "snippet": ""})
        elif self._capture == "snippet" and text and self.results:
            self.results[-1]["snippet"] = text[:400]
        self._capture, self._tag, self._buffer, self._href = "", "", [], ""


def _result_url(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if parsed.hostname and parsed.hostname.endswith("duckduckgo.com"):
        target = parse_qs(parsed.query).get("uddg")
        if target:
            href = unquote(target[0])
    parsed = urlparse(href)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    return href[:500]


SEARCH_ENDPOINTS = (
    "https://html.duckduckgo.com/html/?q=",
    "https://lite.duckduckgo.com/lite/?q=",
)


def search_web(query: str, max_results: int = 5) -> Dict:
    text = " ".join(str(query or "").split())[:200]
    if not text:
        raise WebError("Consulta vacía.")
    limit = max(1, min(int(max_results or 5), 8))
    errors: List[str] = []
    for endpoint in SEARCH_ENDPOINTS:
        try:
            response = _open(endpoint + quote_plus(text), SEARCH_TIMEOUT)
            with response:
                content_type = response.headers.get_content_type()
                if content_type not in ALLOWED_TYPES:
                    errors.append(f"tipo {content_type}")
                    continue
                raw = _read_body(response, MAX_BYTES)
                charset = response.headers.get_content_charset() or "utf-8"
            parser = _ResultParser()
            parser.feed(_decode(raw, charset))
            parser.close()
            seen = set()
            results = []
            for item in parser.results:
                if not item["url"] or item["url"] in seen:
                    continue
                seen.add(item["url"])
                results.append(item)
                if len(results) >= limit:
                    break
            if results:
                return {"status": "success", "query": text, "results": results, "engine": urlparse(endpoint).hostname}
            errors.append("sin resultados")
        except (WebError, URLError, OSError, socket.timeout) as exc:
            errors.append(tls.certificate_problem(exc, urlparse(endpoint).hostname or "") or str(exc))
    raise WebError("Búsqueda sin resultados (" + "; ".join(errors[:2]) + ").")
