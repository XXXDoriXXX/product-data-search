# Робота з проєктом на іншому комп'ютері

Документ для Claude і для власника. Стан на 24.12.2026. Паролів і ключів тут немає навмисно.

## Що це

Сервіс SEARCH (`product-data-search`) шукає характеристики, ціни, наявність і відгуки на товари в українських
магазинах. Ним користуються інші сервіси власника й агенти: модуль цін (великий пакет приблизно з 240 товарів
кожні 2 години), CRM, Kivano. Збій тут зупиняє їх, тому стабільність важливіша за нові функції.

- Код: приватний репозиторій `XXXDoriXXX/product-data-search`, робоча гілка `feature/price-monitoring`.
- Публічна адреса: https://search.dehimik.org, перевірка без ключа: `/healthz` і `/healthz/services`.
- Сервер: `dori@sshdori.dehimik.org`, папка `~/pds`, Docker Compose, порт 8793 за Cloudflare Tunnel.
- Правила коду: `CLAUDE.MD`. Стан робіт: `PROGRESS.md`. Рішення: `docs/adr/`. API і налаштування: `README.md`.

**Увага.** На сервері працює коміт `686a141`. Перш ніж щось викладати, переконайтеся, що він є у вашій копії:

```bash
git merge-base --is-ancestor 686a141 HEAD && echo "можна працювати" || echo "код старіший за сервер, не викладати"
```

Гілка `main` на GitHub старіша за сервер на 19 комітів. Викладення з неї поверне сервер на стару версію.

## 1. Підготовка комп'ютера

Команди для macOS або Linux; на Windows використовуйте WSL. Потрібні Git, GitHub CLI (`gh`), Docker, `uv`,
`cloudflared` і Claude Code.

```bash
gh auth login
gh repo clone XXXDoriXXX/product-data-search SEARCH && cd SEARCH
git switch feature/price-monitoring
cp .env.example .env
PLAYWRIGHT_SKIP_BROWSER_GC=1 make install
```

`PLAYWRIGHT_SKIP_BROWSER_GC=1` не дає встановленню видалити браузери Playwright інших проєктів. Без `make install`
падають 4 тести браузера. Для локальної роботи ключі не потрібні, `.env` із прикладу достатньо.

## 2. Запуск і тести

```bash
make up
curl -s localhost:8000/healthz
```

```bash
docker compose up -d --wait postgres
docker compose exec -T postgres createdb -U pds pds_test
make test
make lint
make down
```

`createdb` потрібна лише якщо бази `pds_test` ще немає; помилка `already exists` не страшна. Очікувано: 635 тестів
пройшли, 3 пропущено, `ruff` і `mypy` без помилок. `make down` не видаляє дані.

## 3. Доступ до сервера

Прямого SSH-порту немає, вхід лише через `cloudflared`. Кожному комп'ютеру потрібен свій ключ: не копіюйте ключ із
Mac. На новому комп'ютері створіть ключ із паролем:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/pds_work -C "work-laptop"
cat ~/.ssh/pds_work.pub
```

Виведений рядок `ssh-ed25519 …` не секретний. Перенесіть його на домашній Mac і там додайте на сервер, підставивши
свій рядок:

```bash
echo 'ssh-ed25519 … work-laptop' | ssh -o ProxyCommand="cloudflared access ssh --hostname %h" dori@sshdori.dehimik.org 'cat >> ~/.ssh/authorized_keys'
```

На новому комп'ютері додайте в `~/.ssh/config`:

```
Host pds
  HostName sshdori.dehimik.org
  User dori
  IdentityFile ~/.ssh/pds_work
  ProxyCommand cloudflared access ssh --hostname %h
  ConnectTimeout 25
