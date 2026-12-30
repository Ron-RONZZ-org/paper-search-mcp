"""Download chain robustness: errors, deadline, SSRF guard, download_url, OpenAIRE Graph."""
import asyncio
import hashlib
import os
import socket
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from paper_search_mcp import download_guard, server
from paper_search_mcp.academic_platforms import crossref
from paper_search_mcp.academic_platforms.openaire import OpenAiresearcher
from paper_search_mcp.download_guard import bot_challenge_kind, validate_public_https_url
from paper_search_mcp.errors import BlockedUrlError, RateLimitedError


def _response(status_code=200, *, headers=None, content=b"", json_body=None):
    return SimpleNamespace(
        status_code=status_code,
        headers=headers or {},
        content=content,
        text=content.decode("utf-8", "replace"),
        json=(lambda: json_body) if json_body is not None else (lambda: {}),
        raise_for_status=lambda: None,
    )


# --- Crossref errors -------------------------------------------------------

def test_crossref_retries_429_with_retry_after_then_raises():
    searcher = crossref.CrossRefSearcher()
    responses = [
        _response(429, headers={"Retry-After": "0"}),
        _response(429, headers={"Retry-After": "0"}),
        _response(429, headers={"Retry-After": "0"}),
    ]
    with (
        patch.object(searcher.session, "get", side_effect=responses) as get,
        patch.object(crossref.time, "sleep") as sleep,
    ):
        with pytest.raises(RateLimitedError) as excinfo:
            searcher.get_paper_by_doi("10.1073/pnas.070039597")
    assert excinfo.value.provider == "crossref"
    assert excinfo.value.status == 429
    assert get.call_count == crossref.RATE_LIMIT_ATTEMPTS
    assert sleep.call_count == crossref.RATE_LIMIT_ATTEMPTS - 1


def test_crossref_404_returns_none():
    searcher = crossref.CrossRefSearcher()
    with patch.object(searcher.session, "get", return_value=_response(404)):
        assert searcher.get_paper_by_doi("10.1/missing") is None


def test_crossref_does_not_send_a_placeholder_mailto(monkeypatch):
    for name in (
        "PAPER_SEARCH_MCP_CONTACT_EMAIL",
        "PAPER_SEARCH_MCP_UNPAYWALL_EMAIL",
        "CONTACT_EMAIL",
        "UNPAYWALL_EMAIL",
    ):
        monkeypatch.delenv(name, raising=False)
    searcher = crossref.CrossRefSearcher()
    assert searcher.contact_email == ""
    assert "mailto" not in searcher.session.headers["User-Agent"]


def test_crossref_uses_configured_contact_email(monkeypatch):
    monkeypatch.setenv("PAPER_SEARCH_MCP_CONTACT_EMAIL", "contact@example.org")
    searcher = crossref.CrossRefSearcher()
    assert searcher.contact_email == "contact@example.org"
    assert "mailto:contact@example.org" in searcher.session.headers["User-Agent"]


def test_get_crossref_paper_by_doi_raises_tool_error_on_rate_limit():
    with patch.object(
        server.crossref_searcher,
        "get_paper_by_doi",
        side_effect=RateLimitedError("crossref", "rate-limited"),
    ):
        with pytest.raises(ToolError) as excinfo:
            asyncio.run(server.get_crossref_paper_by_doi("10.1073/pnas.070039597"))
    assert "429" in str(excinfo.value)


def test_get_crossref_paper_by_doi_raises_tool_error_on_404():
    with patch.object(server.crossref_searcher, "get_paper_by_doi", return_value=None):
        with pytest.raises(ToolError) as excinfo:
            asyncio.run(server.get_crossref_paper_by_doi("10.1/unknown"))
    assert "404" in str(excinfo.value)


# --- failure classification and deadline -----------------------------------

@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("europepmc: Cloudflare challenge at https://...", "blocked_by_bot_challenge"),
        ("blocked_by_bot_challenge (served a PMC proof-of-work challenge page)", "blocked_by_bot_challenge"),
        ("Crossref rate-limited (HTTP 429)", "rate_limited"),
        ("openaire: timeout (10s) searching 'x'", "timeout"),
        ("europepmc: paper X does not have a downloadable PDF", "not_held"),
        ("science: something else", "failed"),
    ],
)
def test_failure_reason_classification(text, expected):
    assert server._failure_reason(text) == expected


