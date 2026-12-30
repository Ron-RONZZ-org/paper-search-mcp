# ronzz fork notes

This repository is the ronzz.ORG fork of
[`openags/paper-search-mcp`](https://github.com/openags/paper-search-mcp).

- **Source of truth:** `forgejo.ronzz.org/ronzz-org/paper-search-mcp`
- **Mirror (CI):** `github.com/Ron-RONZZ-org/paper-search-mcp`
- **Container:** `ghcr.io/ron-ronzz-org/paper-search-mcp:sha-<short>` (linux/arm64)

## Differences from upstream

- Sci-Hub uses a mirror list (`sci-hub.ru`, `sci-hub.st`, `sci-hub.se`), not a
  single URL. Upstream defaults to `sci-hub.se`, which does not resolve from
  `ronzz-linux-server-2`; on 2026-11-19 `sci-hub.st` answered a DDoS-Guard 403
  from this host while `sci-hub.ru` served PDFs. The per-call
  `scihub_base_url` argument is tried first and then the list.
- `.github/workflows/image.yml` builds and publishes the arm64 image and runs
  two boot smokes (tool inventory, streamable-http startup).
- `PAPER_SEARCH_MCP_ALLOWED_HOSTS` / `PAPER_SEARCH_MCP_ALLOWED_ORIGINS`
  (comma-separated) widen FastMCP's DNS-rebinding allowlist. FastMCP pins a
  localhost-only list when the server object is constructed (its default host
  is `127.0.0.1`), so setting `--host 0.0.0.0` later is not enough: a client
  on a container network sending `Host: paper-search:8000` gets HTTP 421.
- Sci-Hub downloads try a **mirror list** in order: `sci-hub.ru`,
  `sci-hub.st`, `sci-hub.se`. A per-call `scihub_base_url` / `base_url` is
  tried first and then the list. `PAPER_SEARCH_MCP_SCIHUB_MIRRORS`
  (comma-separated) replaces the built-in list. A mirror that returns a PDF
  which does not match the expected title/DOI is skipped and its file deleted.

- Downloaded PDFs written via `tempfile.NamedTemporaryFile` (`server._download_from_url`, arXiv, Semantic Scholar, `public_pdf.save_verified_pdf`) are chmod'd `0644` before the atomic rename: `/downloads` is shared with the wiki writer (uid 100) and opencode (uid 1001), and `NamedTemporaryFile` creates `0600` files those readers cannot open.

## Download chain robustness (2026-12-30)

- `download_with_fallback` is bounded by `PAPER_SEARCH_MCP_DOWNLOAD_DEADLINE_SECONDS` (default 90 s); each repository search and each HTTP request in the chain gets 10 s. A client cancellation (`CancelledError`) is re-raised after logging, so the chain stops starting further sources. Failure text is one line per stage: `stage:reason elapsed, detail` with reason `blocked_by_bot_challenge`, `rate_limited`, `timeout`, `not_held`, `skipped` or `failed`.
- `get_crossref_paper_by_doi` retries 429 with `Retry-After`/backoff (3 attempts) and raises a `ToolError` naming the failure instead of returning `{}`; a definitive 404 is also a `ToolError`. No personal contact address is baked in: Crossref/OpenAlex send `mailto` only when `PAPER_SEARCH_MCP_CONTACT_EMAIL` / `PAPER_SEARCH_MCP_OPENALEX_EMAIL` (or `PAPER_SEARCH_MCP_UNPAYWALL_EMAIL`) is configured for the deployment.
- Europe PMC and PMC recognise a bot-challenge page (Cloudflare "Just a moment...", PMC proof-of-work "Preparing to download") and report `blocked_by_bot_challenge` with the host named, instead of "not a PDF".
- OpenAIRE now queries the Graph API (`https://api.openaire.eu/graph/v3/research-products`, 10 s timeout); the old `/search/researchProducts` endpoint answers 405 from the gateway.
- New tool `download_url(url, expected_title, expected_doi, filename, save_path)`: fetches a public https URL (private/loopback/link-local addresses refused, redirects re-checked hop by hop, 100 MB cap, 15 s connect) and only saves a PDF whose text matches the title/DOI hints; returns `path`, `bytes`, `sha256`, `verified`, `source_url`, `retrieved_at`.

## Updating from upstream

```bash
git remote add upstream https://github.com/openags/paper-search-mcp.git  # once
git fetch upstream
git merge upstream/main
```

Keep the Sci-Hub default change on top; resolve conflicts in
`paper_search_mcp/server.py` and `paper_search_mcp/academic_platforms/sci_hub.py`.
