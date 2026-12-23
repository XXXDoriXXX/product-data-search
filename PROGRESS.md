# PROGRESS

Стан робіт за етапами. Кожен етап закривається зеленими `make test` і `make lint` та комітом.

## Етап 1 — Каркас
- [x] pyproject (uv, Python 3.12), структура `src/pds`, `tests/`
- [x] docker-compose: Postgres 16 + pgvector + pg_trgm, Redis, SearXNG, api, worker, migrate
- [x] Налаштування (`pds.config`), JSON-логи з trace_id і обліком вартості (`pds.observability`)
- [x] Моделі БД і початкова міграція Alembic (розширення, GIN/trgm, HNSW)
- [x] Protocol-інтерфейси: FetchClient/LevelFetcher/ProxyProvider, SearchProvider, LLMProvider; mock-реалізації в `pds.mocks`
- [x] Конфіги: `config/domains.yaml`, `config/providers.yaml`, `data/source_trust.yaml`
- [x] Makefile, GitHub Actions CI

## Етап 2 — Ідентичність моделі
- [x] Нормалізатор (регістр, пробіли/дефіси/крапки, кирилиця→латиниця, ядро/суфікс, дужки, склеєні хвости)
- [x] brand_rules: samsung, lg, bosch, siemens, electrolux, whirlpool, indesit, hotpoint, gorenje, beko, default
- [x] GTIN/EAN з контрольною цифрою (8/12/13/14)
- [x] Ієрархія доказів 1–5, тести з hard negatives (сусідні цифри, кольори, кирилиця, ринкові хвости)
- [x] Детермінований парсер рядка запиту (словник брендів + регулярка моделі, intent, місто, in_stock)

## Етап 3 — Fetcher cascade
- [x] L0 httpx, L1 curl_cffi, L2 Patchright, L3 Camoufox, L4 unblocker (вимкнений без UNBLOCKER_URL)
- [x] Детектор блокувань, автопідйом рівня, пам'ять рівня по домену (ADR 0004)
- [x] Cookie-harvesting у Redis (cookies + UA + сесія проксі), повторне використання на L1
- [x] Rate limiter (token bucket, Lua у Redis), проксі-інтерфейс (direct/static/rotating)
- [x] fetch-worker через Redis-чергу з heartbeat, метрики по доменах і рівнях
- [x] Тести: каскад на скриптованих рівнях; httpx/curl_cffi/Patchright проти локального HTTP-сервера

## Етап 4 — Search layer
- [x] Канонікалізація і дедуплікація URL (трекінг-параметри, m./www., слеші)
- [x] Генерація multi-query (точний токен моделі + intent-слова)
- [x] Провайдери: URL-індекс (sitemap + YML-фіди, щотижневий `pds-sitemaps`), SearXNG (через FetchClient, вимкнення двигунів із CAPTCHA на годину), Brave (без кешу), Serper (gl=ua, hl=uk)
- [x] Місячні бюджети провайдерів у `provider_usage`, SERP-кеш 7 днів (крім Brave), каскад discovery зі зупинкою на «≥3 валідних і є виробник/топ-ритейлер»
- [x] Site-search адаптери підключено (етап 6), з урахуванням robots.txt

## Етап 5 — Extraction
- [x] JSON-LD і microdata (Product, Offer, AggregateOffer, AggregateRating, Review, BreadcrumbList), перевірено на реальних сторінках hotline і brain
- [x] Таблиці/dl характеристик лише всередині блоків із «spec/характ/param» або після заголовка «Характеристики»
- [x] HTML → Markdown з обрізанням до релевантних блоків (≤12k символів)
- [x] Схема `ExtractionPayload` для агента/LLM, `record_from_payload`; LLM-провайдери anthropic/gemini/ollama за інтерфейсом, `agent` за замовчуванням; вміст сторінки в `<page_content>`
- [x] Словник атрибутів `data/attributes.yaml`: синоніми uk/ru/en, одиниці й конвертації (мм→см, кВт→Вт…), допуски, розбір габаритів ШхВхГ

