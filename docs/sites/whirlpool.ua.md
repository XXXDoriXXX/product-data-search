# whirlpool.ua → whirlpool.com.ua

Дата дослідження: 2026-09-27. Інструменти: curl_cffi (impersonate chrome), curl, Patchright.

## Домен
- `whirlpool.ua` не є робочим сайтом виробника: HTTPS віддає сертифікат `CN=3mob-html.lestrotest.com`
  (curl_cffi: «no alternative certificate subject name matches target hostname»), HTTP скидає з'єднання
  (`Connection reset by peer`), `www.whirlpool.ua` — та сама помилка сертифіката.
- Офіційний український каталог Whirlpool (European Appliances Ukraine LLC, платформа Whirlpool EMEA) живе на
  `https://www.whirlpool.com.ua/`. Конфіг перенесено в `config/domains/whirlpool.com.ua.yaml`
  (`source_type: manufacturer`, `brand: Whirlpool`), `config/domains/whirlpool.ua.yaml` видалено,
  `domain` адаптера — `whirlpool.com.ua`. Документ лишається під іменем `whirlpool.ua.md`, як вимагає специфікація.

## Що знайдено
- Антибот-захисту немає, curl_cffi отримує 200. Сторінки — серверний HTML.
- Картка: `/w/<слаг>/<12NC>` (12 цифр), наприклад
  `/w/pral-na-mashina-whirlpool-z-frontal-nim-zavantazhennyam-solo-8-kg-ffb-8248-bv-ua/859991632760`.
- Характеристики — панель «Технічні характеристики» (`#techData`): блоки `.m-product-specifications__tech` із
  заголовком групи `.m-product-specifications__tech--title` («Продуктивність», «Програми», «Технічні
  характеристики», «Габарити») і пунктами `li` «<назва>: <значення>»; усі пункти є в HTML, кнопка «Дізнатися
  більше» лише розгортає список. Програми — пункти без значення.
- Штрих-код (EAN) — пункт «Штрих-код» у групі «Технічні характеристики».
- JSON-LD `Product` (назва, бренд, модель = комерційний код «FFB 8248 BV UA», опис) і `BreadcrumbList`
  («Головна» → категорія → назва товару). Ціни й наявності немає: сайт не продає онлайн
  (`data-sellable-online="Not Sellable Online"` у лістингу).
- Лістинги категорій `/pobutova-tehnika/<розділ>/<категорія>` рендеряться на сервері повністю, без пагінації:
  картки `.m-listing-item` з `data-name`, `data-commercial-code`, `data-product-code` (12NC) і посиланням на картку.
- robots.txt (`User-agent: *`): заборонені `/wp-search`, `/wp-compare`, `/product-compare`, `*fq=`, `*?sort=`,
  `/_fragment*` тощо. Картки й лістинги категорій дозволені.
- Sitemap `https://www.whirlpool.com.ua/wp-sitemaps/sitemap.xml` — один `urlset` на ~480 URL, з них ~320 карток `/w/`.

## Адаптер
- `extract`: групи характеристик із панелі (назва/значення — по першому «: »; пункти без значення групи
  зводяться в одну характеристику з назвою групи, наприклад «Програми: Делікатне, Полоскання та злив, …»).
  Екстрактор `adapter:whirlpool:css`. `model_strings` — з JSON-LD (комерційний код з пробілами і хвостом UA),
  `gtins` — «Штрих-код» з перевіркою контрольної цифри (12NC у GTIN не потрапляє). Хлібні крихти — JSON-LD без
  «Головна» і назви товару.
- `search`: пошук сайту заборонений, тому адаптер переглядає дозволені лістинги категорій (спершу пральні машини,
  холодильники, посудомийки…) і зупиняється на першій категорії, де є картка з моделлю в `data-name` або
  `data-commercial-code`. Для відсутньої моделі це до 11 запитів — `site_search: true`, але з `rps: 0.5` такий
  пошук повільний; основне джерело URL — sitemap.
- Спільні функції (`parse_spec_groups`, `listing_items`, `ListingSearchAdapter`) використовує й адаптер Indesit,
  який працює на тій самій платформі.

## Фетчер
- Стартовий рівень L1 (curl_cffi), `max_level: 2`, 0.5 rps, burst 3.

## Фікстури
`tests/fixtures/sites/whirlpool.com.ua/`: картка FFB 8248 BV UA, лістинги «Пральні машини» і «Холодильники».

## Обмеження
- Модель FFB 7038 BV UA на сайті відсутня (немає ні в sitemap, ні в лістингу пральних машин); замість неї взято
  FFB 8248 BV UA.
- Офіційного магазину з цінами на сайті немає, тому пропозицій адаптер не повертає.
- Відгуків на картках немає.