def test_download_with_fallback_deadline_abandons_the_chain(monkeypatch):
    async def slow_steps(*args, **kwargs):
        await asyncio.sleep(5)
        return None

    monkeypatch.setenv("PAPER_SEARCH_MCP_DOWNLOAD_DEADLINE_SECONDS", "0.05")
    with patch.object(server, "_download_with_fallback_steps", side_effect=slow_steps):
        result = asyncio.run(
            server.download_with_fallback(
                source="arxiv", paper_id="1234.5678", doi="10.1/x", title="t"
            )
        )
    assert "deadline:timeout" in result
    assert "OA fallback chain" in result


def test_download_with_fallback_deadline_env_rejects_bad_values(monkeypatch):
    monkeypatch.setenv("PAPER_SEARCH_MCP_DOWNLOAD_DEADLINE_SECONDS", "not-a-number")
    assert server._download_deadline_seconds() == server.DEFAULT_DOWNLOAD_DEADLINE_SECONDS
    monkeypatch.setenv("PAPER_SEARCH_MCP_DOWNLOAD_DEADLINE_SECONDS", "-3")
    assert server._download_deadline_seconds() == server.DEFAULT_DOWNLOAD_DEADLINE_SECONDS
    monkeypatch.setenv("PAPER_SEARCH_MCP_DOWNLOAD_DEADLINE_SECONDS", "42")
    assert server._download_deadline_seconds() == 42.0


def test_download_with_fallback_cancellation_is_re_raised():
    async def cancelled_steps(*args, **kwargs):
        raise asyncio.CancelledError()

    with patch.object(server, "_download_with_fallback_steps", side_effect=cancelled_steps):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(server.download_with_fallback(source="arxiv", paper_id="x"))


def test_repository_search_is_bounded_to_the_request_timeout():
    def slow_search(query, max_results=3):
        time.sleep(0.3)
        return []

    searcher = SimpleNamespace(search=slow_search)
    with (
        patch.object(server, "europepmc_searcher", searcher),
        patch.object(server, "openalex_searcher", SimpleNamespace(search=lambda q, max_results=3: [])),
        patch.object(server, "core_searcher", SimpleNamespace(search=lambda q, max_results=3: [])),
        patch.object(server, "openaire_searcher", SimpleNamespace(search=lambda q, max_results=3: [])),
        patch.object(server, "pmc_searcher", SimpleNamespace(search=lambda q, max_results=3: [])),
        patch.object(server, "arxiv_searcher", SimpleNamespace(search=lambda q, max_results=3: [])),
        patch.object(server, "DOWNLOAD_REQUEST_TIMEOUT_SECONDS", 0.05),
    ):
        result, error = asyncio.run(
            server._try_repository_fallback("10.1/x", "Some title", "/tmp")
        )
    assert result is None
    assert "europepmc:timeout" in error


# --- URL guard --------------------------------------------------------------

def _public_addrinfo(host, port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]


def _private_addrinfo(host, port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port or 443))]


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/paper.pdf",
        "https://user:pass@example.org/paper.pdf",
        "https://localhost/paper.pdf",
        "https://paper-search/paper.pdf",
        "https://printer.local/paper.pdf",
        "https://example.org:443@10.0.0.1/paper.pdf",
        "",
    ],
)
def test_guard_rejects_bad_schemes_hosts_and_credentials(url):
    with pytest.raises(BlockedUrlError):
        validate_public_https_url(url)


def test_guard_rejects_private_resolution():
    with patch.object(download_guard.socket, "getaddrinfo", side_effect=_private_addrinfo):
        with pytest.raises(BlockedUrlError):
            validate_public_https_url("https://internal.example.org/paper.pdf")