## Етап 6 — Адаптери сайтів
- [x] Скрипт дослідження мережевих ендпоінтів (`scripts/research_site.py`, Patchright) і фікстури
- [x] Контракт адаптера з автодискавері, generic-адаптер (JSON-LD → таблиці → агент/LLM)
- [x] rozetka.com.ua (JSON API), comfy.ua (SSR state), foxtrot.com.ua (HTML + JSON-LD), eldorado.ua (Redux state + comments API)
- [x] hotline.ua (Nuxt state, офери всіх магазинів), allo.ua (Nuxt state), moyo.ua (HTML + microdata)
- [x] epicentrk.ua (Nuxt state), prom.ua (Apollo cache, ескалація на браузер при SSR-заглушці), olx.ua (публічний JSON API, б/у офери з містом, без персональних даних)
- [x] samsung.com/ua (HTML + JSON-LD, card API), lg.com/ua (HTML + reviews API), bosch-home.ua (Next.js JSON, EAN; bosch-home.com.ua — аліас)
- [x] electrolux.ua (HTML + store API), whirlpool.com.ua (аліас whirlpool.ua), indesit.ua (платформа Whirlpool), ua.gorenje.com (аліас gorenje.ua; EAN, відгуки), beko.com/ua-uk (аліас beko.ua)
- [x] Політика robots.txt (ADR 0006): правила `User-agent: *`; site-search comfy, hotline, moyo, epicentrk, prom вимкнено прапорцем `site_search`

## Етап 7 — Conflict resolution і review
- [x] TruthFinder: підтримка 1 − Π(1 − довіра), штраф за конкурентне значення, довіра джерела = згладжене середнє впевненості його фактів
- [x] Групи копій за хешем опису (спільний фід рахується один раз), числові допуски з `data/attributes.yaml`
- [x] disputed (впевненість < 0.8 або конфлікт джерел з довірою ≥ 0.85) → `review_items`; UI `/review` на FastAPI + HTMX
- [x] Рішення людини → `ground_truth` (впевненість 1.0) і лічильники `source_trust` (confirmed/refuted), які зсувають апріорну довіру домену
- [x] Ціни/наявність: для кожного URL перемагає найсвіжіше значення (`checked_at`), без голосування

## Етап 8 — Оркестратор і HTTP API
- [x] БЗ спочатку: точний `canonical_id`, далі tsvector/pg_trgm + pgvector (HashingEmbedder), RRF; фільтр за ядром моделі всередині обох пошуків
- [x] TTL: характеристики 30 днів, ціни 6 год (1 год для in_stock), відгуки 7 днів
- [x] Конвеєр: discovery → адаптер → екстракція → ідентичність → збереження з provenance → TruthFinder; фіди без фетчу
- [x] needs_judgment / submit_judgment / submit_extraction (ADR 0005), серверний LLM як опція
- [x] Облік вартості в кожній відповіді (`total_cost_usd`, `cost_breakdown`), `request_log`, trace_id
- [x] HTTP API: /v1/search_product, /v1/get_specs, /v1/find_offers, /v1/get_reviews, /v1/search?q=, /v1/submit_judgment, /v1/submit_extraction, /v1/metrics/fetch, /review

## Етап 9 — MCP-сервер
- [x] search_product, get_specs, find_offers, get_reviews, submit_judgment, submit_extraction (MCP SDK 2.x `MCPServer`, stdio і streamable-http)
- [x] Відповідь кожного інструмента: confidence, sources, fetched_at, needs_judgment; інструкції сервера й описи пояснюють агенту, коли й як виносити вердикт
- [x] `.mcp.json` для Claude Code, фрагменти для Claude Code і Claude Desktop у README; `scripts/mcp_smoke.py` (реальний stdio-запуск)
- [x] Тести: MCP-клієнт in-process → MCP-сервер → HTTP API → оркестратор на фікстурах

