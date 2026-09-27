# gorenje.ua → ua.gorenje.com

Дата дослідження: 2026-09-28. Інструменти: curl_cffi (impersonate chrome), curl.

## Домен
- `https://gorenje.ua/` віддає прострочений сертифікат (`CN=gorenje.ua`, дійсний до 2025-08-07), тому curl_cffi і
  браузер з перевіркою сертифіката не відкривають його. Без перевірки сертифіката він відповідає
  `301 → https://ua.gorenje.com/`; `http://gorenje.ua/` редіректить на HTTPS-версію.
- `https://ua.gorenje.com/` — офіційний український сайт виробника (платформа Hisense Europe на SAP Commerce):
  повні технічні характеристики, EAN, EPREL, відгуки. Конфіг перенесено в `config/domains/ua.gorenje.com.yaml`
  (`source_type: manufacturer`, `brand: Gorenje`), `config/domains/gorenje.ua.yaml` видалено, `domain` адаптера —
  `ua.gorenje.com`. Документ лишається під іменем `gorenje.ua.md`, як вимагає специфікація.
- `gorenje.com.ua` — окремий інтернет-магазин (Webasyst Shop-Script, «офіційний сайт», артикул 736066 збігається
  з «Шифр приладу» на ua.gorenje.com) з ціною й наявністю, але зі скороченою таблицею характеристик (29 полів
  проти 67) і без EAN. Він не покривається цим адаптером; для пропозицій його варто додати окремим доменом
  (див. звіт). Його robots.txt забороняє `/search*`, `/kupity/`, `*/reviews/`; sitemap — `sitemap-shop.xml`.

## Що знайдено (ua.gorenje.com)
- Антибот-захисту немає, curl_cffi отримує 200. Картка — серверний HTML (~1.6 МБ).
- Картка: `/products/<розділ>/<категорія>/<КОД-МОДЕЛІ>/p/<18 цифр>`, наприклад
  `/products/cooling-and-freezing/freestanding-refrigerators/REFRIG-HZF3268SED-NRK6192AXL4-GOR/p/000000000000736066`.
- Характеристики — розділ «Tехнічні характеристики»: заголовки груп `h3.tech-specs-title` («Загальна інформація»,
  «Продуктивність», «Управління», «Характеристики», «Обладнання холодильної камери», «Обладнання морозильної
  камери», «Технічні характеристики»), за кожним — `.tech-specs` з пунктами `.tech-specs__item-label` /
  `.tech-specs__item-content`. Одиниці — у значенні («300 л», «1850 мм», «38 дБ(А)»). Кілька рядків значення
  розділені `<br>`. «EAN код», «Шифр приладу», «Номер EPREL» — теж у таблиці.
- JSON-LD `Product`: назва, бренд, `model`, `gtin13`, `aggregateRating` (4.87 / 145) і ~110 відгуків (`review` з
  текстом, оцінкою, датою; імена авторів адаптер не бере), `BreadcrumbList`. Ціни немає: сайт не продає онлайн.
- robots.txt (`User-agent: *`): заборонені `/*search?`, `/*?q`, `/cart`, `/checkout`, `/my-account`, `/storefinder`
  тощо. Пошук сайту (`/search?text=`) заборонений, картки дозволені.
- Sitemap: `https://ua.gorenje.com/sitemap.xml` → `sitemap?type=Product` (~1 575 карток, ~3 МБ), а також Homepage,
  Category, CategoryLanding, Content.

## Адаптер
- `extract`: групи й пункти `.tech-specs` (група = попередній `h3.tech-specs-title`; однакові назви в різних
  групах зберігаються окремо, наприклад «Рівень шуму: C» і «Рівень шуму: 38 дБ(А)»; рядки через `<br>` з'єднуються
  «, »). Екстрактор `adapter:gorenje:css`. `model_strings` — з JSON-LD, `gtins` — «EAN код» і JSON-LD з перевіркою
  контрольної цифри. Хлібні крихти без «Головна сторінка», «Продукти» і моделі. Рейтинг і відгуки — з JSON-LD.
- `search` не реалізовано: пошук заборонений robots.txt, `site_search: false`. Картки знаходить URL-індекс з
  `sitemap?type=Product` (фільтр `type=Product$`).

## Фетчер
- Стартовий рівень L1 (curl_cffi), `max_level: 2`, 0.5 rps.

## Фікстури
`tests/fixtures/sites/ua.gorenje.com/`: картка NRK6192AXL4 (67 характеристик, EAN 3838782417320, 145 оцінок).

## Обмеження
- Пропозицій немає (ціни є лише на `gorenje.com.ua`, який не покривається).
- Сторінка велика (~1.6 МБ), фікстура стиснута до ~150 КБ.