```

```bash
ssh pds 'docker ps --format "{{.Names}} {{.Status}}" | grep pds'
```

Відбиток сервера під час першого входу: `SHA256:cCZhsklG0/mTWZgYEciqDb8h1T2DaPo+vxew0DVL0/w` (ED25519). Якщо комп'ютер загублено або
більше не потрібен, видаліть рядок `work-laptop` із `~/.ssh/authorized_keys` на сервері. `sudo` недоступний.

### Секрети

| Що | Де лежить | Коли потрібно |
|---|---|---|
| `API_KEYS`, ключі клієнтів сервісу | `~/pds/.env` на сервері | лише щоб підключити нового клієнта |
| SSH-ключ | свій на кожному комп'ютері | доступ до сервера |
| Вхід у GitHub | `gh auth login` | код |

Не копіюйте `.env` сервера на інший комп'ютер, не вставляйте ключі в чат і не комітьте їх.

## 4. Викладання

Лише після «так» власника. Спершу тести, коміт і чисте `git status`. Простій близько 20 секунд.

**Архів і копія на сервер:**

```bash
git archive --format=tar.gz -o /tmp/pds-new.tgz HEAD
scp /tmp/pds-new.tgz pds:/tmp/
ssh pds
```

Далі команди виконуються на сервері. Вставляйте їх блоками.

**Резервна копія.** `STAMP` має бути новим щоразу, запишіть його:

```bash
STAMP=$(date +%Y%m%d-%H%M); echo $STAMP
cd /mnt/data/backups/pds; umask 077
tar czf source-before-$STAMP.tgz -C ~ --exclude=pds/docker/searxng pds
docker tag pds-app:latest pds-app:before-$STAMP
docker exec pds-postgres-1 pg_dump -U pds -d pds -Fc --exclude-table-data=batch_items --exclude-table-data=api_calls > db-before-$STAMP.dump
ls -la *$STAMP*
```

**Збірка поруч із робочою версією.** `umask 022` обов'язковий, інакше контейнер не прочитає файли:

```bash
umask 022
rm -rf ~/pds-next; mkdir ~/pds-next; tar xzf /tmp/pds-new.tgz -C ~/pds-next
cd ~/pds-next && docker build -t pds-app:next .
docker run --rm --network none pds-app:next python -c "import pds.api.main, pds.fetch.worker, pds.places.map_import; print('ok')"
```

Процесор сервера не має AVX2. Остання команда має надрукувати `ok`: код виходу 132 означає, що якась бібліотека
цього процесора не підтримує (так було з `duckdb` 2.x, тому версія обмежена).

Якщо збірка падає з `rate limit exceeded` від `api.github.com`, зачекайте до години й повторіть: сервер вичерпав ліміт GitHub.

Повна збірка займає до 8 ГБ диска й перезбирає все, коли змінився `README.md` чи `uv.lock`. Перед нею перевірте
`df -h /`; після невдалої збірки приберіть її образ (`docker rmi pds-app:next`).

**Чи немає пакета в роботі.** Перемикати можна, лише коли відповідь `0`:

```bash
docker exec pds-postgres-1 psql -U pds -d pds -At -c "select count(*) from batch_items where status in ('pending','running')"
```

**Перемикання:**

```bash
tar xzf /tmp/pds-new.tgz -C ~/pds --exclude="docker/searxng*"
cd ~/pds; docker tag pds-app:next pds-app:latest
C="docker compose -f docker-compose.yml -f deploy/docker-compose.server.yml"
$C run --rm --no-deps -T migrate </dev/null
$C up -d --no-deps --no-build api worker sitemaps places-map
```

Перше завантаження карти (`places-map`) триває на сервері близько 45 хвилин і потребує близько 5 ГБ вільного диска; доти `/v1/places` питає публічний Overpass. Стан:
`docker logs pds-places-map-1`, має бути `places_map_updated` для UA і PL.

Не робіть `up -d --build` для всього стека: він може перезапустити базу й Redis. `</dev/null` потрібен, бо без нього
`migrate` з'їдає решту вставлених команд.

## 5. Перевірка після викладання

```bash
curl -s https://search.dehimik.org/healthz
curl -s https://search.dehimik.org/healthz/services
ssh pds 'docker logs --since 10m pds-api-1 2>&1 | grep -E "error|Traceback" | tail'
```

У `/healthz/services` мають бути `silent: 0` і `failing: 0`. Потім через MCP або API перевірте `find_offers`,
`search_listings` і `fetch_page`, а згодом чи завершився наступний великий пакет модуля цін: 0 помилок, до 50 хвилин.
Подробиці по кожному сервісу: `/admin/clients` (потрібен ключ).

## 6. Відкат

Підставте `STAMP` потрібної копії. Попередня версія (`35e67de`) має `20261224-2010`, версія до пошуку місць `20261226-1735`, версія до моніторингу цін `20261224b`.

```bash
STAMP=20261224-2010
cd ~/pds && docker tag pds-app:before-$STAMP pds-app:latest
tar xzf /mnt/data/backups/pds/source-before-$STAMP.tgz -C ~
docker compose -f docker-compose.yml -f deploy/docker-compose.server.yml up -d --no-deps --no-build api worker sitemaps
```

Базу не чіпайте: міграція `a1d2e3f4b5c6` лише додала таблиці, стара версія їх не бачить. Дамп бази потрібен тільки при
втраті даних і не містить історії пакетів та викликів. Повний відкат на сервері ще не проводили.

Ключ стороннього сервісу додає власник сам, значення вводиться приховано:
`ssh -t pds 'bash ~/pds/deploy/set_key.sh BRIGHTDATA_API_KEY'`. Скрипт перезапускає лише API.

## 7. Чого не можна ламати

- **Старі клієнти.** Поля й формат відповідей API не змінюються, нове лише додається. Це стереже `tests/contract`: якщо
  він падає, виправляйте код, а не знімок. Нова поведінка вмикається окремим параметром, як `more_shops=true`.
- **Дані.** Видалення старих результатів пакетів не погоджене, такого коду немає. Дані й резервні копії на сервері не
  видаляти без згоди. Ніколи `docker system prune` чи `docker volume prune`.
- **Сусіди.** На сервері працюють інші проєкти (CRM, Kivano, mova, money та інші). Чіпати лише контейнери `pds-*`.
- **`.env` і `docker/searxng` на сервері** не перезаписувати.
- **Перевірки на бота** Claude не обходить. Для закритих сайтів: офіційний доступ або файл із цінами.

## 8. Чого на іншому комп'ютері не буде

- Скіла `my-server`, особистих правил `~/.claude/CLAUDE.md` і пам'яті Claude з Mac. Потрібне для SEARCH є тут.
- Локальної бази й незакоміченого файлу `AGENTS.md` (він однаковий із `CLAUDE.MD`).
- Доступу до сервера, доки не додано новий ключ.

## 9. Що відкрито

- Чи відкидає модуль цін старі ціни: 24.12 у великому пакеті 69% цін були старші за 2 тижні. Дата є в `checked_at`.
- Hotline відмовляє серверу. Чернетка листа про офіційний доступ готова.
- Моніторинг цін не перевірений на тисячах товарів.
- Чи вважати планові перевірки цін запитами користувача щодо `robots.txt`: питання в ADR 0009.
- Сповіщень у Telegram не робимо, так вирішив власник.