## Етап 10 — Eval
- [x] `data/seed_models.txt`: 11 моделей із прикладів + 4 живі моделі з сайтів виробників
- [x] `make golden`: еталон з офіційного сайту (характеристики, EAN), 1–3 hard negatives із пошуку, URL-індексу й slug-ів, мітки сторінок; усі файли `needs_review: true`
- [x] `make eval-live --budget-usd`: прогін із записом касети фетчів і знімком URL-індексу; `make eval`: відтворення без мережі
- [x] Звіт `reports/eval-<дата>.md`: precision/recall, частка кроку 5, чужі дані, точність атрибутів, покриття, фетч по доменах, latency p50/p95, вартість; конфлікти міток — окремо

## Етап 11 — Фіналізація
- [x] README (запуск за 5 хвилин, API, налаштування, MCP для Claude Code і Claude Desktop)
- [x] docs/architecture.md з діаграмами Mermaid, ADR 0001–0006
- [x] reports/final.md

## Журнал рішень
- Якщо джерело з довірою ≥ 0.85 (виробник) програє більшості слабших джерел, значення позначається disputed (консервативніше за мінімальне правило специфікації).
- Модель, знайдена лише в тілі сторінки (не в title/breadcrumbs/полях моделі), іде на судження: Allo перенаправляє знятий товар на категорію, де модель трапляється в блоці «ТОП-5».
- Eval перевіряє мітки еталону (з URL-slug) за заголовком сторінки; розбіжності виносяться в окремий розділ звіту й не рахуються в метриках.
- Частина моделей-прикладів знята з сайтів виробників (RB38T600FSA, F2J3WS2W, GA-B509SQKL, SMS4HVI33E, WW80T4020EE); у seed-список додано живі моделі (RB38C676ES9/UA, GA-B509SQKM, F2J3WN0W, SMS4IKC62T), щоб точність атрибутів проти виробника була вимірною.
- Домени з редиректом описуються `aliases` у конфігурації (bosch-home.com.ua → bosch-home.ua).
- robots.txt перевіряється у фетчері для кожного URL (ADR 0006); значення «●» у характеристиках → yes; «без упаковки» не відкидається фільтром пакування.
- Усі app-сервіси compose використовують один образ `pds-app` (інакше compose збирав його чотири рази).
- Габарити/вага «в упаковці» не мапляться на габарити товару (`excluded_label_patterns`), HTML у значеннях очищається.
- Одноджерельні характеристики топ-ритейлера мають впевненість ~0.72 < 0.8 і за правилами йдуть у `disputed_specs` та чергу review.
- Допуск для літрів — лише абсолютний 1 л: 385 і 390 л — це різні характеристики (брутто/нетто), а не шум.
- Довіра джерела в TruthFinder згладжується апріорною (вага 5), бо на одній моделі фактів мало і чисте середнє нестабільне.
- Реальні сторінки rozetka, comfy, hotline, brain, samsung.com/ua віддаються через L1 curl_cffi з домашнього IP; JSON-LD дає ціну/відгуки/хлібні крихти, але не характеристики — їх беруть адаптери (етап 6).
- Сторінки-порівняння (дві моделі в title) ідуть на судження (`multiple_models_in_title`).
- Фікстури Serper/Brave побудовані за документованою схемою відповіді (ключів немає); відповідь SearXNG записана з реального запиту.
- ADR 0003: same_variant з ринковим/порожнім суфіксом дає ціни лише для UA-ринку.
- До кириличних двійників додано `І`→`I` (українська розкладка), `Р` лишається двійником `P`.
- Хост-порти docker-compose винесено з типових (55432, 56379, 58888), бо 5432/6379 на машині розробки зайняті іншими стеками.

## Стан на паузі (2026-09-28)
Робота зупинена на прохання користувача. `main` — зелений (399 тестів, lint чистий), усе закомічено.

Зроблено після фінального звіту:
- Вебсторінка `/` для ручної перевірки; режим «будь-який товар за словами» (`/v1/search_listings`, MCP `search_listings`):
  OLX (до 100 оголошень), Rozetka (з переходом у категорію), Allo, магазини з вебпошуку (SearXNG + JSON-LD).
