"""Error types for the paper-search MCP server.

One place for the taxonomy the tool layer reports: a provider raises a specific
failure, and the download chain turns its `reason` into the per-source status
the caller sees. Every failure carries the provider name and, when there was
one, the HTTP status, so a rate limit (429), a bot-challenge page and a plain
"not held" answer stay distinguishable.
"""


class PaperSearchError(Exception):
    """Base class for paper-search failures."""


class ProviderError(PaperSearchError):
    """A provider (API, repository or mirror) call failed.

    `reason` is the machine-readable class the download chain reports:
    "failed" by default, narrowed by the subclasses below.
    """

    reason = "failed"

    def __init__(self, provider: str, detail: str = "", *, status: int | None = None):
        self.provider = provider
        self.status = status
        self.detail = detail
        message = f"{provider}: {detail}" if detail else provider
        if status is not None:
            message = f"{message} (HTTP {status})"
        super().__init__(message)


class RateLimitedError(ProviderError):
    """A provider refused the request for exceeding its rate limit (HTTP 429)."""

    reason = "rate_limited"

    def __init__(
        self,
        provider: str,
        detail: str = "",
        *,
        status: int = 429,
        retry_after: float | None = None,
    ):
        self.retry_after = retry_after
        super().__init__(provider, detail, status=status)


class SourceBlockedError(ProviderError):
    """A provider answered with a bot-challenge page or refused the client."""

    reason = "blocked_by_bot_challenge"


class BlockedUrlError(PaperSearchError):
    """A URL was refused before it was fetched (scheme, credentials, private host)."""
