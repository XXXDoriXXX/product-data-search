# hotline.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi і httpx.

## Що знайдено
- Сайт на Nuxt 2 із серверним рендерингом. І httpx (L0), і curl_cffi (L1), і headless Chromium (L2) отримують 200
  на картці та на пошуку; блокувань не помічено.
- Власного JSON API для читання без POST немає: браузер ходить у `POST /svc/frontend-api/graphql`, але лише
  за профілем, порівнянням, рекламою й трекінгом. Усі дані товару вже є в HTML.
- HTML-таблиця «Характеристики» в SSR порожня (значення `<!---->` домальовує клієнт), тому дані беруться
  зі стану `window.__NUXT__=(function(a,b,…){…return {…}}(…))` — це JS-вираз, не JSON. Адаптер розбирає його
  власним мінімальним парсером JS-літералів (об'єкти, масиви, рядки, числа, `void 0`, `!0`, `Array(n)`,
  `Object.create(null)`, `new Date(ts)`, присвоєння `x[0]=…` перед `return`), без виконання коду.
- `state.product`:
  - `productValues.edges[].node` — характеристики: `title` (напр. «Ширина, см»), `value` («59,5»),
    `isHeader` — заголовок групи з префіксом `#`; вузли `vendor` і `siteVendor` (посилання на сайт бренду)
    пропускаються;
  - `offers.edges[].node` — пропозиції магазинів: `firmTitle`, `price`, `conditionId` (0 — новий),
    `delivery.name`, `shipping`. Посилання `conversionUrl` (`/go/price/…`) — платний редирект у магазин,
    заборонений у robots.txt; його не беремо, `url` пропозиції — картка hotline;
  - `userReviews[].node` — відгуки: `reviewComment`, `strengths`, `weaknesses`, `averageRating` (0–50),
    `createdAt`; `author` не беремо;
  - `barcode` (EAN, є не в усіх товарів), `rating` (0–50), `vendor.title`, `title` (модель), `type`.
- `state.breadcrumbs.crumbs[].title` — хлібні крихти.
- JSON-LD `Product` є (назва, `model`, `AggregateOffer`, `aggregateRating`, відгуки), але без характеристик
  і без поштучних пропозицій. Звідти беруться `model_strings` і `rating_count`.
- Пошук: `https://hotline.ua/ua/sr/?q=<запит>` — SSR, `state.sr.productsSearch[]` з `title`, `vendor.title`,
  `url`, `minPrice`, `offerCount`, `techShortSpecifications`. Пошук часткових кодів повертає сусідні моделі
  (на «RB38T6» — 11 моделей), тому фільтр за назвою обов'язковий.
- Моделі Bosch SMS4HVI33E, LG F2J3WS2W, Electrolux EW6SN406WI на hotline не знайдено (0 результатів),
  тому фікстури зроблено на холодильниках Samsung.

## Адаптер
- `product_request` зводить російську й будь-яку іншу версію картки до `https://hotline.ua/ua/<розділ>/<товар>/`
  (українські підписи характеристик). Екстрактор: `adapter:hotline:json`.
- `extract`: стан Nuxt → характеристики з групами, усі пропозиції магазинів (ціна, назва магазину, стан),
  відгуки без авторів, рейтинг (`rating / 10`), EAN; потім злиття з JSON-LD. Якщо стану немає або він
  не розбирається — `super().extract` (JSON-LD + таблиці).
- Наявність: hotline показує лише чинні пропозиції, окремого поля наявності в пропозиції немає, тому кожна
  пропозиція — `in_stock`.
- Пошук: одна сторінка `/ua/sr/?q=<model.core>`, до 10 результатів, у яких назва «бренд + модель» містить модель.
- `is_product_url`: шлях `/(ua/)?<група-розділ>/<товар>/` (перший сегмент містить дефіс: `bt-holodilniki`).

## Фетчер
- Стартовий рівень: L0 (httpx віддає ту саму SSR-сторінку). `max_level: 2` — Patchright теж отримує 200.
- Rate limit: 0.5 rps.
- Sitemap: `https://hotline.ua/sitemap/sitemap_uk.xml` → 37 файлів `sitemap_ukN.xml.gz`, розділи в них
  перемішані, тож фільтрувати файли за назвою неможливо; відбір лише через `product_url_patterns`
  (`/ua/bt-…/…/` — побутова техніка), `sitemap_max_urls: 60000`.

## robots.txt
- Для `User-Agent: *` закрито `*/sr/` (пошук), `*/go/`, `*/cmp/` та ін.; для ClaudeBot, GPTBot, PerplexityBot
  окремо `Allow: /`. Адаптер робить один запит пошуку на запит користувача (не обхід), але якщо політика
  сервісу — дотримуватися правил для `*`, пошук hotline треба вимкнути (`searchable_for` порожній) і
  знаходити картки через sitemap/SearXNG.

## Фікстури
`tests/fixtures/sites/hotline.ua/`: картки Samsung RB38T600FSA (1 пропозиція, 3 відгуки) і RB38C676ES9
(41 пропозиція, EAN), пошук «RB38T600FSA» (1 результат) і «RB38T6» (11 результатів, для перевірки фільтра).

## Обмеження
- Розбір `__NUXT__` залежить від форми, яку генерує Nuxt 2; нова конструкція у виразі (інший конструктор,
  функція) зробить стан нерозбірним — тоді спрацює загальний шлях без характеристик і пропозицій магазинів.
- Відгуки: лише ті, що є в SSR (перша сторінка); `rating_count` — з JSON-LD.
- Наявність у пропозиціях не розрізняє «в наявності» й «під замовлення».
