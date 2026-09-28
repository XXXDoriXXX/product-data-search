# prom.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi.

## Що знайдено
- Маркетплейс дрібних магазинів: кожна картка `/ua/p<id>-<urlText>.html` належить одному продавцю (`company`).
  Той самий товар продають десятки магазинів з різними назвами, цінами й наборами характеристик.
- Сторінки — React SSR з Apollo GraphQL. Стан кешу лежить у `window.ApolloCacheState = {...}` (чистий JSON) у
  двох формах, які сайт віддає навперемін:
  - «швидкий кеш» `_FAST_CACHE["ProductCardPageQuery{...}"].result` / `_FAST_CACHE["SearchListingQuery{...}"].result`
    з повними (денормалізованими) результатами запитів;
  - нормалізований кеш Apollo: `ROOT_QUERY["product({\"id\":N})"]`, `ROOT_QUERY["productOpinionOnProductCardListing(...)"]`
    з посиланнями `{"__ref": "Model:..."}`. Адаптер розв'язує `__ref` рекурсивно і читає обидві форми.
- Поля картки (`product`): `name`/`nameForCatalog`, `price`, `discountedPrice`, `priceCurrency`,
  `presence.presence` (`avail`, `not_avail`, `order`, …), `catalogPresence.title` («В наявності», «Готово до
  відправки», «Недоступний»), `company.name` (назва магазину), `manufacturerInfo.name`, `breadCrumbs.items[].caption`,
  `attributes[]` (`name`, `group`, `values[].value` — характеристики, які вніс продавець, як є, включно з
  дублікатами й машинним перекладом), `identifiers {gtin, mpn}` (зазвичай `null`), `sku` (код продавця — не
  використовується), `productOpinionCounters {rating, count}`, `descriptionPlain`.
- Відгуки на картці: `productOpinionOnProductCardListing.opinions[]` — `title`, `text`, `pros`, `cons`, `rating`,
  `dateCreated`, `authorName` (не береться).
- Видача пошуку: `listing.page.products[].product` — `id`, `urlText`, `name`, `price`, `presence`, `company.name`,
  `company.regionName`. URL картки = `https://prom.ua/ua/p<id>-<urlText>.html`.
- JSON-LD `Product` є, але його `url` веде на сторінку моделі `/ua/m<modelId>-...`, а `availability` не завжди
  збігається з карткою, тому адаптер його не використовує.
- Ціни-заглушки: недоступні товари часто мають ціну 1 або 2 грн — такі ціни (< 10 грн) відкидаються.
- Клієнтський GraphQL (`POST https://prom.ua/graphql`) під час дослідження робив лише службові запити
  (`ComparisonCountQuery`, `CompareProductsQuery`); тексти запитів картки й пошуку лежать у лениво завантажуваних
  чанках бандла, тому адаптер не ходить у GraphQL напряму.

## Антибот
- Після ~8 запитів curl_cffi за кілька хвилин сайт почав віддавати «порожню» оболонку (8 КБ) з
  `window._SSR_SKIPPED=true` і скриптом `evo-power/solve.js` — без Apollo-стану. Patchright у той самий час
  отримував повний SSR.
- Адаптер розпізнає `_SSR_SKIPPED=true` і повторює запит з `min_level=2` (Patchright). Детектор блокувань
  каскаду цю оболонку як блок не розпізнає (див. пропозиції у звіті).

## robots.txt
- Картки `/p<id>-...html` і `/ua/p<id>-...html` дозволені.
- **Пошук заборонений**: `Disallow: */search` (і загальне `Disallow: /*?`). Інших публічних ендпоінтів пошуку
  без POST у GraphQL немає. Адаптер реалізує пошук через `/ua/search?search_term=`; вмикати чи ні — рішення
  супровідника.
- Sitemap: `sitemap_products-new.xml` (94 файли по ~50 тис. URL усіх категорій вперемішку, URL без `/ua/`),
  `sitemap_products-promoted.xml`, `sitemap_models.xml` (сторінки моделей `/m...`, `Disallow: /m*/offers*.html`).

