"""Crystal Map — Telegram-бот-игра (aiogram 3, webhook для Render / polling локально)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
import urllib.parse

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

import game
from game import LOCATIONS, RARITIES, Store, get_location

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("crystal-map")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBHOOK_BASE = (os.getenv("WEBHOOK_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
WEBHOOK_PATH = "/webhook"
PORT = int(os.getenv("PORT", "8080"))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET") or secrets.token_urlsafe(32)
SKIP_WEBHOOK_SET = os.getenv("SKIP_WEBHOOK_SET") == "1"
ALLOWED_UPDATES = ["message", "callback_query"]

# Mini App (веб-приложение внутри Telegram)
WEBAPP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webapp")
APP_URL = (os.getenv("APP_URL") or (f"{WEBHOOK_BASE}/app" if WEBHOOK_BASE else "")).rstrip("/")

store = Store()
router = Router()


# ---------- вспомогательные функции ----------

def esc(text: str) -> str:
    return html.escape(text or "")


def fmt_time(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} ч {m} мин"
    if m:
        return f"{m} мин {s} с"
    return f"{s} с"


def get_player(user) -> dict:
    return store.get(user.id, user.first_name, user.username)


async def safe_edit(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
    """Редактирует сообщение, а если его нельзя изменить (старое, удалено) — шлёт новое."""
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as e:
        msg = str(e).lower()
        if "message is not modified" in msg:
            return
        log.info("safe_edit: edit не удался (%s), отправляю новое сообщение", e)
        await cb.message.answer(text, reply_markup=kb)
    except TelegramAPIError as e:
        log.warning("safe_edit: Telegram API ошибка (%s), пробую отправить новое", e)
        try:
            await cb.message.answer(text, reply_markup=kb)
        except TelegramAPIError:
            log.exception("safe_edit: не смог даже отправить новое сообщение")
    except Exception:  # noqa: BLE001 — неожиданная ошибка не должна ронять обработчик
        log.exception("safe_edit: непредвиденная ошибка при редактировании")
        try:
            chat = getattr(cb.message, "chat", None)
            if chat is not None and cb.bot is not None:
                await cb.bot.send_message(chat.id, text, reply_markup=kb)
        except Exception:  # noqa: BLE001
            log.exception("safe_edit: не удалось отправить новое сообщение")


# ---------- клавиатуры и тексты ----------

def menu_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if APP_URL:
        rows.append([InlineKeyboardButton(text="🌐 Открыть приложение", web_app=WebAppInfo(url=APP_URL))])
    rows += [
        [
            InlineKeyboardButton(text="⛏ Шахта", callback_data="map:list"),
            InlineKeyboardButton(text="🎒 Инвентарь", callback_data="inv:view"),
        ],
        [
            InlineKeyboardButton(text="🛒 Улучшения", callback_data="shop:view"),
            InlineKeyboardButton(text="🏭 Заводы", callback_data="factory:view"),
        ],
        [InlineKeyboardButton(text="🎁 Бонус", callback_data="bonus:claim")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def menu_text(p: dict) -> str:
    need = game.xp_needed(p["level"])
    return (
        "💎 <b>Crystal Map</b>\n\n"
        f"👤 <b>{esc(p['name'])}</b> · 🏆 ур. {p['level']}\n"
        f"📈 Опыт: {p['xp']}/{need}\n"
        f"💰 Монеты: <b>{p['coins']}</b>\n"
        f"⚡ Энергия: {p['energy']}/{p['max_energy']}\n"
        f"⛏ Кирка: ур. {p['pickaxe']}\n"
        f"💎 Добыто: {p['mined']} кристаллов\n\n"
        "Выбери действие 👇"
    )


def map_text(p: dict) -> str:
    return (
        "⛏ <b>Шахта и локации</b>\n\n"
        "Выбирай локацию и копай. Чем глубже — тем больше опыта и выше шанс редких кристаллов.\n"
        f"⚡ Энергия: {p['energy']}/{p['max_energy']}"
    )


def map_kb(p: dict) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for loc in LOCATIONS:
        if p["level"] >= loc["level"]:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{loc['emoji']} {loc['name']} · {loc['cost']}⚡",
                        callback_data=f"loc:{loc['id']}",
                    )
                ]
            )
        else:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🔒 {loc['name']} (ур. {loc['level']})",
                        callback_data=f"lock:{loc['level']}",
                    )
                ]
            )
    rows.append([InlineKeyboardButton(text="⬅ В меню", callback_data="menu:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def loc_text(p: dict, loc: dict) -> str:
    idx = game.LOCATION_INDEX[loc["id"]]
    chances = game.rarity_chances(p["pickaxe"], idx)
    lines = [
        f"{loc['emoji']} <b>{loc['name']}</b>",
        "",
        f"⚡ Копание: {loc['cost']} энергии",
        f"📈 Опыт: ×{loc['xp_mult']}",
        f"🍀 Удача места: +{int(loc['luck'] * 100)}%",
        "",
        "Шансы кристаллов:",
    ]
    for r in RARITIES:
        lines.append(f"{r['emoji']} {r['name']} — {chances[r['id']] * 100:.1f}% · {r['sell']} 💰")
    return "\n".join(lines)


def loc_kb(loc: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"⛏ Копать ({loc['cost']}⚡)", callback_data=f"dig:{loc['id']}")],
            [
                InlineKeyboardButton(text="⬅ К шахте", callback_data="map:list"),
                InlineKeyboardButton(text="🏠 Меню", callback_data="menu:main"),
            ],
        ]
    )


def result_text(p: dict, loc: dict, res: dict) -> str:
    c = res["crystal"]
    lines = [f"⛏ <b>{loc['emoji']} {loc['name']}</b>", ""]
    if res["doubled"]:
        lines.append("✨ <b>Двойная жила!</b>")
    lines.append(f"Ты нашёл: {c['emoji']} <b>{c['name']}</b> ×{res['qty']}")
    lines.append(f"💰 Ценность: {res['value']} монет (продажа в инвентаре)")
    lines.append(f"📈 +{res['xp']} XP")
    if res["coins_bonus"]:
        lines.append(f"🪙 Нашёл монеты: +{res['coins_bonus']} 💰")
    if res["levels_gained"]:
        lines.append(f"🏆 <b>Новый уровень: {res['new_level']}!</b> Открыты новые локации и бонусы.")
    lines.append("")
    lines.append(f"⚡ Энергия: {res['energy']}/{p['max_energy']}")
    return "\n".join(lines)


def result_kb(loc: dict) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"⛏ Ещё раз ({loc['cost']}⚡)", callback_data=f"dig:{loc['id']}")],
            [
                InlineKeyboardButton(text="⬅ К шахте", callback_data="map:list"),
                InlineKeyboardButton(text="🎒 Инвентарь", callback_data="inv:view"),
            ],
            [InlineKeyboardButton(text="🏠 Меню", callback_data="menu:main")],
        ]
    )


def inv_screen(p: dict) -> tuple[str, InlineKeyboardMarkup]:
    lines = ["🎒 <b>Инвентарь</b>", ""]
    total, value = game.inventory_value(p)
    for r in RARITIES:
        c = p["crystals"].get(r["id"], 0)
        if c:
            lines.append(f"{r['emoji']} {r['name']} ×{c} — {c * r['sell']} 💰")
    if total == 0:
        lines.append("Пока пусто. Иди копать! ⛏")
    else:
        lines.append("")
        lines.append(f"💎 Всего: {total} шт. · {value} 💰")
    rows = []
    if total > 0:
        rows.append([InlineKeyboardButton(text=f"💰 Продать всё (+{value})", callback_data="inv:sell")])
    rows.append(
        [
            InlineKeyboardButton(text="⬅ В меню", callback_data="menu:main"),
            InlineKeyboardButton(text="🗺 К карте", callback_data="map:list"),
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def shop_screen(p: dict) -> tuple[str, InlineKeyboardMarkup]:
    pc = game.pickaxe_cost(p)
    ec = game.energy_cost(p)
    text = (
        "🛒 <b>Улучшения</b>\n\n"
        f"💰 Монеты: <b>{p['coins']}</b>\n\n"
        f"⛏ <b>Кирка ур. {p['pickaxe']}</b> → ур. {p['pickaxe'] + 1}\n"
        f"Шанс редких кристаллов +{int(game.PICKAXE_LUCK * 100)}% и шанс двойной жилы.\n"
        f"Цена: <b>{pc}</b> 💰\n\n"
        f"⚡ <b>Заряд ур. {p['energy_lvl']}</b> → ур. {p['energy_lvl'] + 1}\n"
        f"Максимум энергии: {p['max_energy']} → {p['max_energy'] + game.ENERGY_PER_UPGRADE}\n"
        f"Цена: <b>{ec}</b> 💰"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"⛏ Купить кирку ({pc} 💰)", callback_data="shop:pick")],
            [InlineKeyboardButton(text=f"⚡ Купить заряд ({ec} 💰)", callback_data="shop:energy")],
            [InlineKeyboardButton(text="⬅ В меню", callback_data="menu:main")],
        ]
    )
    return text, kb


def top_screen(p: dict) -> str:
    rows = game.leaderboard(store.players, 10)
    lines = ["🏆 <b>Топ игроков</b>", ""]
    medals = ["🥇", "🥈", "🥉"]
    for i, row in enumerate(rows, start=1):
        prefix = medals[i - 1] if i <= 3 else f"{i}."
        lines.append(
            f"{prefix} <b>{esc(row['name'])}</b> — ур. {row['level']} · {row['mined_value']} 💰 · {row['mined']} 💎"
        )
    my_rank = game.rank_of(store.players, p["id"])
    lines.append("")
    lines.append(f"Твоё место: <b>#{my_rank}</b> · {p['mined_value']} 💰")
    return "\n".join(lines)


# ---------- хендлеры ----------

@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    p = get_player(message.from_user)
    store.save_player(p)
    await message.answer(menu_text(p), reply_markup=menu_kb())


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "💎 <b>Crystal Map</b> — игра про добычу кристаллов.\n\n"
        "• ⛏ <b>Шахта</b> — выбирай локацию и копай (тратит энергию)\n"
        "• 🎒 <b>Инвентарь</b> — продавай кристаллы за монеты\n"
        "• 🛒 <b>Улучшения</b> — кирка (шанс редких) и заряд (макс. энергия)\n"
        "• 🎁 <b>Бонус</b> — раз в 24 часа монеты и полная энергия\n"
        "• 🏭 <b>Заводы</b> — пассивный доход и улучшения\n"
        "• 🌐 <b>Открыть приложение</b> — Mini App с меню и окошками (кнопка «Меню» слева от поля ввода)\n\n"
        "Энергия восстанавливается сама: +1 каждые 45 секунд.\n"
        "Команды: /start, /help"
    )


@router.message(F.text)
async def on_text(message: Message) -> None:
    p = get_player(message.from_user)
    await message.answer(
        "Я понимаю только кнопки 😉\n\n" + menu_text(p),
        reply_markup=menu_kb(),
    )


@router.callback_query(F.data == "menu:main")
async def cb_menu(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    await safe_edit(cb, menu_text(p), menu_kb())
    await cb.answer()


@router.callback_query(F.data == "map:list")
async def cb_map(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    await safe_edit(cb, map_text(p), map_kb(p))
    await cb.answer()


@router.callback_query(F.data.startswith("lock:"))
async def cb_lock(cb: CallbackQuery) -> None:
    level = cb.data.split(":", 1)[1]
    await cb.answer(f"🔒 Локация откроется на {level} уровне", show_alert=True)


@router.callback_query(F.data.startswith("loc:"))
async def cb_loc(cb: CallbackQuery) -> None:
    loc = get_location(cb.data.split(":", 1)[1])
    if loc is None:
        await cb.answer("Локация не найдена", show_alert=True)
        return
    p = get_player(cb.from_user)
    await safe_edit(cb, loc_text(p, loc), loc_kb(loc))
    await cb.answer()


@router.callback_query(F.data.startswith("dig:"))
async def cb_dig(cb: CallbackQuery) -> None:
    loc = get_location(cb.data.split(":", 1)[1])
    if loc is None:
        await cb.answer("Локация не найдена", show_alert=True)
        return
    p = get_player(cb.from_user)
    res = game.dig(p, loc["id"])

    if not res["ok"]:
        if res["reason"] == "energy":
            text = (
                "😴 <b>Энергия закончилась</b>\n\n"
                f"Следующая единица энергии через <b>{fmt_time(res['wait'])}</b>.\n"
                "Или загляни в улучшения / забери бонус.\n\n"
                f"⚡ Энергия: {p['energy']}/{p['max_energy']}"
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🛒 Улучшения", callback_data="shop:view")],
                    [InlineKeyboardButton(text="🎁 Бонус", callback_data="bonus:claim")],
                    [
                        InlineKeyboardButton(text="⬅ К шахте", callback_data="map:list"),
                        InlineKeyboardButton(text="🏠 Меню", callback_data="menu:main"),
                    ],
                ]
            )
            await safe_edit(cb, text, kb)
        await cb.answer(res["error"], show_alert=True)
        return

    store.save_player(p)
    await cb.answer("Есть! 💎")
    await safe_edit(cb, result_text(p, loc, res), result_kb(loc))


@router.callback_query(F.data == "inv:view")
async def cb_inv(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    text, kb = inv_screen(p)
    await safe_edit(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data == "inv:sell")
async def cb_sell(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    res = game.sell_all(p)
    if res["count"] == 0:
        await cb.answer("Инвентарь пуст", show_alert=True)
        return
    store.save_player(p)
    await cb.answer(f"Продано {res['count']} шт. за {res['coins']} 💰")
    await safe_edit(
        cb,
        f"💰 Продано <b>{res['count']}</b> кристаллов за <b>{res['coins']}</b> монет!\n\n" + menu_text(p),
        menu_kb(),
    )


@router.callback_query(F.data == "shop:view")
async def cb_shop(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    text, kb = shop_screen(p)
    await safe_edit(cb, text, kb)
    await cb.answer()


@router.callback_query(F.data == "shop:pick")
async def cb_buy_pick(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    res = game.buy_pickaxe(p)
    if not res["ok"]:
        await cb.answer(res["error"], show_alert=True)
        return
    store.save_player(p)
    await cb.answer(f"⛏ Кирка улучшена до ур. {res['level']}!")
    text, kb = shop_screen(p)
    await safe_edit(cb, f"✅ Кирка улучшена до ур. <b>{res['level']}</b>!\n\n" + text, kb)


@router.callback_query(F.data == "shop:energy")
async def cb_buy_energy(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    res = game.buy_energy(p)
    if not res["ok"]:
        await cb.answer(res["error"], show_alert=True)
        return
    store.save_player(p)
    await cb.answer(f"⚡ Заряд улучшен до ур. {res['level']}!")
    text, kb = shop_screen(p)
    await safe_edit(cb, f"✅ Заряд улучшен до ур. <b>{res['level']}</b>!\n\n" + text, kb)


@router.callback_query(F.data == "bonus:claim")
async def cb_bonus(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    res = game.daily_bonus(p)
    if not res["ok"]:
        await cb.answer(f"Бонус уже получен. Следующий через {fmt_time(res['remaining'])}", show_alert=True)
        return
    store.save_player(p)
    await cb.answer(f"🎁 +{res['coins']} монет!")
    await safe_edit(
        cb,
        f"🎁 <b>Ежедневный бонус</b>\n\n+{res['coins']} 💰\n⚡ Энергия полностью восстановлена!\n\n" + menu_text(p),
        menu_kb(),
    )


def factory_screen(p: dict) -> str:
    info = game.factories_info(p)
    q = game.quests_info(p)
    return (
        "🏭 <b>Заводы</b>\n\n"
        f"Заводов: <b>{len(info['factories'])}</b> / {info['max']}\n"
        f"Доход: <b>{info['rate']} монет/мин</b>\n"
        f"В копилке: <b>{int(info['pending'])}</b> монет\n"
        f"Новый завод: <b>{info['buy_cost']}</b> монет\n\n"
        f"📋 Задания: готово забрать <b>{q['ready']}</b> из {q['total']}\n\n"
        "Открой Mini App, чтобы улучшать заводы, собирать задания и смотреть визуалы 👇"
    )


def factory_kb(p: dict) -> InlineKeyboardMarkup:
    info = game.factories_info(p)
    rows = []
    if int(info["pending"]) > 0:
        rows.append([InlineKeyboardButton(text="💰 Собрать доход", callback_data="factory:collect")])
    if APP_URL:
        rows.append([InlineKeyboardButton(text="🌐 Открыть приложение", web_app=WebAppInfo(url=APP_URL))])
    rows.append([InlineKeyboardButton(text="⬅ В меню", callback_data="menu:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.in_({"factory:view", "top:view"}))
async def cb_factory(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    await safe_edit(cb, factory_screen(p), factory_kb(p))
    await cb.answer()


@router.callback_query(F.data == "factory:collect")
async def cb_factory_collect(cb: CallbackQuery) -> None:
    p = get_player(cb.from_user)
    res = game.factory_collect(p)
    if not res.get("ok"):
        await cb.answer("Копилка пуста — подожди минуту", show_alert=True)
        return
    store.save_player(p)
    await cb.answer(f"+{res['coins']} монет с заводов!")
    await safe_edit(cb, f"🏭 Собрано <b>{res['coins']}</b> монет!\n\n" + factory_screen(p), factory_kb(p))


@router.callback_query()
async def cb_unknown(cb: CallbackQuery) -> None:
    await cb.answer()


# ---------- Mini App: валидация initData и API ----------

def validate_init_data(init_data: str, max_age: int = 86400) -> dict | None:
    """Проверяет подпись Telegram WebApp initData. Возвращает объект user или None."""
    if not init_data:
        return None
    try:
        pairs = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    except ValueError:
        return None
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        return None
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        return None
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    if max_age and time.time() - auth_date > max_age:
        return None
    try:
        user = json.loads(pairs.get("user", "{}"))
    except json.JSONDecodeError:
        return None
    if not isinstance(user, dict) or "id" not in user:
        return None
    return user


def _snap_secret() -> bytes:
    return hashlib.sha256(("cm-snap-v1:" + BOT_TOKEN).encode("utf-8")).digest()


def player_payload(p: dict) -> dict:
    """Данные игрока для Mini App (/api/me)."""
    return {
        "id": p["id"],
        "name": p["name"],
        "level": p["level"],
        "xp": p["xp"],
        "xp_needed": game.xp_needed(p["level"]),
        "coins": p["coins"],
        "energy": p["energy"],
        "max_energy": p["max_energy"],
        "pickaxe": p["pickaxe"],
        "mined": p["mined"],
        "mined_value": p["mined_value"],
        "crystals": {k: v for k, v in p["crystals"].items() if v > 0},
        "energy_next_in": game.seconds_to_next_energy(p),
        "bonus_ready": (time.time() - p.get("last_bonus", 0.0)) >= game.DAILY_COOLDOWN,
        "bonus_next_in": game.daily_bonus_info(p)["remaining"],
        "bonus_reward": game.daily_bonus_info(p)["reward"],
        "factories": game.factories_info(p),
        "characters": game.owned_characters(p),
        "equipped": game.equipped_character(p),
        "roll_cost": game.ROLL_COST,
        "shop": game.shop_info(p),
        "quests": game.quests_info(p),
        "mine": game.mine_info(p),
        "sold_total": int(p.get("sold_total", 0)),
        "rolls_total": int(p.get("rolls_total", 0)),
        "collected_total": int(p.get("collected_total", 0)),
        "bonuses_total": int(p.get("bonuses_total", 0)),
        "created": p.get("created", 0),
        "last_bonus": p.get("last_bonus", 0),
        "snap": game.make_snapshot(p, _snap_secret()),
        "inventory": {
            "crystals": {k: int(v) for k, v in p["crystals"].items() if v > 0},
            "count": game.inventory_value(p)[0],
            "value": game.inventory_value(p)[1],
        },
    }


async def webapp_index(_: web.Request) -> web.FileResponse:
    return web.FileResponse(os.path.join(WEBAPP_DIR, "index.html"))


def _webapp_user(request: web.Request) -> dict | None:
    init_data = request.headers.get("X-Telegram-Init-Data") or request.query.get("init_data") or ""
    return validate_init_data(init_data)


async def api_me(request: web.Request) -> web.Response:
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    uid = int(user["id"])
    is_new = str(uid) not in store.players
    p = store.get(uid, user.get("first_name") or "Игрок", user.get("username"))
    data = player_payload(p)
    data["fresh"] = is_new
    return web.json_response(data)


async def api_bonus(request: web.Request) -> web.Response:
    """Забрать ежедневный бонус из Mini App."""
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    p = store.get(int(user["id"]), user.get("first_name") or "Игрок", user.get("username"))
    res = game.daily_bonus(p)
    if res["ok"]:
        store.save_player(p)
    info = game.daily_bonus_info(p)
    return web.json_response({
        "ok": bool(res["ok"]),
        "coins": int(res.get("coins", 0)),
        "remaining": info["remaining"],
        "player": player_payload(p),
    })


async def api_factories(request: web.Request) -> web.Response:
    """Заводы из Mini App: собрать доход, построить новый или улучшить."""
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — пустое/битое тело не должно ронять запрос
        body = {}
    if not isinstance(body, dict):
        body = {}
    action = str(body.get("action") or "")
    p = store.get(int(user["id"]), user.get("first_name") or "Игрок", user.get("username"))
    if action == "collect":
        res = game.factory_collect(p)
    elif action == "buy":
        res = game.factory_buy(p)
    elif action == "upgrade":
        try:
            idx = int(body.get("index", -1))
        except (TypeError, ValueError):
            idx = -1
        res = game.factory_upgrade(p, idx)
    else:
        res = {"ok": False, "error": "unknown_action"}
    if res.get("ok"):
        store.save_player(p)
    return web.json_response({
        "ok": bool(res.get("ok")),
        "error": res.get("error"),
        "result": res,
        "player": player_payload(p),
    })


async def api_characters(request: web.Request) -> web.Response:
    """Персонажи из Mini App: крутка (за монеты), экипировка и перенос старых."""
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    action = str(body.get("action") or "")
    p = store.get(int(user["id"]), user.get("first_name") or "Игрок", user.get("username"))
    if action == "roll":
        res = game.roll_character(p)
    elif action == "equip":
        res = game.equip_character(p, str(body.get("id") or ""))
    elif action == "import":
        res = game.import_characters(p, body.get("ids"))
    else:
        res = {"ok": False, "error": "unknown_action"}
    if res.get("ok"):
        store.save_player(p)
    return web.json_response({
        "ok": bool(res.get("ok")),
        "error": res.get("error"),
        "result": res,
        "player": player_payload(p),
    })


async def api_inventory(request: web.Request) -> web.Response:
    """Инвентарь из Mini App: продать все кристаллы."""
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    p = store.get(int(user["id"]), user.get("first_name") or "Игрок", user.get("username"))
    if str(body.get("action") or "") == "sell":
        res = game.sell_all(p)
        if res["count"] > 0:
            store.save_player(p)
        return web.json_response({"ok": True, "result": res, "player": player_payload(p)})
    return web.json_response({"ok": False, "error": "unknown_action", "player": player_payload(p)})


async def api_shop(request: web.Request) -> web.Response:
    """Магазин из Mini App: улучшить кирку или заряд энергии."""
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    action = str(body.get("action") or "")
    p = store.get(int(user["id"]), user.get("first_name") or "Игрок", user.get("username"))
    if action == "pickaxe":
        res = game.buy_pickaxe(p)
    elif action == "energy":
        res = game.buy_energy(p)
    else:
        res = {"ok": False, "error": "unknown_action"}
    if res.get("ok"):
        store.save_player(p)
    return web.json_response({
        "ok": bool(res.get("ok")),
        "error": res.get("error"),
        "result": res,
        "player": player_payload(p),
    })


async def api_quests(request: web.Request) -> web.Response:
    """Задания из Mini App: забрать награду."""
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    action = str(body.get("action") or "")
    p = store.get(int(user["id"]), user.get("first_name") or "Игрок", user.get("username"))
    if action == "claim":
        res = game.claim_quest(p, str(body.get("id") or ""))
    else:
        res = {"ok": False, "error": "unknown_action"}
    if res.get("ok"):
        store.save_player(p)
    return web.json_response({
        "ok": bool(res.get("ok")),
        "error": res.get("error"),
        "result": res,
        "player": player_payload(p),
    })


async def api_mine(request: web.Request) -> web.Response:
    """Шахта из Mini App: копнуть в выбранной локации."""
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    p = store.get(int(user["id"]), user.get("first_name") or "Игрок", user.get("username"))
    res = game.dig(p, str(body.get("loc") or "cave"))
    if res.get("ok"):
        store.save_player(p)
    return web.json_response({
        "ok": bool(res.get("ok")),
        "error": res.get("error"),
        "reason": res.get("reason"),
        "result": res,
        "player": player_payload(p),
    })


async def api_sync(request: web.Request) -> web.Response:
    """Восстановление снапшота прогресса после очистки диска Render (подпись HMAC от BOT_TOKEN)."""
    user = _webapp_user(request)
    if user is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    uid = int(user["id"])
    fields = game.verify_snapshot(body.get("snap"), _snap_secret())
    if fields is None or int(fields.get("id") or 0) != uid:
        return web.json_response({"ok": False, "error": "bad_snapshot", "player": player_payload(store.get(uid, user.get("first_name") or "Игрок", user.get("username")))})
    fresh = str(uid) not in store.players
    p = store.get(uid, user.get("first_name") or "Игрок", user.get("username"))
    try:
        created_diff = abs(float(p.get("created") or 0) - float(fields.get("created") or 0)) > 1.0
    except (TypeError, ValueError):
        created_diff = True
    force_flag = bool(body.get("force"))
    restored = False
    if fresh or created_diff or force_flag:
        last_bonus_srv = float(p.get("last_bonus") or 0.0)
        game.apply_snapshot(p, fields)
        # кулдаун бонуса не откатываем назад, если бонус уже забирали на сервере
        p["last_bonus"] = max(float(p.get("last_bonus") or 0.0), last_bonus_srv)
        restored = True
    # герои только добавляются — объединяем, чтобы не потерять выбитых ни при каких условиях
    snap_chars = fields.get("characters") if isinstance(fields.get("characters"), dict) else {}
    cur_chars = p.setdefault("characters", {})
    for cid, cnt in (snap_chars or {}).items():
        if cid in game.CHAR_IDS:
            try:
                n = int(cnt)
            except (TypeError, ValueError):
                continue
            if n > 0 and int(cur_chars.get(cid, 0) or 0) < n:
                cur_chars[cid] = n
                restored = True
    if restored and not game.equipped_character(p) and game.owned_characters(p):
        p["equipped"] = next(iter(game.owned_characters(p)))
    store.save_player(p)
    return web.json_response({"ok": True, "restored": restored, "player": player_payload(p)})


# ---------- запуск ----------

async def set_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="💎 Начать игру / меню"),
            BotCommand(command="help", description="❓ Как играть"),
        ]
    )


async def on_startup_webhook(bot: Bot) -> None:
    await set_commands(bot)
    if SKIP_WEBHOOK_SET:
        log.info("SKIP_WEBHOOK_SET=1 — вебхук не устанавливаю")
        return
    url = f"{WEBHOOK_BASE}{WEBHOOK_PATH}"
    await bot.delete_webhook(drop_pending_updates=True)
    await bot.set_webhook(url, secret_token=WEBHOOK_SECRET, allowed_updates=ALLOWED_UPDATES)
    log.info("Вебхук установлен: %s", url)
    if APP_URL:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="Меню", web_app=WebAppInfo(url=APP_URL))
            )
            log.info("Кнопка меню Mini App установлена: %s", APP_URL)
        except Exception as e:  # noqa: BLE001 — кнопка меню не должна ронять старт
            log.warning("Не удалось установить кнопку меню Mini App: %s", e)


async def health(_: web.Request) -> web.Response:
    return web.Response(text="ok")


def build_web_app(bot: Bot, dp: Dispatcher) -> web.Application:
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_get("/app", webapp_index)
    app.router.add_get("/app/", webapp_index)
    app.router.add_get("/api/me", api_me)
    app.router.add_post("/api/bonus", api_bonus)
    app.router.add_post("/api/factories", api_factories)
    app.router.add_post("/api/characters", api_characters)
    app.router.add_post("/api/inventory", api_inventory)
    app.router.add_post("/api/shop", api_shop)
    app.router.add_post("/api/quests", api_quests)
    app.router.add_post("/api/mine", api_mine)
    app.router.add_post("/api/sync", api_sync)
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=WEBHOOK_SECRET).register(
        app, path=WEBHOOK_PATH
    )
    setup_application(app, dp, bot=bot)
    return app


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задан — добавь переменную окружения BOT_TOKEN")
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)

    if WEBHOOK_BASE:
        dp.startup.register(on_startup_webhook)
        app = build_web_app(bot, dp)
        log.info("Старт в режиме webhook на порту %s (база: %s)", PORT, WEBHOOK_BASE)
        web.run_app(app, host="0.0.0.0", port=PORT, print=None)
    else:
        async def run_polling() -> None:
            await set_commands(bot)
            await bot.delete_webhook(drop_pending_updates=True)
            log.info("Старт в режиме polling")
            await dp.start_polling(bot, allowed_updates=ALLOWED_UPDATES)

        asyncio.run(run_polling())


if __name__ == "__main__":
    main()
