# Product Data Search

Сервіс знаходить характеристики, ціни, наявність і відгуки на побутову техніку в українському
інтернеті й віддає їх AI-агентам через MCP і HTTP API. Кожне значення має `confidence` і
`sources` (url, домен, час отримання, екстрактор, сирий фрагмент). Дані сусідньої моделі не
змішуються з запитаною: `RB38T600FSA` і `RB38T603FSA` — різні товари.

За замовчуванням сервіс не викликає LLM: неоднозначні кроки повертаються агенту в полі
`needs_judgment`, а його вердикти кешуються (ADR 0001, ADR 0005).

## Запуск за 5 хвилин

Потрібні Docker (з Compose) і [uv](https://docs.astral.sh/uv/).

```bash
git clone <repo> SEARCH && cd SEARCH
```

```bash
cp .env.example .env
```

```bash
make up
```

`make up` збирає образ (Python 3.12, Chromium для Patchright, Camoufox), піднімає Postgres 16
з pgvector і pg_trgm, Redis, SearXNG, застосовує міграції й запускає `api` (порт 8000),
`worker` (каскад фетчерів через Redis-чергу) і `sitemaps` (щотижневий обхід sitemap/фідів).
Хост-порти: Postgres 55432, Redis 56379, SearXNG 58888 (змінюються через `PDS_*_PORT`).

Перевірка:

```bash
curl -s localhost:8000/healthz
```

```bash
curl -s -X POST localhost:8000/v1/get_specs -H 'content-type: application/json' -d '{"brand": "Samsung", "model": "RB38T600FSA/UA"}'
```

Перший запит по новій моделі йде в мережу (5–60 с), повторний — із БЗ за мілісекунди.

Вебсторінка для ручної перевірки: <http://localhost:8000/> — пошук за брендом і моделлю або вільним
текстом, характеристики з джерелами й впевненістю, пропозиції, відгуки, кнопки рішення для неоднозначних
сторінок. Черга перевірки для людини: <http://localhost:8000/review>.

Окремий режим «будь-який товар за словами» (перемикач на сторінці, `GET /v1/search_listings?q=`, MCP-інструмент
`search_listings`) шукає товари без коду моделі (меблі, посуд, б/у) на OLX, Rozetka й Allo. Результат — список
оголошень з ціною, станом, містом і посиланням, позначений «без перевірки моделі»: він не проходить перевірку
ідентичності й не зберігається в БЗ як факти.

### Розробка без Docker для коду

```bash
make install
```

```bash
docker compose up -d postgres redis searxng && make migrate
```

```bash
uv run pds-api
```

## Сервер

`deploy/docker-compose.server.yml` доповнює основний compose для спільного сервера: Postgres, Redis і SearXNG
не публікують портів назовні, кожен контейнер має ліміт пам'яті й ротацію логів, API слухає лише
`127.0.0.1:8793` (змінюється через `PDS_API_BIND` і `PDS_API_PORT`).

```bash
git archive --format=tar.gz -o /tmp/pds.tgz HEAD
docker compose -f docker-compose.yml -f deploy/docker-compose.server.yml up -d --build
```

Диск на сервері спільний для всіх проєктів, тому:

- Перед збіркою запустіть `~/server-care/disk.sh` і перевірте `df -h /`: має бути щонайменше 15 ГБ вільних.
- Тримайте один запасний образ, з тегом `before-РРРРММДД-ГГХХ`. Старіші видаляйте лише зі згоди власника.
- Не збирайте новий образ із `FROM pds-app:latest`: старі шари лишаються, і образ лише росте.

## Команди

| Команда | Що робить |
|---|---|
| `make up` / `make down` | підняти / зупинити весь стек |
| `make test` | юніт і інтеграційні тести без мережі (Postgres/Redis з compose) |
| `make lint` | ruff + mypy --strict |
| `make live` | smoke-тести з реальною мережею (`@pytest.mark.live`) |
| `make golden` | зібрати чернетки еталону `data/golden/*.yaml` з мережі (`needs_review: true`) |
| `make eval` | прогін golden set на записаній касеті без мережі → `reports/eval-<дата>-replay.md` |
| `make eval-live BUDGET_USD=2` | прогін з мережею з лімітом витрат, запис нової касети → `reports/eval-<дата>.md` |
| `make sitemaps` | разовий обхід sitemap/фідів у URL-індекс |
| `make mcp` | запустити MCP-сервер у stdio |

## HTTP API

| Метод | Шлях | Тіло / параметри |
|---|---|---|
| POST | `/v1/search_product` | `ProductQuery`: `brand`, `model` або `query`, `intent` (all/specs/offers/reviews/used), `city`, `in_stock`, `refresh` |
| POST | `/v1/get_specs`, `/v1/find_offers`, `/v1/get_reviews` | те саме |
| GET | `/v1/search?q=…` | вільний рядок, детермінований парсер бренду й моделі |
| POST | `/v1/submit_judgment` | `judgment_id`, `verdict` (same/different/unsure), `evidence` |
| POST | `/v1/submit_extraction` | `extraction_id`, `data` за `json_schema` запиту |
| POST | `/v1/price_watches` | `items` (`brand` + `model` або `url`, до 1000), `every_hours` (6–168, типово 24) |
| GET | `/v1/price_watches`, `/v1/price_watches/{id}` | список спостережень; історія цін одного |
| DELETE | `/v1/price_watches/{id}` | зупинити спостереження |
| GET | `/v1/price_changes?days=7` | що змінилося: стара й нова ціна, наявність |
| POST | `/v1/places` | заклади й послуги: `query`, `city` або `lat`+`lng`, `country`, `language`, `radius_km`, `limit` |
| POST | `/v1/web_search` | звичайний пошук слово в слово: `query`, `country`, `language`, `max_results` |
| POST | `/v1/fetch_page` | сторінка за `url`; з `prices: true` ще й меню чи прайс рядками `prices` |
| GET | `/v1/metrics/fetch` | успіхи/блокування по доменах і рівнях фетчера |
| GET | `/review` | HTMX-інтерфейс черги disputed/unsure |

Відповідь (`ProductAnswer`): `product`, `confidence`, `specs` (перевірені), `disputed_specs`,
`offers`, `reviews`, `needs_judgment`, `sources`, `fetched_at`, `freshness`, `total_cost_usd`,
`cost_breakdown`, `trace_id`, `warnings`.

Відповіді `/v1/places` і `/v1/web_search` мають `partial` і `errors`: частина джерел не встигла або відмовила. Для місць
потрібна копія карти: `uv run pds-places-map` (кілька хвилин, далі оновлює контейнер `places-map`); показуйте `attribution`.
Для меню-картинок локально потрібен `tesseract` з мовами `ukr`, `pol`, `rus`; у Docker-образі він уже є.

## Налаштування (.env)

| Змінна | За замовчуванням | Призначення |
|---|---|---|
| `LLM_PROVIDER` | `agent` | `anthropic` / `gemini` / `ollama` для автономних батчів |
| `BRIGHTDATA_API_KEY`, `BRIGHTDATA_ZONE` | —, `serp_api1` | видача Google для `/v1/web_search` і `/v1/places`, коли безкоштовні двигуни відмовили; не більше 4500 запитів на місяць (`config/providers.yaml`) |
| `SERPER_API_KEY`, `BRAVE_API_KEY` | — | платні/лімітовані рівні пошуку; без ключів пропускаються |
| `SEARXNG_URL` | `http://localhost:58888` | self-hosted SearXNG |
| `MAP_DOWNLOADS` | Україна й Польща | JSON «країна: адреса файлу Geofabrik» для власної копії карти; для цих же країн береться база Overture Maps |
| `FETCH_MODE` | `local` | `queue` — фетч через `pds-worker` (на домашньому ПК) |
| `PROXY_MODE` | `direct` | `static` (`PROXY_URLS`) або `rotating` (`PROXY_ROTATING_TEMPLATE` з `{session}`) |
| `UNBLOCKER_URL` | — | L4, шаблон з `{url}` і `{api_key}`; вимкнено без значення |
| `BROWSER_ENABLED` | `true` | L2/L3 браузерні рівні |

Бюджети провайдерів — `config/providers.yaml`; домени, стартові рівні, rate limit і sitemap —
`config/domains/<domain>.yaml`; довіра джерел — `data/source_trust.yaml`; правила суфіксів —
`data/brand_rules/<brand>.yaml`; атрибути й одиниці — `data/attributes.yaml`.

Архітектура: [docs/architecture.md](docs/architecture.md). Дослідження сайтів: `docs/sites/`.
Стан робіт: [PROGRESS.md](PROGRESS.md), блокери: [BLOCKERS.md](BLOCKERS.md).

## Підключення MCP

MCP-сервер `pds-mcp` — тонкий клієнт до HTTP API (за замовчуванням `http://localhost:8000`),
тому спершу має працювати API (`make up`). Для MCP-сервера на хості потрібен лише `uv sync`.

### Сервер з ключем доступу

Якщо в `.env` API задано `API_KEYS` (один або кілька ключів через кому), кожен запит, крім `/healthz`,
потребує ключ: `Authorization: Bearer <ключ>` або `X-API-Key`; браузер покаже вікно входу, де пароль — ключ
(ім'я будь-яке). MCP-сервер бере адресу й ключ із `PDS_API_URL` і `PDS_API_KEY` (або `--api-url`/`--api-key`):

```bash
export PDS_API_URL=https://<публічна адреса>
export PDS_API_KEY=<ключ>
```

### Claude Code

У репозиторії вже є `.mcp.json` (область `project`). Відкрийте `claude` у корені репозиторію й
підтвердьте сервер `product-data-search`. Або додайте вручну з будь-якого каталогу:

```bash
claude mcp add product-data-search -- uv run --directory /шлях/до/SEARCH pds-mcp --api-url http://localhost:8000
```

### Claude Desktop

`~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) або
`%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "product-data-search": {
      "command": "uv",
      "args": ["run", "--directory", "/шлях/до/SEARCH", "pds-mcp", "--api-url", "http://localhost:8000"]
    }
  }
}
```

### Інструменти

| Інструмент | Що робить |
|---|---|
| `search_product` | усе про модель: характеристики, офери, відгуки |
| `get_specs` | характеристики з розв'язаними конфліктами (`specs`) і неперевірені (`disputed_specs`) |
| `find_offers` | магазин, ціна, наявність, url, `checked_at`; `used=true` — б/у (OLX) |
| `get_reviews` | текст, оцінка, дата, джерело (без імен авторів) |
| `submit_judgment` | вердикт агента same / different / unsure для `needs_judgment` типу identity |
| `submit_extraction` | поля, витягнуті агентом зі сторінки для `needs_judgment` типу extraction |
| `find_places` | заклади й послуги міста: назва, адреса, телефон, соцмережі, карта |
| `web_search` | звичайний пошук в інтернеті слово в слово |
| `fetch_page` | будь-яка сторінка; `prices=true` додає меню чи прайс |
| `search_listings` | пошук будь-якого товару за словами (OLX, Rozetka, Allo), без перевірки моделі |

Перевірка без Claude: `uv run python scripts/mcp_smoke.py Samsung RB38T600FSA/UA` запускає
`pds-mcp` через stdio так само, як це робить Claude Code, і викликає `search_product`.
