# beko.ua → www.beko.com/ua-uk

Дата дослідження: 2026-09-28. Інструменти: curl_cffi (impersonate chrome), curl, `scripts/research_site.py`
(Patchright).

## Домен
- `http://beko.ua/` → `301 https://www.beko.com/ua-uk`. HTTPS на `beko.ua` віддає сертифікат `CN=*.beko.com`
  (curl_cffi: «no alternative certificate subject name matches target hostname») і 404, тож робочий лише
  HTTP-редирект.
- Офіційний український каталог — розділ `/ua-uk/` глобального сайту Arçelik `www.beko.com` (Adobe AEM). Конфіг
  перенесено в `config/domains/beko.com.yaml` (`source_type: manufacturer`, `brand: Beko`, `path_prefix: /ua-uk/`,
  як у `lg.com` і `samsung.com`), `config/domains/beko.ua.yaml` видалено, `domain` адаптера — `beko.com`.
  Документ лишається під іменем `beko.ua.md`, як вимагає специфікація.

## Що знайдено
- Akamai перед сайтом: curl_cffi отримує 200 і на картках, і на пошуку; headless Patchright на сторінці
  пошуку отримав `403 Access Denied`.
- Картка: `/ua-uk/produkcia/<категорія>/<слаг-з-моделлю>`, наприклад
  `/ua-uk/produkcia/pralni-masini/freestanding-washing-machine-8-kg-1400-rpm-b5wfu58436w`. Серверний HTML (~840 КБ).
- Характеристики — блоки `.ContentToggle__root` із заголовком `.ContentToggle__title` («Основні характеристики»,
  «Програми», «Функції», «Технології», «Дизайн», «Продуктивність та споживання», «Розміри та вага», «Безпека») і
  рядками `.PropertyTable__row` (`.att_name` / `.att_value`). Значення-галочка — порожня клітинка з
  `aria-checked="true"`. «Основні характеристики» дублюють пункти інших груп.
- Модель («marketing code») і EAN — атрибути `data-marketing-code` і `data-ean` кнопки «Де придбати».
- JSON-LD `Product` (назва «B5WFU58436W: Пральна машинка, …», бренд `bekoglobal`) і `BreadcrumbList`
  («Ukrainian» → «Продукція» → розділ → категорія → підкатегорія → модель). Цін немає (лише «Де придбати»),
  відгуків на картці немає.
- Пошук: форма веде на `/ua-uk/Результати-пошуку?search=<запит>`; компактний фрагмент з тими самими картками
  віддає `GET /content/bekoglobal/ua/uk/ajax-container/jcr:content/root/responsivegrid/modalsearch.ajax.html?search=<запит>`
  (~3 КБ): посилання `a.link` з `.ProductCardSearch__model` (модель) і `.ProductCardSearch__desc` (назва).
  Пошук точний: на повну модель повертає одну картку, на відсутню — порожній фрагмент.
- robots.txt (`User-agent: *`): `Allow: /` і дозволи для всіх країнових розділів, заборонені лише `/ar-es`, `/ec-es`.
  Пошук дозволений.
- Sitemap: `https://www.beko.com/ua-uk/sitemap-index.xml` → `sitemap-products.xml` (~270 карток).

## Адаптер
- `extract`: пункти всіх блоків `.PropertyTable` (група = заголовок блоку; дублікат «назва+значення» лишається
  один, з групою останнього, конкретнішого блоку; галочка → «Так»). Екстрактор `adapter:beko:css`.
  `brand` = «Beko», `model_strings` з `data-marketing-code`, `gtins` з `data-ean` (перевірка контрольної цифри),
  хлібні крихти без «Ukrainian», «Продукція», моделі й повторів.
- `search`: фрагмент `modalsearch.ajax.html`, лишаються картки, у коді моделі яких є запитана модель.
  `site_search: true`.

## Фетчер
- Стартовий рівень L1 (curl_cffi), `max_level: 2`, 0.5 rps. Браузерний рівень на пошуку блокується Akamai.

## Фікстури
`tests/fixtures/sites/beko.com/`: картка B5WFU58436W (60 характеристик, EAN 8690842491160), фрагменти пошуку
B5WFU58436W (1 картка) і WUE6512XAW (порожньо).

## Обмеження
- Beko WUE6512XAW на сайті відсутня (немає ні в sitemap, ні в пошуку); замість неї взято B5WFU58436W.
- Пропозицій і відгуків немає.
- Частина назв характеристик на сайті англійською або з технічними номерами («Sub-Function 6», «Програма -13») —
  зберігаються як є.
