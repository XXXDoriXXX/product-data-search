# allo.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi і httpx.

## Що знайдено
- Сайт на Nuxt 2 із серверним рендерингом (бекенд Magento). httpx (L0), curl_cffi (L1) і Patchright (L2)
  отримують 200 на картці й на пошуку; блокувань не помічено. Сторінки важкі: 1,3–1,7 МБ HTML.
- Стан сторінки — `window.__ALLO__=(function(a,b,…){…return {…}}(…))`, та сама форма, що `__NUXT__` на hotline;
  розбирається тим самим парсером JS-літералів (`nuxt_state(body, "__ALLO__")` з `pds.sites.adapters.hotline`).
- `state["product-view"]`:
  - `product` — `name`, `brand`, `product_url`, `additional.price` («32299.00», «0.00» якщо немає),
    `additional.special_price`, `additional.stock_status` (1 — в наявності, 0 — немає), `sku` (артикул магазину,
    не MPN — не беремо);
  - `specs.specs_list[]` — групи `title` з `items[].label` / `items[].values[].value`, одиниці вже в значенні
    («385 л», «203 см», «37 дБ»);
  - `seller.logotype.label` — продавець маркетплейсу (напр. «thm»); у товарів самого Алло мітки немає;
  - `discussion.comments.items[]` — перші 3 відгуки: `text`, `advantages`, `flaws`, `rating.value`,
    `date_label.date_published`, `type` («review»); `author` не беремо;
  - `review.short_info` — `reviews_count` і середня оцінка (поле зветься `rating_count`).
- `state.common.breadcrumbs[].label` — хлібні крихти.
- JSON-LD `Product` (`@graph`) є: назва, бренд, `Offer` з ціною й наявністю, `aggregateRating`, 3 відгуки.
  Модельного коду (MPN) і штрихкоду немає ні в JSON-LD, ні в характеристиках, тож `model_strings` і `gtins`
  порожні — модель ідентифікується з назви.
- Ціна ще окремо віддається ESI-блоком (`/ua/page_cache/block/esi/...`), але ті самі числа вже є в стані.
- Пошук: `https://allo.ua/ua/catalogsearch/result/?q=<запит>` — SSR, `state["catalog/category/product-list"].products[]`
  з `name`, `url`, `price.price`, `stock_status`, `description_attributes`. Підказки
  `/ua/catalogsearch/ajax/suggest/` віддають JSON, але шум (на «RB38C676ES9» — світлові покажчики «УА-2»),
  тому не використовуються.
- Моделі Samsung RB38T600FSA, Bosch SMS4HVI33E, Electrolux EW6SN406WI на allo не знайдено; LG F2J3WS2W є
  лише в маркетплейс-продавців без наявності. Основна фікстура — Samsung RB38C676ES9/UA.

## Адаптер
- `product_request` зводить `/ru/` та адреси без мови до `https://allo.ua/ua/<категорія>/<товар>.html`.
  Екстрактор: `adapter:allo:json`.
- `extract`: стан → характеристики з групами, одна пропозиція (ціна `special_price` або `price`, наявність
  з `stock_status`, магазин — «ALLO» або мітка продавця маркетплейсу), відгуки без авторів, рейтинг;
  потім злиття з JSON-LD. Товар без ціни, але з `stock_status: 0` дає пропозицію `out_of_stock` без ціни.
  Без стану — `super().extract`.
- Пошук: одна сторінка пошуку за `model.core`, до 10 результатів, у яких назва містить модель.
- `is_product_url`: `/(ua|ru/)?<категорія>/<товар>.html`.

## Фетчер
- Стартовий рівень: L0. `max_level: 2`.
- Rate limit: 0.5 rps.
- robots.txt: немає групи для `*`; обмеження є лише для Googlebot (службові сторінки) і для кількох ботів
  (PetalBot, Yandex… — повна заборона; GPTBot — міські підкаталоги). Пошук і картки для нас не закриті.
- Sitemap: `https://allo.ua/ua-sitemap.xml` → `map/secure/{categories,products,…}/ua-sitemapN.xml.gz`;
  файли товарів пронумеровані без категорій, тому `sitemap_url_filters` лишає тільки `/map/secure/products/`,
  а `product_url_patterns` — категорії великої побутової техніки (холодильники, морозильні камери, пральні,
  сушильні, посудомийні машини, духові шафи, варильні поверхні, витяжки, плити). `sitemap_max_urls: 60000`.

## Фікстури
`tests/fixtures/sites/allo.ua/`: картка Samsung RB38C676ES9/UA (в наявності, 16 відгуків, 3 у SSR),
картка LG F2J3WS2W від продавця «thm» (немає в наявності), пошук «RB38C676ES9» (2 результати).

## Обмеження
- У SSR лише 3 перші відгуки; решта підвантажується клієнтом.
- Пропозиції інших продавців для товарів типу `differentsellers` (`offers.offersProducts`) у SSR порожні;
  береться лише основна пропозиція сторінки.
- Сторінки великі (≈1,7 МБ), тож кожна картка й пошук — важкий запит.
