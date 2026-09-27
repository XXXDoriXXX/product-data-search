# indesit.ua

Дата дослідження: 2026-09-27. Інструменти: curl_cffi (impersonate chrome), Patchright.

## Домен
- `https://indesit.ua/` → `https://www.indesit.ua/uk_UA` — офіційний каталог Indesit на платформі Whirlpool EMEA
  (та сама, що й `whirlpool.com.ua`). Домен у конфігу не змінювався.
- `indesit.com.ua` — окремий PrestaShop-магазин («офіційний магазин», sitemap указує на
  `whirlpool-store.com.ua`), з цінами, але без повної таблиці характеристик. Адаптер його не покриває; для
  пропозицій його можна додати окремим адаптером.

## Що знайдено
- Антибот-захисту немає, curl_cffi отримує 200. Сторінки — серверний HTML.
- Картка: `/uk_UA/i/<слаг>/f<код>` (є і `/ru_UA/...`), наприклад
  `/uk_UA/i/pral-na-mashina-indesit-z-frontal-nim-zavantazhennyam-solo-6-kg-omtwse-61051-wk-ua/f158824`.
- Характеристики — таблиця `.m-p-full-table__row`: заголовок групи `.m-p-full-table__title` («Енергоспоживання»,
  «Габарити», «Технічні характеристики», «Програми») і пункти `li` «<назва>: <значення>». У групі «Технічні
  характеристики» є «Штрих-код» (EAN), «12NC» і «F Code». Програми — пункти без значення.
- JSON-LD `Product` (назва, бренд, модель = комерційний код «OMTWSE 61051 WK UA», опис) і `BreadcrumbList`.
  Цін і відгуків на сайті немає.
- Лістинги категорій `/uk_UA/pobutova-tehnika/<розділ>/<категорія>` рендеряться повністю: картки
  `.m-product-list-item` з `data-name`, `data-commercial-code`, `data-f0` (12NC) і посиланням на картку.
- robots.txt (`User-agent: *`): заборонені `/uk_UA/id-search*`, `/ru_UA/id-search*`, `/*?filters`, `id-account*`,
  `*/web/*`, `*/public/*`. Картки й лістинги дозволені.
- Sitemap `https://www.indesit.ua/uk_UA/id-sitemaps/sitemap.xml` віддає 200 з порожнім тілом (як і
  `images-sitemap.xml`); записаний у конфіг на випадок, якщо запрацює.

## Адаптер
- Розбір спільний з Whirlpool (`pds.sites.adapters.whirlpool.parse_product`): групи характеристик
  (назва/значення по першому «: », пункти без значення зводяться в одну характеристику з назвою групи),
  `model_strings` з JSON-LD, `gtins` зі «Штрих-код» з перевіркою контрольної цифри (12NC відкидається).
  Екстрактор `adapter:indesit:css`.
- `product_request` переводить `/ru_UA/` у `/uk_UA/`.
- `search`: пошук сайту заборонений, тому адаптер переглядає дозволені лістинги 7 категорій (спершу пральні
  машини) і зупиняється на першій, де модель є в `data-name` або `data-commercial-code`. Сусідні моделі
  (OMTWSA 61052 W UA, OMTWSE 61252 W EU) відкидаються. Оскільки sitemap порожній, це основний спосіб знайти
  картки на самому сайті, тому `site_search: true`.

## Фетчер
- Стартовий рівень L1 (curl_cffi), `max_level: 2`, 0.5 rps, burst 3.

## Фікстури
`tests/fixtures/sites/indesit.ua/`: картка OMTWSE 61051 WK UA і лістинг «Пральні машини».

## Обмеження
- Для відсутньої моделі пошук робить 7 запитів.
- Пропозицій і відгуків немає.
