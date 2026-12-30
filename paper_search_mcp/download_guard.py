"""Guards for fetching a caller-supplied URL and for recognising bot challenges.

The `download_url` tool fetches a URL the model picked from a search result.
That URL is third-party data, so before any byte is requested:

- the scheme must be https and the URL must carry no credentials;
- internal names (single-label hosts, .local, .internal, .localhost) are refused;
- every address the host resolves to must be globally routable (loopback,
  private, link-local, CGNAT and the cloud metadata address are refused);
- redirects are followed by hand and each hop is checked again.

`bot_challenge_kind` names the challenge pages the open-access hosts now serve
to non-browser clients (PMC's proof-of-work interstitial, Cloudflare's
"Just a moment", DDoS-Guard), so a caller gets "blocked by a bot challenge"
instead of "not a PDF".
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

from .errors import BlockedUrlError

_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".home.arpa", ".lan", ".localdomain")

_CHALLENGE_MARKERS = (
    # (label, any-of markers)
    ("PMC proof-of-work challenge", ("preparing to download", "cloudpmc-viewer-pow")),
    ("Cloudflare challenge", ("just a moment...", "challenges.cloudflare.com")),
    ("DDoS-Guard challenge", ("ddos-guard",)),
    ("Cloudflare block", ("attention required! | cloudflare",)),
)


def validate_public_https_url(url: str) -> str:
    """Return the stripped URL when it is a public https URL, else raise BlockedUrlError."""
    candidate = (url or "").strip()
    if not candidate:
        raise BlockedUrlError("download_url requires a non-empty URL")
    try:
        parts = urlsplit(candidate)
    except ValueError as exc:
        raise BlockedUrlError(f"cannot parse URL {candidate!r}: {exc}") from exc
    if parts.scheme.lower() != "https":
        raise BlockedUrlError(
            f"only https URLs are fetched, got scheme {parts.scheme!r} in {candidate}"
        )
    if parts.username or parts.password:
        raise BlockedUrlError("URLs with embedded credentials are refused")
    host = (parts.hostname or "").strip().rstrip(".").lower()
    if not host:
        raise BlockedUrlError(f"URL {candidate!r} has no host")
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
        raise BlockedUrlError(f"refusing internal host {host!r}")
    if "." not in host and ":" not in host:
        raise BlockedUrlError(f"refusing single-label host {host!r}")

    try:
        addresses = {
            info[4][0]
            for info in socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
        }
    except socket.gaierror as exc:
        raise BlockedUrlError(f"cannot resolve host {host!r}: {exc}") from exc
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            raise BlockedUrlError(f"host {host!r} resolved to an unparseable address {address!r}")
        if not ip.is_global:
            raise BlockedUrlError(
                f"host {host!r} resolves to non-public address {address}; refused"
            )
    return candidate


def bot_challenge_kind(content: bytes, content_type: str = "") -> str | None:
    """Name the bot-challenge page in `content`, or None when it is not one."""
    head = (content or b"")[:8192].decode("latin-1", "replace").lower()
    kind_text = (content_type or "").lower()
    for name, markers in _CHALLENGE_MARKERS:
        if any(marker in head for marker in markers):
            return name
    if "text/html" in kind_text and "captcha" in head:
        return "bot challenge"
    return None
