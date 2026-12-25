# 💎 Crystal Map — Telegram-бот-игра

Бот для @CrystalMapbot: копаешь кристаллы в локациях, продаёшь за монеты, улучшаешь кирку и заряд, собираешь ежедневный бонус, соревнуешься в топе.

## Файлы

| Файл | Что это |
|---|---|
| `bot.py` | Telegram-бот (aiogram 3): меню, кнопки, webhook для Render и polling для локального запуска; раздаёт Mini App и API |
| `game.py` | Игровая логика и JSON-хранилище игроков |
| `webapp/index.html` | Mini App (веб-приложение внутри Telegram): меню с окошками, модальные окна, шапка с прогрессом |
| `render.yaml` | Blueprint для Render (сервис, сборка, запуск, health-check) |
| `requirements.txt` | Зависимости: aiogram, aiohttp |
| `test_game.py` | Быстрые проверки логики: `python test_game.py` |
| `test_webapp.py` | Проверки подписи initData и API: `python test_webapp.py` |
| `.gitignore` | Исключает `data/`, `__pycache__`, `.env` |

## Как задеплоить на Render (без токенов, всё в браузере)

Render деплоит код только из Git-репозитория, поэтому сначала загрузи файлы на GitHub:

1. Зайди на https://github.com/new
2. Repository name: `crystal-map-bot`, выбери **Public**, нажми **Create repository**.
3. На странице репозитория: **Add file → Upload files**.
4. Перетащи туда файлы из папки `crystal-map-bot`: `bot.py`, `game.py`, `requirements.txt`, `render.yaml`, `.gitignore`, а также **папку `webapp`** целиком (внутри `webapp/index.html`) → **Commit changes**.

Дальше на Render (https://dashboard.render.com):

**Вариант А — Blueprint (проще):**
1. **New + → Blueprint**.
2. Подключи репозиторий `crystal-map-bot` (Render попросит доступ к GitHub — разреши).
3. Render сам прочитает `render.yaml` и попросит ввести `BOT_TOKEN` — вставь токен от @BotFather.
4. **Apply** → жди статус **Live** (2–3 минуты).

**Вариант Б — вручную Web Service:**
1. **New + → Web Service → Public Git repository** → вставь `https://github.com/CrunchyPersik1/crystal-map-bot` → **Connect**.
2. Name: `crystal-map-bot`; Runtime: **Python**; Region: Frankfurt; Instance Type: **Free**.
3. Build Command: `pip install -r requirements.txt`
4. Start Command: `python bot.py`
5. Health Check Path: `/health`
6. Environment Variables: `BOT_TOKEN` = токен бота.
7. **Create Web Service**.

После деплоя бот сам установит вебхук на `https://crystal-map-bot.onrender.com/webhook` (Render передаёт адрес в переменной `RENDER_EXTERNAL_URL`). Открой в Telegram @CrystalMapbot и напиши `/start`.

## Mini App (веб-приложение внутри Telegram)

- Открывается по адресу `https://<сервис>.onrender.com/app` (переменная `RENDER_EXTERNAL_URL` + `/app`).
- В боте: кнопка **🌐 Открыть приложение** в меню и кнопка **Меню** слева от поля ввода (устанавливается при старте через `set_chat_menu_button`).
- Экран: шапка с аватаром, именем, уровнем, монетами, полосами опыта и энергии + сетка из 8 «окошек»: Профиль, Карта, Инвентарь, Магазин, Бонус, Топ, Квесты, Настройки.
- Каждое окошко открывает модальное окно с описанием и списком того, что появится там в будущем (бейдж «скоро»). Окно «Профиль» уже показывает живые данные игрока.
- Кнопка «Назад» Telegram закрывает окно; есть вибрация (HapticFeedback), анимации, тёмная тема.
- API: `GET /api/me` — возвращает данные игрока; требует заголовок `X-Telegram-Init-Data` с подписанным initData (проверка HMAC-SHA256 по токену бота, срок жизни 24 ч). Без подписи — 401.
- **Как добавить новое окошко:** в `webapp/index.html` допиши объект в массив `SECTIONS` (id, emoji, title, sub, g — цвета градиента, desc, features — список будущих фич). Сетка и модальные окна построятся сами.
- **Как подключить фичу к окну:** в `SECTIONS` поставь `live: true` и добавь свой блок в `openModal()`; данные бери из `/api/me` или новых эндпоинтов в `bot.py` (пример — `api_me`).
- Вне Telegram (если открыть `index.html` напрямую в браузере) показываются демо-данные — удобно для предпросмотра.

## Переменные окружения

| Переменная | Обязательна | Описание |
|---|---|---|
| `BOT_TOKEN` | да | Токен бота от @BotFather |
| `APP_URL` | нет | Свой адрес Mini App (по умолчанию `RENDER_EXTERNAL_URL/app`) |
| `WEBHOOK_BASE_URL` | нет | Свой домен вместо `RENDER_EXTERNAL_URL` |
| `WEBHOOK_SECRET` | нет | Секрет для заголовка Telegram; если не задан — генерируется при старте |
| `DATA_FILE` | нет | Путь к JSON с игроками (по умолчанию `data/players.json`) |
| `PORT` | нет | Порт HTTP-сервера (Render задаёт сам) |

## Локальный запуск

```bash
pip install -r requirements.txt
# Windows PowerShell: $env:BOT_TOKEN="токен"
export BOT_TOKEN="токен"
python bot.py        # без RENDER_EXTERNAL_URL запустится polling
```

## Важно про бесплатный план Render

- Free Web Service засыпает после ~15 минут без HTTP-запросов. Первое сообщение боту после сна обрабатывается с задержкой 30–60 секунд (сервис просыпается), дальше всё быстро.
- Файловая система на Render временная: `data/players.json` сбрасывается при каждом редеплое и перезапуске сервиса. Для постоянного хранения прогресса позже можно подключить Render Postgres (переменная `DATABASE_URL`) — скажи, и я добавлю.

## Команды бота

- `/start` — меню и начало игры
- `/help` — правила

## Игровые механики

- 6 локаций (открываются с уровнем), 6 редкостей кристаллов (Кварц → Кристалл Бездны).
- Энергия: 20 на старте, +1 каждые 45 секунд, максимум растёт с улучшением «Заряд».
- Кирка повышает шанс редких кристаллов (+15% к весам за уровень) и шанс двойной жилы.
- Кристаллы копятся в инвентаре, продаются за монеты; монеты тратятся на улучшения.
- Ежедневный бонус раз в 24 часа: монеты + полная энергия.
- Топ игроков по суммарной ценности добытых кристаллов.
