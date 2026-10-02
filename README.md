<div align="center">

# PickLens

**Product research for AI agents.** PickLens searches every shop, opens the pages agents cannot reach,
checks that a page is really the product you asked for, and hands your agent the evidence to pick the best buy.

[![License: AGPL v3](https://img.shields.io/badge/license-AGPL--3.0-blue?style=flat-square)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-streamable%20HTTP%20%7C%20stdio-6E56CF?style=flat-square)](#connect-your-agent)
[![CI](https://github.com/picklens/picklens/actions/workflows/ci.yml/badge.svg)](https://github.com/picklens/picklens/actions/workflows/ci.yml)

[Connect your agent](#connect-your-agent) · [Tools](#tools) · [How it works](#how-it-works) ·
[Self-host](#self-host) · [Responsible use](#responsible-use)

</div>

---

## Why PickLens

Ask an agent to *"find the best mesh office chair with a headrest under 4,000 UAH"* and it usually fails
in three places:

1. **It cannot open the shops.** Marketplaces sit behind Cloudflare and bot checks, render prices with
   JavaScript and answer bots with captcha pages.
2. **It mixes up products.** `RB38T600FSA` and `RB38T603FSA` are different fridges with different specs;
   a chair called *B-710* from one brand is not headphones called *B710* from another.
3. **It stops at the first page.** Real research means reading buying guides, scanning dozens of shops,
   checking specs and reviews of every candidate and comparing prices for the finalists.

PickLens does the legwork and keeps your agent in charge of the judgment:

- **Every shop in one call.** Site adapters for the large Ukrainian retailers and marketplaces, plus any
  other shop that web search finds, including small ones with better prices.
- **Pages agents cannot open.** A fetch cascade (plain HTTP → browser-grade TLS → headless browsers) with
  per-domain rate limits, retries and a strict guard against private network addresses.
- **Verified identity.** A page counts for a model only when its model code, brand and suffix match;
  near-misses come back as `needs_judgment` for the agent to decide instead of being silently merged.
- **Evidence, not opinions.** Every value carries its source URL, fetch time, extractor and the raw
  snippet it came from. PickLens never calls an LLM itself; the agent that asked does the reasoning.
- **Built for research.** Buying guides, product cards across shops, batch inspection of 20 pages at a
  time with your criteria as focus words, full customer reviews and a step-by-step research prompt.

Coverage today: Rozetka, Prom, OLX, Epicentr, Comfy, Foxtrot, Allo, Moyo, Eldorado, Hotline and
manufacturer sites in Ukraine, plus any shop reachable through web search. More countries are on the
[roadmap](#roadmap).

## Connect your agent

### Hosted

Use the hosted endpoint with an API key. One URL works in every MCP client:

```
https://picklens.ai/mcp
```

Send the key as `Authorization: Bearer <key>`. Clients that cannot set headers, such as Claude custom
connectors, can put the key in the path instead: `https://picklens.ai/mcp/<key>` (no OAuth).

**Claude (claude.ai and Claude Desktop):** Settings → Connectors → Add custom connector → paste
`https://picklens.ai/mcp/<key>` and pick "no OAuth".

**Claude Code:**

```bash
claude mcp add --transport http picklens https://picklens.ai/mcp --header "Authorization: Bearer <key>"
```

**Cursor, VS Code, Windsurf and other clients** (`mcp.json`):

```json
{
  "mcpServers": {
    "picklens": {
      "url": "https://picklens.ai/mcp",
      "headers": { "Authorization": "Bearer <key>" }
    }
  }
}
```

### Local (stdio)

Run the MCP server on your machine against a hosted or self-hosted API:

```bash
PICKLENS_API_URL=https://picklens.ai PICKLENS_API_KEY=<key> uv run picklens-mcp
```

## Tools

| Tool | What it does |
| --- | --- |
| `research_guides` | Finds and reads buying guides ("how to choose…", "what to look for…", current rankings) and returns their headings and paragraphs with URLs, so the agent can set selection criteria. |
| `search_listings` | Searches every shop by keywords, with up to 10 alternative wordings or brands per call, a price range and a used-goods filter. Returns product cards (one model across shops) and ranked listings with explicit price, old price, price kind, product rating and seller rating. |
| `inspect_products` | Reads up to 20 product pages in one call and returns a compact summary of each: price, availability, specs with your focus words first, matching description sentences, rating and up to 30 full reviews. |
| `find_offers` | Every shop that sells one exact model, including small shops found by web search, with identity checks against neighbouring models and other brands. |
| `search_product` / `get_specs` / `get_reviews` | Verified specs with confidence and sources, offers and reviews for a model code. Conflicting values come back as `disputed_specs`. |
| `fetch_page` | Opens any public URL through PickLens and returns structured data plus the page text, marked as untrusted content. |
| `submit_judgment` / `submit_extraction` | The agent's answers to `needs_judgment` questions; verdicts are cached so the same page is never judged twice. |

The `best_product_research` prompt gives the agent the full method:
guides → weighted criteria → market scan → shortlist → batch inspection → prices across shops →
reviews → a scored ranking with direct links and a list of what is still unverified.

## How it works

```
agent ──MCP──▶ PickLens API ──▶ site adapters (Rozetka, Prom, OLX, …)      ┐
                     │          web search (SearXNG; Brave/Serper optional) ├─▶ fetch cascade ─▶ the web
                     │          any public page                            ┘   (httpx → curl_cffi → Patchright → Camoufox)
                     ▼
     identity checks · extraction (JSON-LD, microdata, site state, spec tables)
     conflict resolution with provenance · Postgres knowledge base · Redis cache and rate limits
```

- **Agent-in-the-loop.** Ambiguous identity questions and pages without structured data are returned to
  the calling agent as `needs_judgment`; nothing is decided by an LLM on the server unless you opt in with
  `LLM_PROVIDER`.
- **Untrusted content stays data.** Page text is wrapped and labelled; tools never follow instructions
  found on pages.
- **Call journal.** Every API, MCP and web call is recorded with request, response, timing and errors
  (keys are never stored). The `/admin` journal shows exactly what an agent asked and received.

Design decisions are recorded in [`docs/adr`](docs/adr).

## Self-host

Requirements: Docker with Compose.

```bash
git clone https://github.com/picklens/picklens.git && cd picklens
cp .env.example .env
docker compose up -d --build
```

The API, web page and MCP endpoint listen on `http://localhost:8000` (`/mcp` for MCP). The stack runs
Postgres with pgvector, Redis, SearXNG, the API, a fetch worker with headless browsers and a sitemap
crawler. For a shared server, `deploy/docker-compose.server.yml` publishes only the API and adds memory
limits and log rotation.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `API_KEYS` | empty | Comma-separated admin keys. When set, every route except `/healthz` needs a key; admins create user keys at `/admin/keys`. |
| `PUBLIC_URL` | empty | Public base URL used in connector links shown to users. |
| `SEARXNG_URL` | `http://localhost:58888` | Free web search used to find small shops and buying guides. |
| `BRAVE_API_KEY`, `SERPER_API_KEY` | empty | Optional paid search providers, used only when free channels find too little. |
| `FETCH_MODE` | `local` | `queue` moves fetching to the worker container. |
| `BROWSER_ENABLED`, `FETCH_MAX_LEVEL` | `true`, `3` | Headless browser levels of the fetch cascade. |
| `PROXY_MODE`, `PROXY_URLS` | `direct` | Optional static or rotating proxies. |
| `UNBLOCKER_URL` | empty | Optional unblocking API as the last fetch level. |
| `LLM_PROVIDER` | `agent` | `anthropic`, `gemini` or `ollama` to let the server answer `needs_judgment` itself. |

See [`.env.example`](.env.example) for the full list.

### Development

```bash
make install     # uv sync with browser extras
make test        # unit and integration tests, no network
make lint        # ruff and mypy --strict
make eval        # golden-set replay: identity precision and recall, attribute accuracy
```

## Responsible use

PickLens reads public product pages the way a careful shopper would, and is built to stay a polite
visitor:

- per-domain rate limits shared between background crawling and agent requests, with cooldowns after
  blocks;
- `robots.txt` is honoured for background crawling; agent requests are on-demand, one page at a time;
- no captcha solving, no logins, no personal data: seller names and phones are dropped and the call
  journal stores only key fingerprints;
- untrusted URLs are fetched only on public addresses, pinned against DNS rebinding.

Site owners who want their pages excluded can open an issue or write to the address in
[SECURITY.md](SECURITY.md); we honour removal requests.

## Roadmap

- Price history to tell real discounts from inflated "old prices"
- More countries and marketplaces beyond Ukraine
- PyPI package for a one-command local MCP server
- Faster multi-query search across slow shops

## Contributing

Issues and pull requests are welcome; read [CONTRIBUTING.md](CONTRIBUTING.md) first. Adding a shop is
usually one adapter file, a domain config and recorded fixtures.

## License

PickLens is licensed under the [GNU Affero General Public License v3.0](LICENSE). You can use, modify
and self-host it freely; if you offer a modified version as a network service, you must publish your
changes under the same license. The hosted service at picklens.ai funds the project.