- `fetch_page` (API `/v1/fetch_page`, MCP, сторінка `/ui/page`): відкрити будь-який публічний URL через сервіс.
- robots.txt — лише для фонового обходу (ADR 0006, редакція 2); захист від SSRF для недовірених URL:
  прив'язка до перевірених IP, перевірка кожного редиректу (ADR 0007).

Не злито в `main` (готові гілки від субагентів, тести в них зелені):
- [x] `worktree-agent-ab719d440741e44d9` — пошук за словами для prom.ua, epicentrk.ua, hotline.ua, moyo.ua — злито.
- [x] `keyword-search-comfy-foxtrot-eldorado` — пошук за словами для comfy.ua, foxtrot.com.ua, eldorado.ua — злито.
  Обидві гілки відгалужені від `405ab7e` і міняють один рядок у `tests/sites/test_keyword_search.py` так само, як `main`
  (перевірка сайтів через `<=`), тож конфлікт, якщо буде, тривіальний.

Відкриті пункти:
- [x] Гілки злито, `make test`/`make lint` зелені, образ перезібрано, стек працює.
- [x] Eldorado: ціна тепер з `price` (поточна), `price_discount` (стара) як ціна не використовується; тест на товар зі знижкою.
- [x] Живий прогін «крісло офісне» через Docker-стек: 200 товарів з 11 джерел (Hotline 40, OLX 37, Comfy 36, Prom 29,
      Rozetka 23, веб 17, Epicentr 15, Allo 14), 28 вживаних, 4.7 s, $0, без помилок.
- [x] Знайдено й виправлено: redis-py 8 має тайм-аут сокета 5 s за замовчуванням, тож очікування відповіді fetch-worker
      (`BLPOP`) у режимі черги обривалося для будь-якого завантаження довше 5 s. Усі клієнти тепер через `pds.redis_client.connect`.
- [x] Ліміт частоти домену розділено: 30% — фоновий краулер, 70% — запити агентів; сума не перевищує `rps` з конфігурації,
      і запити агентів не чекають за краулером.
- [ ] Спільний парсер Nuxt-стану (`sites/js_state.py`) і окремий у `epicentrk.py` — об'єднати.

## Етап 12 — пропозиції, картки товарів, малі магазини (2026-10-02)
- [x] Camoufox не запускався в контейнері (немає libgtk-3) — додано системні залежності Firefox.
- [x] Comfy: Cloudflare challenge трапляється час від часу на L1; браузери (Patchright, Camoufox, навіть з
      віртуальним дисплеєм) лишаються на сторінці перевірки. Розв'язувати капчу сервіс не буде; замість цього
      `block_retries` у конфігурації домену — Comfy повторює L1 двічі з паузою.
- [x] Пропозиції: discovery завжди питає безкоштовний вебпошук (малі магазини), до 30 сторінок.
- [x] Точність: бренди поза каталогом порівнюються за назвою; сторінка іншого бренду з тим самим кодом —
      інший товар (знайдено на GT Racer B-710: навушники Defender B710, тонер OKI B710).
- [x] `Listing`: окремі поля ціни (`old_price`, `price_kind`, `negotiable`, `offers_count`) і рейтингів
      (товару окремо від продавця) для Prom, OLX, Comfy, Epicentr, Hotline, Eldorado, Foxtrot, Rozetka і JSON-LD.
- [x] `search_listings`: фільтр `min_price`/`max_price`, картки товарів `products` (ADR 0008), вебсторінка
      показує картки й поля ціни.
- Golden set у replay: precision 100%, recall 98% — без змін; p50 latency у replay 0.7 → 3.1 s, бо записаних
  відповідей SearXNG у касетах немає і нові запити до нього в replay падають.
