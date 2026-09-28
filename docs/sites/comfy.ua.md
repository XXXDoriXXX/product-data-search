# comfy.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi.

## Що знайдено
- Headless Chromium (Patchright) отримує 403 зі сторінкою Cloudflare «Трохи зачекайте…» і на пошуку, і на картці.
  curl_cffi з імперсонацією Chrome отримує 200 і на HTML, і на JSON API пошуку.
- Картка товару — Vue SSR: увесь стан сторінки лежить у `<script>window.__INITIAL_STATE__={...}</script>`.
  `product.product` містить:
  - `name`, `model` (MPN виробника, напр. «RB38T600FSA/UA»), `brand.name`, `barcodes` (EAN), `sku` (внутрішній
    код Comfy — у `model_strings` не йде);
  - `breadcrumbs[].label`;
  - `attributeGroups[].attributes[]` — `label` / `value` з одиницями («385 л», «A+»); група — `attributeGroups[].label`;
  - `buybox.state` / `buybox.offer.availability` (`available`, `notify`) і `buybox.offer.price`
    (`price` — стара ціна, `specialPrice` — поточна), `buybox.offer.merchantPublicId` (`comfy` для 1P);
  - `rating`, `reviewsSummary.ratingReviewQty`, `topReviews`.
  Окремо `reviews.reviews` — перші 5 відгуків (`detail`, `advantages`, `disadvantages`, `productRating` у
  відсотках 0–100, `createdAt`). Імена (`nickname`) не беремо. `merchant.currentMerchant.name` — назва продавця.
- JSON-LD `Product` теж є (ціна, `OutOfStock`/`InStock`, `aggregateRating`, відгуки з іменами авторів), але
  без характеристик — використовується лише як запасний шлях через generic-екстрактор.
- Пошук: у бандлі `app.*.js` клас searcher викликає
  `https://comfy.ua/api/searcher/v2/autosuggest?q=<запит>&limit=10&storeId=5&cityId=506&types=product,tap,category`
  (`storeId`/`cityId` — значення за замовчуванням з `__INITIAL_STATE__.base`, Київ). Відповідь: `products[]` з
  `name`, `urlPath`, `buybox`. Працює через curl_cffi без cookies.
- `robots.txt` забороняє `/api/` і `*/search*` для всіх агентів (Crawl-delay 2 для bingbot). Пошук через
  autosuggest — один запит на модель з лімітом 0.5 rps; якщо це неприйнятно, адаптер можна лишити без `search`,
  і тоді Comfy знаходиться лише через URL-індекс/SearXNG.
- Sitemap: `https://comfy.ua/media/im/sitemap/sitemap.xml` — індекс з 12 файлів `sitemap-N.xml` по 50 000 URL,
  розбитих не за категоріями, а за алфавітом слагів. URL товару — плоский `/ua/<слаг>.html`, слаг — транслітерація
  російської назви (`holodil-nik-…`, `stiral-naja-mashina-…`, `posudomoechnaja-mashina-…`).

## Адаптер
- `product_request` лишає HTML-картку (L1), `extract` розбирає `__INITIAL_STATE__`. Екстрактор: `adapter:comfy:json`.
  Якщо стану немає (зміна верстки, сторінка блокування) — `super().extract` (JSON-LD/microdata).
- Характеристики: усі атрибути, крім посилань (значення, що починаються з `http`, напр. «Посилання на сайт виробника»).
- Пропозиція: ціна `specialPrice` (або `price`), `available` → in_stock, `notify` → out_of_stock,
  `preorder` → preorder, решта — через `availability_from`. Назви з префіксом «Уцінка» чи «Мікропошкодження» —
  `condition = used`.
- Відгуки: `reviews.reviews` + `topReviews` без дублів за `reviewId`, без відповідей (`parentId`);
  оцінка = `productRating / 20`.
- Пошук: autosuggest → лишаються товари, у назві яких є модель (сусідні моделі на кшталт F2J3WS8W відкидаються,
  уцінені копії тієї ж моделі лишаються).
- Пошук за словами (`keyword_search`): HTML-сторінка `https://comfy.ua/ua/search/?q=<запит>` (L1, ~2 МБ) — у
  `__INITIAL_STATE__` до 50 товарів у `catalogsearch.list.items` (або `categoryProducts.list.items`, якщо запит
  редіректить у категорію) з `topAttributes` і `reviews.rating/count`; якщо стану немає — autosuggest (до 10 товарів).
- `is_product_url`: шлях `/(ua/)?<слаг>.html`, де в слагу є цифра (відсікає інформаційні сторінки).

## Фетчер
- Стартовий рівень: L1 (curl_cffi). L0 httpx отримує 403 «Just a moment...», браузерні рівні — 403 від
  Cloudflare, тому `max_level: 1`.
- Rate limit: 0.5 rps.
- `product_url_patterns` у конфігу обмежують URL-індекс слагами великої побутової техніки; `sitemap_url_filters`
  не задано, бо дочірні sitemap-и не розбиті за категоріями.

## Фікстури
`tests/fixtures/sites/comfy.ua/`: картки Samsung RB38T600FSA/UA (немає в наявності) і RB38C600ES9/UA (в наявності,
зі знижкою), autosuggest для RB38T600FSA і F2J3WS2W.

## Обмеження
- У стані сторінки лише 5 відгуків; решта вантажиться окремим API (`SERVICE_REVIEWS_URL`), яке адаптер не викликає.
- Ціна й наявність — для Києва (`cityId=506`, `storeId=5`).
- Bosch SMS4HVI33E і Electrolux EW6SN406WI на Comfy не продаються (autosuggest порожній).

## Рішення щодо robots.txt
Оскільки `robots.txt` забороняє `/api/`, site-search Comfy вимкнено в конфігурації (`site_search: false`).
Картки товарів дозволені; їх знаходять URL-індекс (sitemap) і SearXNG. Увімкнути пошук можна, змінивши прапорець,
якщо власник сайту це дозволяє.

## Оновлення політики (ADR 0006, редакція 2)
Пошук на сайті виконується лише на запит агента (як дія користувача в браузері), тому `site_search: true`.
Фоновий обхід sitemap і далі дотримується robots.txt.
