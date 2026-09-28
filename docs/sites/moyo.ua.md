# moyo.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi і httpx.

## Що знайдено
- Класичний серверний рендеринг (PHP), без стану фреймворку. httpx (L0), curl_cffi (L1) і Patchright (L2)
  отримують 200; блокувань не помічено. Картка ≈ 350 КБ.
- Браузер робить лише `POST /frontendApi/products/getProductsInfo` (бонуси, іконки) і `POST /site/getHeaderInfo`;
  обидва не потрібні, а `/frontendApi/` закритий у robots.txt. Усі дані — в HTML картки:
  - таблиці характеристик `div.product_characteristics_block` → `h3.product_characteristics_subtitle` (група),
    `tr.product_characteristics_list_item` → `td.key` / `td.value` (рядки з класом `hide` теж є в HTML,
    лише сховані); серед них «Модель», «Артикул», «Штрихкод» (EAN);
  - microdata `Product`: `name`, `brand`, `mpn`/`model`, `Offer` (`price`, `availability`), `aggregateRating`
    (`ratingValue`, `reviewCount`), `Review` з `reviewBody`, `reviewRating`, `author`;
  - відгуки: `.js-reviews-list .product_review-item_block.js-parent-comment` — текст
    `.product_review-item_text`, «Переваги»/«Недоліки» (`.product_review-item_advantages`, `.negative`),
    дата текстом «7 лютого 2026, 19:08»; ім'я автора (`itemprop=author`) не беремо; відповіді магазину
    (дочірні коментарі) пропускаються;
  - хлібні крихти — microdata `ol.breadcrumbs`.
- JSON-LD на сторінці лише WebSite/Organization.
- Пошук: `https://www.moyo.ua/ua/search/new/?q=<запит>` — SSR, картки `div.product-card[data-product_id]`
  з `data-name`, `data-price`, `data-status-product`, `data-category` і посиланням на картку. Пошук дуже
  «розмитий»: на «RB38C676ES9» віддає 98 товарів (пам'ять Kingston, іграшки Robo Alive, інший холодильник
  Samsung), тому фільтр за назвою обов'язковий.
- Моделі Samsung RB38T600FSA/RB38C676ES9, Bosch SMS4HVI33E, LG F2J3WS2W, Electrolux EW6SN406WI у MOYO не
  продаються; фікстура — Electrolux EW6T427U (вертикальна пральна машина, 5 відгуків).

## Адаптер
- `product_request` зводить адресу без мови до `https://www.moyo.ua/ua/<slug>/<id>.html`. Екстрактор:
  `adapter:moyo:css`.
- `extract`: загальний шлях (microdata + мета) → характеристики з групами через `css_specs`, EAN зі спеки
  «Штрихкод», хлібні крихти, відгуки без авторів, рейтинг, магазин «MOYO» у пропозиції; `page_text` =
  назва + крихти + рядки характеристик. Якщо таблиці характеристик немає — `super().extract`.
- «Артикул» у `model_strings` не йде (це поле магазину, хоч у цього товару збігається з моделлю);
  `model_strings` беруться з microdata `mpn`/`model`.
- Пошук: одна сторінка пошуку за `model.core`, до 10 карток, у яких `data-name` містить модель.
- Пошук за словами (`keyword_search`): той самий `GET /ua/search/new/?q=<текст>` (24 картки на сторінку; якщо їх менше за `limit` і є посилання на другу сторінку — ще `&page=2`), усі картки → `Listing` з `shop` = «MOYO», ціною `data-price`, наявністю з `data-status-product`, `details` — перші 3 пункти `ul.product-card_info_list` (крім «Модель») і кількість відгуків.

## Фетчер
- Стартовий рівень: L0. `max_level: 2`.
- Rate limit: 0.5 rps.
- Sitemap: у robots.txt немає `Sitemap:`, `/sitemap.xml` віддає 404, а `/sitemap_*` закрито. URL-індекс
  для moyo наповнюється лише з пошукових провайдерів; `product_url_patterns` лишено для їх фільтрації.

## robots.txt
- Для `*` закрито `/search*`, `/frontendApi/`, `*/GetProductInfo/` та ін. Адреса `/ua/search/new/` під правило
  `/search*` буквально не підпадає, але сам сайт посилається на `/search/new?...`, тож намір власника — не
  індексувати пошук. Адаптер робить один запит пошуку на запит користувача (не обхід); якщо політика сервісу
  суворіша, пошук moyo треба вимкнути (`searchable_for` порожній).

## Фікстури
`tests/fixtures/sites/moyo.ua/`: картка Electrolux EW6T427U (id 683351), пошук «EW6T427U»
(картка моделі й сусідні Electrolux), пошук «RB38C676ES9» (лише шум — для перевірки фільтра).

## Обмеження
- У HTML 4 з 5 відгуків (п'ятий підвантажується); `rating_count` — з microdata.
- Наявність — з microdata `Offer.availability`; стани «Закінчується» (`data-status-product`) видно лише в пошуку.

## Рішення щодо robots.txt
Сервіс дотримується правил `User-agent: *` (ADR 0006). Сторінка пошуку сайту ними заборонена, тому
site-search цього домену вимкнено (`site_search: false`); картки товарів дозволені й знаходяться через
URL-індекс (якщо є sitemap) і SearXNG. Код пошуку лишається і вмикається прапорцем, якщо політика зміниться.

## Оновлення політики (ADR 0006, редакція 2)
Пошук на сайті виконується лише на запит агента (як дія користувача в браузері), тому `site_search: true`.
Фоновий обхід sitemap і далі дотримується robots.txt.