def test_guard_accepts_public_https():
    with patch.object(download_guard.socket, "getaddrinfo", side_effect=_public_addrinfo):
        assert (
            validate_public_https_url("https://example.org/paper.pdf")
            == "https://example.org/paper.pdf"
        )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"<title>Just a moment...</title><script src='https://challenges.cloudflare.com/x.js'>", "Cloudflare challenge"),
        (b"<h1>Preparing to download ...</h1><script>const POW_CHALLENGE = 'x'</script>", "PMC proof-of-work challenge"),
        (b"<td>DDoS-Guard</td>", "DDoS-Guard challenge"),
        (b"<html><body>hello</body></html>", None),
    ],
)
def test_bot_challenge_detection(body, expected):
    assert bot_challenge_kind(body, "text/html") == expected


def _fake_client_factory(handler):
    real_client = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs.pop("follow_redirects", None)
        return real_client(
            transport=httpx.MockTransport(handler),
            follow_redirects=False,
            timeout=kwargs.get("timeout", 5),
        )

    return factory


def test_fetch_public_pdf_returns_pdf_bytes():
    def handler(request):
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.7 ok")

    with (
        patch.object(download_guard.socket, "getaddrinfo", side_effect=_public_addrinfo),
        patch.object(server.httpx, "AsyncClient", _fake_client_factory(handler)),
    ):
        content, reason = asyncio.run(
            server._fetch_public_pdf_bytes("https://example.org/paper.pdf")
        )
    assert content == b"%PDF-1.7 ok"
    assert reason == ""


def test_fetch_public_pdf_reports_cloudflare_challenge():
    body = b"<title>Just a moment...</title><script src=https://challenges.cloudflare.com/x.js></script>"

    def handler(request):
        return httpx.Response(403, headers={"content-type": "text/html"}, content=body)

    with (
        patch.object(download_guard.socket, "getaddrinfo", side_effect=_public_addrinfo),
        patch.object(server.httpx, "AsyncClient", _fake_client_factory(handler)),
    ):
        content, reason = asyncio.run(
            server._fetch_public_pdf_bytes("https://example.org/paper.pdf")
        )
    assert content is None
    assert reason.startswith("blocked_by_bot_challenge")
    assert "Cloudflare challenge" in reason


def test_fetch_public_pdf_rejects_html_200():
    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>login</html>")

    with (
        patch.object(download_guard.socket, "getaddrinfo", side_effect=_public_addrinfo),
        patch.object(server.httpx, "AsyncClient", _fake_client_factory(handler)),
    ):
        content, reason = asyncio.run(
            server._fetch_public_pdf_bytes("https://example.org/paper.pdf")
        )
    assert content is None
    assert reason.startswith("not_a_pdf")


def test_fetch_public_pdf_rechecks_redirect_targets():
    def handler(request):
        if str(request.url) == "https://example.org/start.pdf":
            return httpx.Response(302, headers={"location": "https://internal.example/x.pdf"})
        return httpx.Response(200, content=b"%PDF-1.7")

    def addrinfo(host, port, *args, **kwargs):
        if host == "internal.example":
            return _private_addrinfo(host, port)
        return _public_addrinfo(host, port)

    with (
        patch.object(download_guard.socket, "getaddrinfo", side_effect=addrinfo),
        patch.object(server.httpx, "AsyncClient", _fake_client_factory(handler)),
    ):
        content, reason = asyncio.run(
            server._fetch_public_pdf_bytes("https://example.org/start.pdf")
        )
    assert content is None
    assert reason.startswith("blocked_url")


# --- download_url tool ------------------------------------------------------

def test_download_url_requires_an_identity_hint():
    with pytest.raises(ToolError) as excinfo:
        asyncio.run(server.download_url("https://example.org/paper.pdf"))
    assert "expected_title or expected_doi" in str(excinfo.value)


def test_download_url_saves_a_verified_pdf_and_reports_provenance():
    content = b"%PDF-1.7\nverified content"
    with tempfile.TemporaryDirectory() as save_path:
        with (
            patch.object(
                server,
                "_fetch_public_pdf_bytes",
                AsyncMock(return_value=(content, "")),
            ),
            patch.object(server, "_pdf_matches_expected", return_value=True),
        ):
            result = asyncio.run(
                server.download_url(
                    "https://example.org/papers/paper.pdf",
                    expected_title="Navigation-related structural change",
                    expected_doi="10.1073/pnas.070039597",
                    save_path=save_path,
                )
            )
        path = result["path"]
        assert path == os.path.join(save_path, "paper.pdf")
        assert result["bytes"] == len(content)
        assert result["sha256"] == hashlib.sha256(content).hexdigest()
        assert result["verified"] == "title+doi"
        assert result["source_url"] == "https://example.org/papers/paper.pdf"
        assert "retrieved_at" in result
        assert os.stat(path).st_mode & 0o777 == 0o644
        with open(path, "rb") as saved:
            assert saved.read() == content


