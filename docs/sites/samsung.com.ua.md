# samsung.com/ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi.

## Що знайдено
- AEM-сайт із серверним рендерингом. curl_cffi (L1) отримує картку 200 без блокувань; картка ≈ 1–1.4 МБ
  (≈ 150 КБ у gzip).
- Картка товару (`/ua/<категорія>/<підкатегорія>/<slug>-<код моделі>/`) містить усе потрібне в HTML:
  - характеристики: блок `.pdd32-product-spec__item` (група — `.pdd32-product-spec__title`), рядки
    `li.pdd32-product-spec__content-item` → `…-item-title` / `…-item-desc`. Перша група «Огляд»
    (`.pdd32-product-spec__item--overview`) дублює ключові рядки інших груп, тому пропускається.
    Значення беремо як є, з одиницями сайту («390 л», «264 kWh/year», «35 dBA», «4 EA»);
  - JSON-LD `Product`: `sku` = код моделі («RB38C676ES9/UA»), `brand`, `offers` (ціна з акцією,
    `availability`), `BreadcrumbList`;
  - окремий JSON-LD `#bv-jsonld-reviews-data` (Bazaarvoice SEO): `review[]` з `headline`, `reviewBody`,
    `reviewRating`, `datePublished`, `author` і `aggregateRating` (`ratingValue`, `ratingCount`).
- EAN/GTIN сайт не публікує: його немає ні в HTML, ні в JSON-LD, ні у відповідях
  `searchapi.samsung.com` та `api.shop.samsung.com` (перевірено на RB38C676ES9/UA і WW80FG5L32AELE).
- Браузер на картці викликає:
  - `https://searchapi.samsung.com/v6/front/b2c/product/card/detail/newhybris?siteCode=ua&modelList=<коди>` —
    картки моделей за точним кодом (сімейство з кольорами: `modelCode`, `displayName`, `pdpUrl`, `price`,
    `promotionPrice`, `stockStatusText`, `ratings`, `reviewCount`). Працює через curl_cffi без cookies;
  - `https://api.shop.samsung.com/tokocommercewebservices/v2/ua/products/<код>/**?fields=SIMPLE_INFO` —
    ціна, акційна ціна, `stockLevelStatus`. Адаптеру не потрібен: те саме є в JSON-LD картки.
- Моделі зі специфікації: RB38T600FSA/UA і WW80T4020EE/UA зняті з продажу. Картки на кшталт
  `.../rb7300t-spacemax-400l-white-rb38t600fww-ua/` відповідають 302 на `/ua/refrigerators/all-refrigerators/`,
  у sitemap їх немає, API карток повертає порожній список. Для RB38T600FSA/UA лишилася сторінка підтримки
  `/ua/support/model/RB38T600FSA/UA/` — лише назва, хлібні крихти й інструкції, без характеристик (її XHR теж
  без специфікацій); `/ua/support/model/WW80T4020EE/UA/` — 404. Тому фікстури — живі сусідні моделі:
  холодильник RB38C676ES9/UA (та сама серія RB38, 385 л) і пральна машина WW80FG5L32AELE (8 кг).

## Адаптер
- Екстрактор `adapter:samsung:css`: загальний шлях (JSON-LD) → характеристики з групами через `css_specs`;
  `model_strings` = `sku` із JSON-LD (запасний варіант — `data-model-code`); назва — `<title>` без
  « | Samsung Україна» («Холодильник Samsung RB38C676ES9/UA, 385л»), якщо в ній є код моделі, інакше h1;
  відгуки з Bazaarvoice JSON-LD (заголовок + текст, оцінка, дата; без авторів), рейтинг і кількість оцінок;
  пропозиція магазину «Samsung Україна»; `page_text` = назва + код + крихти + рядки характеристик.
- Якщо запит на картку закінчився редиректом не на картку (знята модель → категорія), `extract` повертає
  `None`, щоб сторінка категорії не стала «даними моделі». Без блоку характеристик (наприклад, сторінка
  підтримки) — `super().extract`.
- Пошук: один запит до API карток. Якщо в запиті є ринковий суфікс (`RB38T600FSA/UA`) — шукаємо саме цей
  код; якщо ні — варіанти `<ядро>/UA`, `<ядро>UA`, `<ядро>U1`, `<ядро>LE`, `<ядро>` (у UA-каталозі
  трапляються всі: `RB38C676ES9/UA`, `RB50DG601EB1UA`, `DW60DG760B00U1`, `WW80FG5L32AELE`). API віддає все
  сімейство (інші кольори), тому лишаються тільки картки, чий `modelCode` — запитана модель. Заголовок хіта —
  `displayName` + код, ціна — `promotionPrice` або `price`.
- `is_product_url`: трирівневий шлях під `/ua/` у категоріях побутової техніки, останній сегмент закінчується
  кодом моделі. Категорії, фільтри (`/ua/dishwashers/45-cm/`), підтримка, комплекти й аксесуари не проходять.

## Фетчер
- Стартовий рівень: L1 (curl_cffi), `max_level: 2`. Rate limit: 0.5 rps.
- Sitemap: `https://www.samsung.com/ua/da-sitemap.xml` (побутова техніка, ≈ 590 URL, з них 273 — картки
  за `product_url_patterns`). Індекс `/ua/sitemap.xml` → `b2c-sitemap.xml` → `da-sitemap.xml`; беремо одразу
  останній, тому `sitemap_url_filters` не потрібні. `sitemap_max_urls: 5000`.

## robots.txt
- `www.samsung.com/robots.txt`, група `User-agent: *`: закрито `/*/search/`, `/*/ai-search/`, `/*/system/*`,
  `/*/c/p/`, `/*/common/review/`, `/*/multistore/*` та ін. Картки товарів і сторінки підтримки дозволені.
- Сторінку пошуку сайту (`/ua/search/`) адаптер не використовує. API карток живе на окремому хості
  `searchapi.samsung.com`, де `robots.txt` відповідає 500 (файлу немає); за ADR 0006 на таких API-хостах діють
  лише ліміти частоти. Це не повнотекстовий пошук, а поштучний запит карток за точним кодом моделі — той самий,
  що робить сама картка товару. Тому `site_search: true`.

## Фікстури
`tests/fixtures/sites/samsung.com/`: картки RB38C676ES9/UA (44 характеристики, 9 відгуків, немає в наявності)
і WW80FG5L32AELE (51 характеристика, 1 відгук, в наявності); відповіді API карток для `RB38C676ES9` (сімейство
з 3 кольорів), `WW80FG5L32AE` (склеєний суфікс LE) і `RB38T600FSA/UA` (порожній список — модель знята).

## Обмеження
- EAN недоступний на сайті виробника — його треба брати з ритейлерів.
- Зняті моделі (у тому числі обидві моделі зі специфікації) не мають карток; сторінка підтримки дає лише назву.
- Відгуки — ті, що Bazaarvoice вбудовує в HTML (до ~10); решта підвантажується скриптом BV.
- Кілька міток у пральних машинах сайт подає англійською («Energy Consumption (100 cycles)») — зберігаються
  як є.
