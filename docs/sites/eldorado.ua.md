# eldorado.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi і httpx.

## Що знайдено
- Антибот-захисту немає: httpx (L0), curl_cffi (L1) і Patchright (L2) отримують 200 і на картці, і на API.
- Картка — React SSR. Увесь Redux-стан лежить у `<template id="reduxStore"><script>{...}</script>`:
  - `reduxAsyncConnect.product`: `id` (внутрішній id для API), `offer_id` (id з URL `/p<offer_id>/`), `title_ua`,
    `manufacturer.title`, `price`, `price_discount`, `sell_status`, `total_mark`, `comments_number`,
    `sale_barcode` (зазвичай порожній). Поля моделі/MPN у стані немає (бандл згадує колонки `partnum`/`model`
    таблиці goods, але ні в стані картки, ні у відповіді пошуку їх немає).
  - `productAttributes.data[]` — групи (`name_ua`) з атрибутами: `title_ua`, `unit_ua`, значення в
    `value[]` через `value_default_id` → `default_values[].title_ua` або `value_text_ua`/`value_int`/`value_numeric`.
    Сайт показує значення як «<значення> <одиниця>» («37 Дб», «12 кг / доб.»), так само формує адаптер;
    кілька значень з'єднуються через «, ».
  - `comments.commentsList` — перші 3 відгуки (`comment`, `advantages`, `disadvantages`, `rating.rating_value`,
    `created_at`, `parent_id`); імена (`user_name`, `user_profile`) не беремо.
- JSON-LD немає, microdata `Product` є (назва, бренд, ціна, хлібні крихти `BreadcrumbList` у `.product-crumbs`).
- `sell_status` (константи з бандла `179.*.bundle.js`): 0 — очікується постачання, 1 — недоступний,
  2 — закінчується, 3 — обмежено, 4 — в наявності, 5 — передзамовлення. Для недоступних товарів `price = 0.00`.
- JSON API `https://api.eldorado.ua/v1` (без логіну):
  - пошук: `/new_search?q=<запит>&limit=10&sort=relevance.asc&offset=0&showSimilarQueries` →
    `data.collection[]` з тими ж полями, що й `product` (URL = `/uk/<name>/p<offer_id>/`); якщо нічого не знайдено —
    HTTP 404 з `RECORDS_NOT_FOUND`;
  - відгуки: `/comments?goods_id=<id>&type=%27r%27&limit=10&offset=0&returnCommentsList&lang=ua` → `data[]`;
  - також є `/goods_catalog?offerIds=<offer_id>` (картка без характеристик) і
    `/goods_attributes_values_output/...` — адаптер їх не використовує, бо HTML уже містить усе.
- `robots.txt` не забороняє ні картки, ні пошук; `Sitemap: https://eldorado.ua/sitemap/sitemap-list.xml` — індекс
  тематичних файлів; побутова техніка — `sitemap-main-kitchen-uk.xml` і `sitemap-main-home-uk.xml` (~2.9 тис. URL).

## Адаптер
- `product_request` — звичайна HTML-картка. `extract` розбирає Redux-стан; якщо `comments_number > 0`, додатково
  тягне 10 відгуків з API (інакше лишаються 3 зі стану). Екстрактор: `adapter:eldorado:json`.
  Без стану — `super().extract` (microdata).
- Пропозиція: ціна `price` — поточна (0 → `None`); `price_discount` — стара перекреслена ціна, як ціна не використовується, наявність за `sell_status`, продавець «Eldorado».
- Пошук за словами (`keyword_search`): той самий `new_search` з `limit=20` → `data.collection[]` (ціна `price`,
  `price_discount` — стара перекреслена ціна; `desc_small_ua` — короткі характеристики, `total_mark`/`comments_number`).
  Пропозиція без ціни зберігається, щоб передати статус «немає в наявності».
- Хлібні крихти — з microdata `.product-crumbs [itemprop=name]`, запасний варіант — `breadcrumbs.data` зі стану.
- `model_strings` порожній: окремого поля моделі на сторінці немає.
- Пошук: `new_search` → лишаються товари, у назві яких є модель (RB34T600FSA/UA для запиту RB38T600FSA відкидається).

## Фетчер
- Стартовий рівень: L0 (httpx). `max_level: 2`.
- Rate limit: 0.5 rps (API на окремому хості `api.eldorado.ua`).

## Фікстури
`tests/fixtures/sites/eldorado.ua/`: картки LG F2J3WS2W (недоступна, 64 відгуки) і Samsung RB38C676ES9/UA
(закінчується, без відгуків), відгуки API для goods_id 1440821, пошук RB38T600FSA (2 товари, 1 збіг),
F2J3WS2W, SMS4HVI33E (404).

## Обмеження
- Samsung RB38T600FSA/UA є в каталозі, але недоступний (`sell_status 0`, ціни немає).
- Bosch SMS4HVI33E і Electrolux EW6SN406WI у каталозі відсутні.
- Відгуки API змішують українські й російські тексти (як на сайті); питання (`type='q'`) не беруться.
- Дати відгуків — локальний час Києва, зберігаються як UTC без зсуву (так само, як у інших адаптерах).
