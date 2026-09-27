# Архітектура

## Потік одного запиту

```mermaid
flowchart TD
    A[Агент: MCP-інструмент<br/>або HTTP API] --> B[pds-mcp → HTTP API]
    B --> C[ProductService.answer]
    C --> D{Нормалізатор моделі<br/>ModelId: бренд, ядро, суфікс}
    D --> E{БЗ: точний canonical_id,<br/>далі tsvector/trgm + pgvector, RRF,<br/>фільтр за ядром усередині пошуку}
    E -- свіжі дані за TTL --> Z[Відповідь з БЗ]
    E -- немає / застаріло --> F[Discovery: каскад від безкоштовного]
    F --> F1[URL-індекс<br/>sitemap + YML-фіди]
    F --> F2[Site-search адаптери]
    F --> F3[SearXNG]
    F --> F4[Brave API]
    F --> F5[Serper]
    F1 & F2 & F3 & F4 & F5 --> G[Кандидати: дедуплікація,<br/>пре-фільтр моделі в title/slug/snippet]
    G --> H[Fetcher cascade<br/>L0 httpx → L1 curl_cffi → L2 Patchright → L3 Camoufox → L4 unblocker]
    H --> I[Екстракція: JSON-API адаптера → JSON-LD/microdata →<br/>CSS адаптера → таблиці → агент/LLM за схемою]
    I --> J{Ідентичність: GTIN → повний MPN →<br/>ядро+відомий суфікс → різне ядро → судження}
    J -- same / same_variant --> K[Факти з provenance:<br/>source_url, fetched_at, extractor, raw_snippet]
    J -- неоднозначно --> L[pending_tasks → needs_judgment]
    J -- different --> M[Сторінку відкинуто]
    K --> N[TruthFinder: довіра джерел, групи копій,<br/>допуски одиниць; ціни — найсвіжіші]
    N -- confidence < 0.8 або конфлікт сильних джерел --> O[review_items → /review HTMX]
    N --> Z
    L --> Z
    O -- рішення людини --> P[ground_truth + source_trust]
    P --> N
```

## Розгортання

```mermaid
flowchart LR
    subgraph Сервер або ПК
        API[api: FastAPI + /review] --- PG[(Postgres 16<br/>pgvector, pg_trgm)]
        API --- R[(Redis<br/>черга, cookies, rate limit, метрики)]
        S[sitemaps: щотижневий обхід] --- PG
    end
    subgraph Домашній ПК з українським IP
        W[fetch-worker: каскад фетчерів<br/>Patchright, Camoufox] --- R
        X[SearXNG] --- W
    end
    MCP[pds-mcp у Claude Code / Desktop] -->|HTTP| API
```

`FETCH_MODE=queue`: API кладе задачі у Redis-список `fetch:jobs`, `pds-worker` виконує їх і
відповідає в `fetch:reply:<id>`. Worker може працювати на іншій машині — спільний лише Redis.

## Модулі

| Модуль | Відповідальність |
|---|---|
| `pds.identity` | нормалізатор, `brand_rules`, GTIN, ієрархія доказів ідентичності |
| `pds.query` | детермінований парсер запиту (бренд, модель, intent, місто, in_stock) |
| `pds.fetch` | рівні фетчерів, детектор блокувань, cookies, rate limiter, проксі, worker, метрики |
| `pds.search` | URL-індекс (sitemap/фіди), SearXNG, Brave, Serper, бюджети, SERP-кеш, discovery |
| `pds.sites` | контракт адаптера, автодискавері адаптерів, site-search |
| `pds.extract` | JSON-LD, microdata, таблиці, HTML→Markdown, схема для агента, нормалізація атрибутів |
| `pds.llm` | `agent` (за замовчуванням), anthropic, gemini, ollama |
| `pds.resolve` | TruthFinder, збереження розв'язаних значень, довіра джерел |
| `pds.review` | черга review та HTMX-інтерфейс |
| `pds.kb` | репозиторій БЗ, гібридний пошук, хешовані ембединги |
| `pds.service` | оркестратор, судження агента, схеми відповіді, збирання залежностей |
| `pds.api`, `pds.mcp_server` | HTTP API і MCP-сервер |
| `pds.eval` | golden set, запис/відтворення фетчів, звіт метрик |

## Рішення
- ADR 0001 — агент як LLM за замовчуванням.
- ADR 0002 — хешовані символьні n-грами як ембединги.
- ADR 0003 — ринковий суфікс і ціни для `same_variant`.
- ADR 0004 — окремий fetch-worker і перевикористання cookies браузера.
- ADR 0005 — потік суджень агента і «заземлення» витягнутих значень.