- [x] Postgres і Redis не мали `restart: unless-stopped` — після перезапуску Docker пошук лежав; виправлено.
- [x] Деплой на сервер (2026-10-02): `~/pds`, compose-проєкт `pds`, `deploy/docker-compose.server.yml` —
      без зовнішніх портів БД/Redis/SearXNG, ліміти пам'яті, ротація логів, API на `127.0.0.1:8793`.
      Перевірено там: GT Racer B-30 — 21 пропозиція з 19 магазинів, $0. Інші сервіси сервера не зачеплено.
- [x] Ключ доступу: `API_KEYS` у `.env` — без ключа все, крім `/healthz`, відповідає 401; MCP читає
      `PDS_API_URL`/`PDS_API_KEY`. На сервері ключ у `~/pds/.env` (600), API слухає `0.0.0.0:8793` для тунелю.
- [x] Пошук за словами: релевантність замість відсіву (ADR 0008, доповнення) — «крісло офісне сітка підголовник»
      14 → 200 оголошень з 9 сайтів; «без X» знижує оцінку; однакові оцінки чергуються між магазинами;
      аксесуари й непрацююче — внизу.
- [x] Глибокий підбір товару: `research_guides` (гайди «як вибрати»), `inspect_products` (до 20 сторінок за
      виклик, фокус на критеріях), `search_listings.alternatives` (кілька формулювань/брендів), промпт
      `best_product_research` з методикою: гайди → критерії → ринок → шортлист → перевірка → ціни → відгуки → рейтинг.
- [x] На сервері контейнери без IPv6: прив'язка недовірених запитів до IPv4 (гайди й малі магазини не відкривались).
- [x] Журнал викликів `/admin` (+ JSON `/admin/api/calls`): кожен виклик API/MCP/вебсторінки з тілами запиту й
      відповіді, помилками, тривалістю, відбитком ключа; вкладені виклики пов'язані з батьківським; 30 днів.
- [x] Rozetka в пошуку за словами давала лише 6–11 товарів — тепер до 40 (груповий API, 2026-12-24).
- [ ] Малі магазини в пошуку за словами (вебпошук по загальному запиту дає мало сторінок зі списками товарів).
- [x] Віддалений MCP `https://search.dehimik.org/mcp` (streamable HTTP, той самий ключ); для конекторів Claude без заголовків — секретна адреса `/mcp/<ключ>`, логи доступу вимкнено.
- [x] Публічна адреса `https://search.dehimik.org` (Cloudflare Tunnel → `192.168.1.70:8793`): без ключа 401, з ключем MCP працює (GT Racer B-30 — 22 пропозиції).

## Етап 13 — надійність пошуку (2026-12-24, гілка `fix/search-reliability`, на сервер не викладено)
- [x] Hotline: сторінка перевірки проти ботів зі статусом 200 вважалась порожнім пошуком. Тепер це помилка `blocked`
      і пауза 10 хвилин. Саму перевірку сервіс не обходить.
- [x] Нуль результатів через блокування, ліміт або нечитану сторінку видно в `errors` (`search_listings`) і `warnings`
      (товарні відповіді); така відповідь кешується на 2 хвилини.
- [x] Rozetka: груповий API замість поштучного, «iPhone 16» (перехід у категорію) більше не дає 0.
- [x] OLX: оголошення читаються з публічної сторінки, бо поштучний API відповідає 403.
- [x] Черга: очікування ліміту одного сайту не займає слоти інших; ліміт видає місця по порядку.
- [x] Сторінки з формою, захищеною reCAPTCHA, більше не вважаються заблокованими; адреси виду `m.ua` не псуються.
- [ ] `fetch_page` читає сторінки, які малює JavaScript (ADR 0007, доповнення): код готовий, але в Docker потрібен
      worker не від root і seccomp-профіль для пісочниці Chromium.
- [x] Пакети: завершені й старші за 7 днів видаляються; `finished_at` ставиться завжди.
- [ ] Скасування пошуку, коли клієнт від'єднався; віддача результатів частинами; час кожного магазину в журналі;
      `image_url` у списках.
- [ ] Сайти з несправним TLS-сертифікатом (напр. liberty-electronics.com.ua) не читаються.