## Адаптер
- `product_request` — HTML-картка. `extract`: якщо SSR пропущено — повтор на L2; далі Apollo-кеш → `ExtractedRecord`,
  екстрактор `adapter:prom:json`. Без кешу — `super().extract` (JSON-LD).
- Пропозиція: ціна `discountedPrice`/`price`, наявність за `presence`, `shop` = назва компанії продавця,
  `condition=used`, якщо атрибут «Стан» або назва містять «вживаний», «б/у», «уцінка», «відновлений».
- `model_strings` — лише `identifiers.mpn` (не цифровий), `gtins` — `identifiers.gtin` з довжиною 8/12–14.
- Пошук за словами (`keyword_search`): той самий `GET /ua/search?search_term=<текст>` (з повтором на L2 для SSR-оболонки), усі ~29 товарів першої сторінки `listing.page.products` → `Listing` з `shop` = `company.name`, містом `company.regionName`, ціною, наявністю й `details` (рейтинг, стара ціна, відгуки про продавця, статус); друга сторінка не запитується.
- Пошук: лишаються товари, у назві яких є модель, і відкидаються аксесуари/запчастини, де перед моделлю стоїть
  «для», «до», «під», «сумісний» («Манжета люка для пральної машини LG F2J3WS2W»). Сусідні моделі (RB34T600,
  RB38T603, RB38T600ESA) відсікає `mentions`; ринкові хвости (`/RU`, `EU`) лишаються — їх оцінює матчер.

## Фетчер
- Стартовий рівень: L1 (curl_cffi), `max_level: 2` (Patchright для SSR-оболонки). rps 0.3, burst 1 — сайт швидко
  перемикається на оболонку.
- `product_url_patterns` відбирають слаги побутової техніки (пральні/сушильні/посудомийні машини, холодильники,
  морозильні камери, духові шафи, варильні поверхні); у першому файлі sitemap (50 тис. URL) під шаблон не потрапило
  жодного URL — sitemap майже не дає техніки, основний шлях — пошук або зовнішні пошуковики. `sitemap_max_urls: 20000`.

## Фікстури
`tests/fixtures/sites/prom.ua/`: картки Samsung RB38T600FSA/UA (Smart House, недоступний, 46 атрибутів продавця,
швидкий кеш), Indesit OMTWSE 61051 WK UA («Орбіта», в наявності, нормалізований кеш), манжета люка LG (3 відгуки);
видача пошуку F2J3WS2W (25 товарів, з них 1 запчастина), RB38T600FSA (сусідні моделі й сторонні товари),
OMTWSE61051WK (уцінки й сусідні моделі), оболонка з `_SSR_SKIPPED=true`.

## Обмеження
- Пошук заборонений robots.txt.
- Швидке перемикання на SSR-оболонку: без L2 сторінки порожні; навантаження має бути мінімальним.
- Якість характеристик залежить від продавця: дублікати, машинний переклад («Кількість фотоапаратів»), службові
  поля («Доставка/ Оплата»). Для характеристик цей домен — слабке джерело (`small_shop`).
- Відгуки — лише ті, що показані на картці конкретного продавця; відгуки на рівні моделі (`model.counters`) не
  збираються. Рейтинг — рівня картки.
- Місто продавця є лише у видачі пошуку (`company.regionName`), на картці його немає, тому `OfferData.city` порожнє.

## Рішення щодо robots.txt
Сервіс дотримується правил `User-agent: *` (ADR 0006); пошук сайту ними заборонено, тому `site_search: false`.
Фетчер також відмовляє в таких URL. Картки товарів дозволені й знаходяться через URL-індекс і SearXNG.

## Оновлення політики (ADR 0006, редакція 2)
Пошук на сайті виконується лише на запит агента (як дія користувача в браузері), тому `site_search: true`.
Фоновий обхід sitemap і далі дотримується robots.txt.