def test_download_url_refuses_an_identity_mismatch():
    with tempfile.TemporaryDirectory() as save_path:
        with (
            patch.object(
                server,
                "_fetch_public_pdf_bytes",
                AsyncMock(return_value=(b"%PDF-1.7 wrong", "")),
            ),
            patch.object(server, "_pdf_matches_expected", return_value=False),
        ):
            with pytest.raises(ToolError) as excinfo:
                asyncio.run(
                    server.download_url(
                        "https://example.org/paper.pdf",
                        expected_title="Expected",
                        save_path=save_path,
                    )
                )
        assert "does not match" in str(excinfo.value)
        assert os.listdir(save_path) == []


def test_download_url_reports_fetch_failures():
    with patch.object(
        server,
        "_fetch_public_pdf_bytes",
        AsyncMock(return_value=(None, "blocked_by_bot_challenge (served a Cloudflare challenge page, HTTP 403)")),
    ):
        with pytest.raises(ToolError) as excinfo:
            asyncio.run(
                server.download_url(
                    "https://example.org/paper.pdf", expected_title="Expected"
                )
            )
    assert "blocked_by_bot_challenge" in str(excinfo.value)


# --- OpenAIRE Graph API -----------------------------------------------------

_GRAPH_RESULT = {
    "id": "doi_dedup___::abc",
    "type": "publication",
    "mainTitle": "Navigation-related structural change in the hippocampi of taxi drivers",
    "publicationDate": "2000-03-14",
    "authors": [
        {"fullName": "Maguire, E A", "name": "E. A.", "surname": "Maguire", "rank": 1},
        {"fullName": "Gadian, D G", "name": "D. G.", "surname": "Gadian", "rank": 2},
    ],
    "pids": [
        {"scheme": "doi", "value": "10.1073/pnas.070039597"},
        {"scheme": "pmc", "value": "PMC18253"},
    ],
    "bestAccessRight": {"code": "c_abf2", "label": "OPEN"},
    "publisher": "National Academy of Sciences",
    "language": {"code": "eng", "label": "English"},
    "instances": [
        {
            "urls": ["https://doi.org/10.1073/pnas.070039597"],
            "accessRight": {"label": "OPEN"},
        }
    ],
    "descriptions": ["Structural MRIs of the brains of humans..."],
    "subjects": [{"subject": {"value": "navigation"}}],
}


def test_openaire_graph_parser_extracts_metadata():
    paper = OpenAiresearcher()._parse_graph_result(_GRAPH_RESULT)
    assert paper is not None
    assert paper.source == "openaire"
    assert paper.title.startswith("Navigation-related structural change")
    assert paper.doi == "10.1073/pnas.070039597"
    assert paper.authors == ["Maguire, E A", "Gadian, D G"]
    assert paper.published_date is not None and paper.published_date.year == 2000
    assert paper.extra["open_access"] is True
    assert paper.extra["pmcid"] == "PMC18253"
    assert paper.extra["language"] == "eng"
    assert paper.pdf_url == ""


def test_openaire_graph_parser_rejects_empty_result():
    assert OpenAiresearcher()._parse_graph_result({}) is None


def test_openaire_search_uses_graph_endpoint_with_ten_second_timeout():
    searcher = OpenAiresearcher()
    response = _response(200, json_body={"header": {"numFound": 1}, "results": [_GRAPH_RESULT]})
    with patch.object(searcher.session, "get", return_value=response) as get:
        papers = searcher.search("taxi drivers", max_results=3)
    assert len(papers) == 1
    args, kwargs = get.call_args
    assert args[0] == "https://api.openaire.eu/graph/v3/research-products"
    assert kwargs["timeout"] == 10.0
    assert kwargs["params"]["search"] == "taxi drivers"
