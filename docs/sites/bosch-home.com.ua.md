# bosch-home.com.ua → bosch-home.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка через curl_cffi.

## Домен
Специфікація називає `bosch-home.com.ua`, але цей домен лише перенаправляє:
`https://www.bosch-home.com.ua/` → 301 `https://www.bosch-home.ua/` → 302 `/uk/` → 308 `/uk`;
`http://bosch-home.com.ua/` → 301 на https того ж домену → 301 на `bosch-home.ua`; будь-який шлях
(`/catalog/...`) → 301 на той самий шлях у `bosch-home.ua`. Сторінки віддає лише `www.bosch-home.ua`, тому
конфігурація — `config/domains/bosch-home.ua.yaml` (`domain: bosch-home.ua`, `brand: Bosch`), старий файл
`bosch-home.com.ua.yaml` видалено. Документ лишається під старою назвою, як вимагає специфікація.
Посилання на старий домен ще трапляються в самій розмітці (крихта «Прилади» веде на
`https://www.bosch-home.com.ua/uk/produkty`).

## Що знайдено
- Next.js (App Router, RSC). curl_cffi (L1) отримує картку 200 без блокувань; картка ≈ 640–800 КБ
  (≈ 80–100 КБ gzip). Мови: `/uk` і `/ru`; беремо `/uk` (`path_prefix: /uk/`).
- Адреси карток: канонічна `/uk/mkt-product/<категорія>/<підкатегорії…>/<МОДЕЛЬ>` і коротка
  `/uk/mkt-product/<МОДЕЛЬ>` — обидві віддають ту саму картку (200, без редиректу). Для знятих моделей
  (WAN28263UA) канонічна адреса і є короткою.
- JSON-LD `Product`: `name` («Серія 4 Пральна машина з фронтальним завантаженням 8 kg 1400 об./хв.»), `mpn`,
  **`gtin` (EAN)**, `brand`, `aggregateRating` (`ratingValue`, `reviewCount`), `offers`; `additionalProperty` —
  маркетингові описи функцій (довгі тексти), не характеристики. `BreadcrumbList` — з порожнім першим пунктом.
- Характеристики — у RSC-потоці (`self.__next_f.push([1,"…"])`), не в HTML-таблиці:
  - `overviewSpecifications` — «Технічний огляд»: структуровані `{key, name.text, value.text, unit}`
    (`DIM_WASHER` «Розміри приладу» = «848x598x550» мм, `ENERGY_CLASS_2017`, `WATER_CONS_ECO_2017`,
    `NOISE_CLASS_2017`, `AQUASTOP`, `HOMECONNECTABLE`…); булеві значення — ключі
    `specifications.translatedBoolean.yes|no`, переклад («Так»/«Ні») лежить у тому ж потоці;
  - `specifications` — «Специфікації»: в UA-каталозі це одна безіменна група текстових рядків PIM
    («Швидкість віджиму**: 0 - 1400 U/min», «Об"єм барабану: 55 літри», «Контроль дисбалансу»). Саме так їх
    показує і сторінка (секція `data-testid=specifications`). Повної таблиці на кшталт німецького сайту немає.
- Ціни немає: `productCatalogSetup: MARKETING_ONLY`, `shopRetailPriceStatus: DISABLED`, у потоці
  `"price":"0"`. JSON-LD поточних моделей містить `AggregateOffer` зі списком ритейлерів «де купити»
  (Epicentr, Allo, Rozetka, Foxtrot… через click.channelsight.com) — лише наявність, без цін.
- Відгуки: у JSON-LD лише агрегат; у RSC-потоці `reviews.reviewsList` порожній — тексти вантажить клієнт через
  `/graphql?operationName=…`, а це закрито robots.txt.
- Моделі зі специфікації: WAN28263UA — картка є (знята з продажу, «Out of Stock - Outdated|Not Buyable»,
  EAN 4242005394647, 9 оцінок); SMS4HVI33E — `/uk/mkt-product/SMS4HVI33E` → 404, у sitemap немає. Замість
  неї фікстура — поточна окремостояча 60 см SMS4IKC62T (EAN 4242005346790).

## Адаптер
- Екстрактор `adapter:bosch:json`: загальний шлях (JSON-LD: gtin, mpn, рейтинг, крихти) → характеристики з
  RSC-потоку: спершу «Технічний огляд» (мітка, значення + одиниця, булеві перекладено), далі рядки
  «Специфікації»: «мітка: значення» ділиться за першою двокрапкою (зноски `¹`, `**` з мітки прибираються,
  значення без змін), рядок, що закінчується двокрапкою, склеюється з наступним («Діаметр отвору
  завантажувального люка:» + «30 см, …»), рядки без двокрапки (функції) зберігаються як
  мітка «Специфікації» = текст рядка. `model_strings` = `mpn`, назва = «Bosch <mpn> <name>», бренд «Bosch».
  Пропозиції без ціни (ритейлери «де купити») відкидаються. `page_text` = назва + крихти + рядки.
- Без RSC-характеристик — `super().extract`.
- Пошук: сторінка пошуку (`/*/search/`) і GraphQL закриті robots.txt, тому адаптер робить один запит
  короткої адреси `/uk/mkt-product/<ядро моделі>` і повертає хіт, лише якщо `mpn` у JSON-LD збігається із
  запитаною моделлю. URL хіта — канонічний `@id` із JSON-LD (для SMS4IKC62T — довга адреса з категорією).

## Фетчер
- Стартовий рівень: L1 (curl_cffi), `max_level: 2`. Rate limit: 0.5 rps.
- Sitemap: `https://www.bosch-home.ua/sherpa-sitemap-index.xml` → `/uk/sherpa-sitemap-1.xml` (фільтр
  `sitemap_url_filters` відкидає `/ru/`), ≈ 400 URL, 320 карток, з них 235 — велика техніка й пилососи за
  `product_url_patterns` (без кавомашин і дрібної кухонної техніки). `/uk/sitemap.xml` (5 МБ через
  `hreflang`-альтернативи) містить ті самі картки, тому не використовується.

## robots.txt
- `www.bosch-home.ua/robots.txt`, група `User-agent: *`: закрито `/*ajax/`, `/*graphql?operationName*`,
  `/*/search/`, `/*/comparison/`, `/*checkout/`, `/manual/`, `/*/manual/`, `/productdrawings/`,
  `/supportdetail/` та ін. Картки `/uk/mkt-product/…` дозволені.
- Повнотекстовий пошук сайту не використовуємо; пряма перевірка картки — запит дозволеної сторінки, тому
  `site_search: true`.

## Фікстури
`tests/fixtures/sites/bosch-home.ua/`: картки WAN28263UA (знята модель: 4 рядки огляду + 30 рядків
специфікацій, EAN, рейтинг 4.6/9) і SMS4IKC62T (8 рядків огляду + 26 рядків, EAN, 6 ритейлерів без цін).

## Обмеження
- Характеристики — текстові рядки PIM, не нормалізовані ключі; числові значення треба розбирати з тексту
  («84.8 см x 59.8 см»). Стабільні структуровані поля — лише «Технічний огляд».
- Тексти відгуків недоступні без GraphQL (закритий robots.txt); є тільки рейтинг і кількість.
- Немає цін (сайт — вітрина без магазину).
- Старий домен `bosch-home.com.ua` у реєстрі не описаний: URL з ним (із SERP) не зіставляться з цим
  конфігом, поки їх не нормалізувати (див. звіт).
