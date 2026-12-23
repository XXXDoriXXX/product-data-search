# rozetka.com.ua

Дата дослідження: 2026-09-27. Інструмент: `scripts/research_site.py` (Patchright) + ручна перевірка ендпоінтів через curl_cffi.

## Що знайдено
- Headless Chromium (Patchright) отримує 403 зі сторінкою «Трохи зачекайте…» на пошуку й картці товару.
  curl_cffi з імперсонацією Chrome з українського IP отримує 200 і на HTML, і на JSON API.
- JSON API доступні без логіну:
  - пошук: `https://search.rozetka.com.ua/ua/search/api/v6/?front-type=xl&country=UA&lang=ua&text=<запит>` —
    повертає лише `id` товарів (`data.goods[].id`), без назв і цін;
  - картка: `https://product-api.rozetka.com.ua/v4/goods/get-main?...&goodsId=<id>` — назва, бренд, ціна,
    `sell_status`, `seller_id`, хлібні крихти, `href`;
  - характеристики: `https://product-api.rozetka.com.ua/v4/goods/get-characteristic?...&goodsId=<id>` —
    групи з опціями `title` / `values[].title`, одиниці вже в значенні («390 л», «203 см»);
  - відгуки: `https://product-api.rozetka.com.ua/v4/comments/get?...&goods=<id>&page=1&sort=date&limit=10`
    (`text`, `dignity`, `shortcomings`, `mark`, `created`; імена авторів `usertitle` не беремо).
- `id` товару є в URL картки: `/p<id>/`.
- Архівні товари (`sell_status: archive`) не з'являються в пошуку сайту, але картка й API працюють;
  їх знаходять через SearXNG або URL-індекс.

## Адаптер
- `product_request` замінює HTML-картку на `get-main` (JSON), `extract` додатково тягне характеристики
  і відгуки. Екстрактор: `adapter:rozetka:api`.
- Пошук: search API → до 20 `id` (за словами — до 40) → один запит `common-api.rozetka.com.ua/v1/api/product/details?ids=…`
  з назвами, цінами й наявністю; у пошуку моделі лишаються тільки ті, де назва містить модель.
- Пошук, що веде в категорію (напр. «iPhone 16»): якщо сторінка не має JSON-LD зі списком товарів, `id` беруться з
  посилань `/p<id>/` на ній.
- `sell_status`: `available`/`limited` → in_stock, `waiting_for_supply` → on_order, `archive`/`unavailable`/
  `out_of_stock` → out_of_stock. `seller_id == 5` — сама Rozetka, інакше продавець маркетплейсу.

## Фетчер
- Стартовий рівень: L1 (curl_cffi). L0 httpx отримує 403. Браузерні рівні отримують 403, тож ескалація
  на них для rozetka марна; `max_level` для API-запитів обмежено L1.
- Rate limit: 1 rps, burst 3 на хост (API-хости рахуються окремо від сайту); пошук робить 2 виклики.

## Фікстури
`tests/fixtures/sites/rozetka.com.ua/`: search, get-main, get-characteristic, comments для
Samsung RB38T600FSA/UA (id 330272713), search для SMS4HVI33E.

## Sitemap і robots.txt
- `robots.txt` сайту не містить `Sitemap:`; `/sitemap.xml` віддає 404, тож URL-індекс для Rozetka
  не будується, товари знаходить site-search і SearXNG.
- `robots.txt` сайту забороняє `*/search/` (HTML-сторінку пошуку). Адаптер її не відкриває: він
  використовує хост `search.rozetka.com.ua`, де `robots.txt` відсутній (404), з лімітом 1 rps.

## Обмеження
- Коментарі змішують відгуки й питання; питання без оцінки потрапляють як відгуки без `rating`.
