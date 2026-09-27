# electrolux.ua

Дата дослідження: 2026-09-27. Інструменти: `scripts/research_site.py` (Patchright), окремий Patchright-запис
усіх запитів, curl_cffi (impersonate chrome).

## Що знайдено
- `https://electrolux.ua/` → `https://www.electrolux.ua/ua/` (той самий домен, `www.` нормалізується реєстром).
  Антибот-захисту немає: curl_cffi отримує 200 і на картках, і на API. Сайт — Next.js (Optimizely CMS +
  SAP Commerce Cloud).
- Картка товару (`/ua/<розділ>/<розділ>/<категорія>/<підкатегорія>/<модель-малими-літерами>/`) рендериться на
  сервері. Повні характеристики — блок `.full-specifications__wrapper`: заголовок групи
  `.full-specifications__title` («Деталі», «Продуктивність», «Установка», «Інше») і пункти
  `.full-specifications__item` у вигляді «<назва>: <значення>» («Габарити (ВхШхГ), мм: 843x595x378»,
  «Штрих-код: 7333394128238», «Номер продукту (PNC): 914 342 438»). У групі «Деталі» частина пунктів — лише
  рекламні фрази без значення («Функція відкладеного пуску»).
- JSON-LD `Product`: назва склеєна з моделлю і PNC, `sku` = модель, `gtin13`, `category` (лише остання ланка),
  `aggregateRating` і кілька відгуків (`review` з іменами авторів — імена адаптер не бере).
- `__NEXT_DATA__` містить `modelId`, `productCode` (PNC) і `ean`, але не характеристики.
- Ціна й наявність на картці не рендеряться (`hasPrice: false`), їх підтягує браузер з OCC API:
  `GET /external/commerce/ccv2/occ/UKR-ELX/products/<PNC>?fields=DEFAULT&lang=uk` з `Accept: application/json`
  (без нього сервер віддає XML) → `price.value`, `price.currencyIso`, `stock.stockLevelStatus`
  (`inStock`/`lowStock`/`outOfStock`), `ean`, `modelId`, `extendedSpecifications` (лише кілька службових полів).
- Якщо моделі на сайті немає, URL картки редіректить на сторінку категорії з кодом 200.
- robots.txt (`User-agent: *` разом із Googlebot): заборонено `*/search/`, `*/?q=*`, `*/compare/`,
  `*/overlays/product-reviews/` тощо. Пошук сайту (`/ua/search/?q=`) і OCC-пошук
  (`/external/commerce/ccv2/occ/UKR-ELX/products/search/?query=...`, яким сайт будує і лістинги категорій) обидва
  підпадають під `*/search/`. Картки й OCC-картка товару (`/products/<PNC>`) дозволені.
- Sitemap з robots.txt (`/globalassets/sitemaps/www.electrolux.ua/sitemapindex.xml`) віддає 200 з порожнім тілом;
  `/sitemap.xml` — 404. Він записаний у конфіг на випадок, якщо запрацює.

## Адаптер
- `extract`: характеристики з `.full-specifications` (назва/значення ділиться по першому «: », група = заголовок
  блоку, пункти без значення пропускаються, дублікати відкидаються). Екстрактор `adapter:electrolux:css`.
- Назва — `og:title` («PerfectCare 600 Компактна пральна машина з фронтальним завантаженням EWS6426WU»),
  `model_strings` — `modelId`, `gtins` — «Штрих-код» і JSON-LD, лише коди з правильною контрольною цифрою
  (9-значний PNC відкидається).
- Хлібні крихти — назви пунктів меню для батьківських шляхів URL («Пральні машини», «Компактна»), запасний варіант —
  `category` з JSON-LD.
- Рейтинг і відгуки (без імен) — з JSON-LD.
- Пропозиція: другий запит до OCC API за PNC (з характеристики «Номер продукту (PNC)» або `productCode`);
  магазин «Electrolux», ціна `price.value`, наявність зі `stockLevelStatus`. Якщо API недоступне, запис лишається
  без пропозицій.
- `search` не реалізовано: будь-який пошук сайту заборонений robots.txt, `site_search: false`. Картки знаходять
  URL-індекс і SearXNG/SERP.
- Без блоку характеристик — `super().extract` (JSON-LD).

## Фетчер
- Стартовий рівень L1 (curl_cffi), `max_level: 2`, 0.5 rps.

## Фікстури
`tests/fixtures/sites/electrolux.ua/`: картка EWS6426WU (компактна пральна машина, 99 відгуків) і відповідь OCC API
для PNC 914342438 (ціна 17 299 грн, немає в наявності).

## Обмеження
- Electrolux EW6SN406WI на сайті відсутня (URL редіректить на категорію); замість неї взято EWS6426WU. Сайт
  показує лише кілька моделей кожної категорії.
- Повні характеристики на сайті скорочені порівняно з EPREL (немає класу енергоспоживання, шуму тощо).
- Без дозволеного пошуку й робочого sitemap нові картки знаходяться лише зовнішнім пошуком.
