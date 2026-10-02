# Changelog

All notable changes to PickLens are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses semantic versioning.

## [0.1.0] - 2026-10-02

First public release.

### Added

- MCP server over streamable HTTP (`/mcp`) and stdio, plus an HTTP API and a web page.
- Tools: `research_guides`, `search_listings`, `inspect_products`, `find_offers`, `search_product`,
  `get_specs`, `get_reviews`, `fetch_page`, `submit_judgment`, `submit_extraction`, and the
  `best_product_research` prompt.
- Site adapters for Rozetka, Prom, OLX, Epicentr, Comfy, Foxtrot, Allo, Moyo, Eldorado, Hotline and
  manufacturer sites; any other shop through web search.
- Fetch cascade with per-domain rate limits, retries, cookie reuse and SSRF protection.
- Model identity checks with agent-in-the-loop judgments and a golden-set evaluation.
- Product cards across shops, explicit price and rating fields, relevance ranking.
- API keys with an admin for issuing and revoking user keys, and a call journal for every request.
