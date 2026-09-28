# foxtrot.com.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi і httpx.

## Що знайдено
- Сайт не має антибот-захисту на картках: httpx (L0), curl_cffi (L1) і Patchright (L2) отримують 200.
- Картка товару — серверний HTML (ASP.NET, без вбудованого JSON-стану):
  - JSON-LD `Product` (тег `<script type="application/ld&#x2B;json">`): назва, бренд, `offers` (ціна, `availability`,
    `seller.name = Foxtrot`, `itemCondition`), `aggregateRating`, до 6 відгуків з оцінками, але без дат.
    Поле `mpn` насправді містить EAN (напр. `8806095545851`), а `sku` — внутрішній код Foxtrot.
  - Характеристики: блок `.pdp-main-properties-row` → `.pdp-main-properties-name` / `div.pdp-main-properties`,
    групи — `.pdp-main-properties-title` («Основні характеристики», «Розміри та вага»…). Одиниці в значенні
    («385 л», «35 дБ», «1400 об./хв.»).
  - Відгуки: `.pdp-main-reviews-tabs-content.active .pdp-comment-item` — дата `.pdp-comment-item-date`
    (ДД.ММ.РРРР), текст, «Переваги:»/«Недоліки:», оцінка `.pdp-comment-item-rating-num` («5/5», буває відсутня).
    Вкладка `question-answer-tab` — питання, їх не беремо. Ім'я автора (`.comment-item-title`) не беремо.
  - Статус «В наявності» — `.pdp-heading-status`.
- Пошук: сторінка `/uk/search?query=` рендерить результати на сервері, але для відсутніх моделей показує
  «нічого не знайдено». Попап пошуку (чанк `dist/new/js/3377.*.js`) викликає JSON API
  `https://foxtrot-api.evinent.site/api/search/autocomplete/<cityId>/<langId>/<запит>/true`
  (`cityId` — `data-city-id` елемента `#cityLocation`, 11 = Київ; `langId` 1 = українська). Відповідь:
  `products[]` з `title`, `url`, `price`, `priceOld`, `isAvailable`. Доступно через httpx/curl_cffi без cookies.
- `robots.txt`: для `*` закрито `*/search`, `*/product/get*`, службові блоки; картки `/uk/shop/*.html` відкриті.
  Sitemap: `https://www.foxtrot.com.ua/sitemap.xml` — індекс з тематичними файлами; побутова техніка —
  `sitemap_tehnika-dlia-kuhni.xml` і `sitemap_tehnika-dlia-doma.xml` (~15 тис. URL uk+ru).
- Моделі з еталонного набору (Samsung RB38T600FSA/UA, Bosch SMS4HVI33E, Electrolux EW6SN406WI, LG F2J3WS2W)
  на Foxtrot не продаються: autocomplete і пошукова сторінка порожні, у sitemap їх немає. Для фікстур узято
  Samsung RB38C676ES9/UA і Electrolux EW6F3414UU.

## Адаптер
- `product_request` — звичайна HTML-картка. `extract`: generic JSON-LD (ціна, наявність, рейтинг) + характеристики
  через `css_specs` + відгуки з HTML (дата, переваги/недоліки); якщо в HTML-відгуку немає зірок, оцінка береться
  з JSON-LD-відгуку з тим самим текстом. Екстрактор: `adapter:foxtrot:css`.
- `model_strings` порожній (на сторінці немає поля моделі, а `mpn` — це EAN); EAN переноситься в `gtins`.
- Без блоку характеристик — `super().extract` (generic).
- Пошук: autocomplete → лишаються товари, у назві яких є модель (RB38C676EB1/EEL, RB38C603ES9 відкидаються).
- Пошук за словами (`keyword_search`): HTML `https://www.foxtrot.com.ua/uk/search?query=<запит>` (може редиректити
  в категорію) — картки `.product-grid div.product-card` (`data-title`, `data-price`, `data-variant`, рейтинг, стара
  ціна; ~26–42 товари); якщо карток немає (редирект на картку товару, порожня видача) — autocomplete (до ~12).
- `is_product_url`: `/(uk|ru)/shop/<слаг>.html`, де в слагу є цифра (категорії й фільтри на кшталт
  `holodilniki_no-frost.html` відсікаються).

## Фетчер
- Стартовий рівень: L0 (httpx дає 200 і на картці, і на API). `max_level: 2` (Patchright теж проходить).
- Rate limit: 0.5 rps на хост (API на окремому хості `foxtrot-api.evinent.site`).

## Фікстури
`tests/fixtures/sites/foxtrot.com.ua/`: картки Samsung RB38C676ES9/UA і Electrolux EW6F3414UU,
autocomplete для RB38C676ES9 (4 товари, 1 збіг) і F2J3WS2W (порожньо).

## Обмеження
- На картці лише 6 останніх відгуків; повний список вантажиться окремим запитом, який адаптер не робить.
- Autocomplete повертає до ~4 товарів; для загальних запитів цього мало, але для точної моделі достатньо.
- Ціна й наявність — для Києва (`cityId=11`); `isAvailable` в autocomplete залежить від міста.
- Товарів з іншими станами наявності (немає / передзамовлення) у фікстурах немає: мапінг іде через
  `availability` з JSON-LD.
