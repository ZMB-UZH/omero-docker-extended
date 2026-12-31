# AI Agent Web Research Stack

Crawl4AI is an optional Linux development tool, separate from OMERO.
Choose it when a rendered capture helps. For a known source, a direct read,
registry API or browser may be simpler. Search snippets are not primary evidence.

## Core Pattern

1. Search the repo, local docs, and user-provided links first.
2. Prefer official docs, release notes, source repositories, standards pages, and issue trackers.
3. Use bounded public-web discovery to find the smallest set of relevant sources.
4. Read the relevant sections with a suitable reader.
5. For interactive sites, inspect the rendered page. Respect access restrictions.
6. Audit source quality, dates, and contradictions before making claims.
7. Reuse sessions, cache results, and back off instead of hammering a site.

## Safe Defaults

- Bias toward free, built-in, open-source, or self-hostable tooling when the task allows.
- Prefer deterministic browser control and repeatable extraction over one-off manual wandering.
- The reader uses a fresh headless browser, verified HTTPS, and robots checks.
- Keep URLs, dates, versions, and access times with your notes so later answers stay traceable.

## Install And Use

Use Linux with Python 3.14 for the qualified dependency lock. Install once:

```bash
python3 tools/crawl4ai_research.py setup
python3 tools/crawl4ai_research.py read "<public-source>"
```

Later source reads use `python3 tools/crawl4ai_research.py read "<url>"` with
optional `--selector` and `--max-chars`. Output identifies the source, final URL,
access time, HTTP status, full-text digest and any truncation. Read further
relevant sections when truncated; never label an excerpt a complete review.
Each invocation retains a private receipt directory with the requested scope,
native URL, status, success, errors, full extracted text and provider version.
The native capture is hashed and written before validation; denied, empty and
failed results remain available without being accepted as research. Process
failures and timeouts receive separate diagnostics, never invented native results.
Known challenge pages fail closed. Review every extract for the requested
subject and reject navigation-only or otherwise wrong-scope content; no status
code or automatic check can establish semantic completeness.
Registry/account APIs still supply structured metadata and authenticated
repository operations. PDF processing and authenticated browser profiles are
not part of this reader's qualified surface.

`AGENT_CRAWL4AI_HOME` or XDG data paths hold isolated environments, packages,
Chromium and cache outside the checkout. Environment identities include the
Python version and both hash-pinned dependency and build-tool locks. Installation is explicit;
reads do not download packages or modify global MCP configuration. Missing Linux
browser libraries must be installed using the official Playwright instructions,
not by weakening browser checks. No production container or deployment env is changed.
Full captures stay in owner-only `receipts/read-*` directories under that same
external home. They are not uploaded, indexed or copied into the repository.

## Optional receipts

`tools/agent_preflight.py begin` runs only what you select: `--query` for a
current-index search, repeated `--research-url` for public pages, or `--caveman`
to display the style guide. With no flags it does nothing. No helper is
required by Git, editors, or the publication contract.

For a selected run, `python3 tools/agent_preflight.py check` validates the
private receipt under XDG state. A failed run invalidates its previous receipt.
Expired receipts and changed policies require a new run to claim current
evidence. Never present an unsuccessful read as a successful capture. Choose
another permitted method when appropriate and disclose material gaps.

## Qualification

Run `python3 -m pytest -q tests/test_agent_preflight.py tests/test_crawl4ai_research.py`
and the existing agent, CocoIndex, Caveman and README contract suites. For a
runtime change, provision a fresh external environment and read official HTTPS
documentation on Linux. Test real browser extraction, denied/empty/error results,
truncation, timeouts, credential isolation and the gate's refusal paths. Reuse
unchanged receipts; do not recrawl sites merely to inflate a test count.

When updating a parser dependency, qualify both the default Markdown extraction
and a CSS-scoped read against known content. Keep compatibility and security
minimums in `crawl4ai.in` so re-resolving the lock cannot silently drop them.
Review the resulting dependency diff and refresh the source audit's lock
digests before rerunning the unfiltered advisory checks.

The base Crawl4AI distribution requires NLTK even though this reader exposes no
model training/loading APIs. The reader uses the official NLTK 3.10.4 release
wheel, verified by its SHA-256. This fixed release replaces the temporary
patched-source exception; no advisory ignore or package override remains.
Each read verifies the installed version and direct-URL provenance and retains
that identity in its native evidence. Installation uses hash-locked binary
distributions and checks the complete dependency graph.

Direct-URL requirements need explicit scanner inventory. The matching
`crawl4ai-source/nltk.cdx.xml` records the real version, release URL and digest.
`source_advisory_guard.py` binds that inventory to all runtime/build lock bytes
and rejects any active OSV configuration in its directory. Its prerequisite
audit uses the pinned scanner with an empty configuration and `--all-packages`.
The audit requires the expected package identity and zero findings while
preserving raw output, diagnostics and return status. A report omitting the
source component is incomplete, not clean. Changed inputs, additional findings
or missing evidence block the workflow; never relabel a dependency or filter
findings to pass. Qualify upstream regressions and real Crawl4AI extraction
before updating this pin. Do not enable NLP, LLM or PDF extras.

## Hard Boundaries

- Do not bypass CAPTCHAs, paywalls, rate limits, bot checks, geo blocks, login walls, or access controls.
- Do not rotate identities, scrape against explicit denial signals, or simulate evasive traffic.
- Do not paste PATs, passwords, cookies, or internal-only URLs into public-web tools.
- If a site requires authentication or human verification, stop and ask for a permitted session or alternate source.
- Do not expose this CLI as a remote URL-fetching service. Public-address checks
  are input validation, not DNS pinning or a network sandbox. Use an unprivileged
  development account and do not point the crawler at production administration.

## Upstream References

- [Crawl4AI 0.9.7 release](https://github.com/unclecode/crawl4ai/releases/tag/v0.9.7)
- [Tagged changelog](https://github.com/unclecode/crawl4ai/blob/v0.9.7/CHANGELOG.md)
- [NLTK 3.10.4 release](https://github.com/nltk/nltk/releases/tag/v3.10.4)
- [Installation](https://docs.crawl4ai.com/core/installation/)
- [Browser and crawler configuration](https://docs.crawl4ai.com/core/browser-crawler-config/)
- [License and attribution](https://github.com/unclecode/crawl4ai/blob/v0.9.7/LICENSE)

This product includes software developed by UncleCode (<https://x.com/unclecode>)
as part of the Crawl4AI project (<https://github.com/unclecode/crawl4ai>).

Use the repo-local skills `web-discovery`, `site-extract`, `browser-fallback`, `source-audit`, and `compliance-and-rate-limit` to apply this stack in small, auditable steps.
