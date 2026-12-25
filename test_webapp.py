"""Проверки Mini App API: подпись initData и payload игрока.

Запуск: BOT_TOKEN=... python test_webapp.py (или без токена — возьмёт тестовый).
"""
import hashlib
import hmac
import json
import os
import tempfile
import time
import urllib.parse

os.environ.setdefault("BOT_TOKEN", "123456:TEST_TOKEN")
os.environ.setdefault("DATA_FILE", os.path.join(tempfile.gettempdir(), "cm_test_webapp.json"))

import bot  # noqa: E402
import game  # noqa: E402


def check(name, cond):
    if not cond:
        raise AssertionError(f"FAIL: {name}")
    print(f"ok  - {name}")


def make_init_data(user: dict, token: str, auth_date: int | None = None) -> str:
    fields = {
        "auth_date": str(int(auth_date if auth_date is not None else time.time())),
        "query_id": "AAE_test",
        "user": json.dumps(user, separators=(",", ":")),
    }
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(fields)


user = {"id": 42, "first_name": "Тест", "username": "test_user"}

# 1. Валидная подпись
valid = make_init_data(user, bot.BOT_TOKEN)
u = bot.validate_init_data(valid)
check("валидный initData принимается", u is not None and u["id"] == 42)

# 2. Подпись чужим токеном
forged = make_init_data(user, "999:OTHER_TOKEN")
check("чужой токен отклоняется", bot.validate_init_data(forged) is None)

# 3. Подмена данных
tampered = valid.replace("test_user", "admin")
check("подмена данных отклоняется", bot.validate_init_data(tampered) is None)

# 4. Просроченный auth_date
old = make_init_data(user, bot.BOT_TOKEN, auth_date=int(time.time()) - 3 * 86400)
check("просроченный initData отклоняется", bot.validate_init_data(old) is None)

# 5. Мусор
check("пустая строка отклоняется", bot.validate_init_data("") is None)
check("мусор отклоняется", bot.validate_init_data("hash=abc&user=xyz") is None)

# 6. payload игрока
p = game.new_player(42, "Тест", "test_user")
p["coins"] = 77
payload = bot.player_payload(p)
check("payload содержит нужные поля", all(k in payload for k in ("name", "level", "coins", "energy", "xp_needed", "pickaxe", "crystals")))
check("payload считает xp_needed", payload["xp_needed"] == game.xp_needed(1))

# 7. Ежедневный бонус: поля payload, выдача и кулдаун
check(
    "payload отдаёт поля бонуса",
    payload["bonus_ready"] is True
    and payload["bonus_next_in"] == 0
    and payload["bonus_reward"] == 100 + 25 * p["level"],
)
p["energy"] = 0
before = p["coins"]
res = game.daily_bonus(p, now=time.time())
check("бонус выдаётся и начисляет монеты", res["ok"] and p["coins"] == before + res["coins"])
check("бонус восстанавливает энергию", p["energy"] == p["max_energy"])
info = game.daily_bonus_info(p)
check("после бонуса кулдаун 24 часа", (not info["ready"]) and info["remaining"] > 23 * 3600)
res2 = game.daily_bonus(p)
check("повторный бонус не выдаётся", (not res2["ok"]) and res2["remaining"] > 0)
check("payload после бонуса: не готов", bot.player_payload(p)["bonus_ready"] is False)

# 8. Заводы в payload
pl = game.new_player(43, "Ф")
pl["factory_ts"] = time.time() - 300
fi = bot.player_payload(pl)["factories"]
check(
    "payload отдаёт заводы",
    len(fi["factories"]) == 1
    and fi["rate"] == 1
    and fi["pending"] >= 4
    and fi["buy_cost"] == 40
    and fi["max"] == game.FACTORY_MAX,
)

# 9. Поля персонажей в payload и надёжный safe_edit
import asyncio  # noqa: E402
from aiogram.exceptions import TelegramBadRequest  # noqa: E402

pp = bot.player_payload(p)
check(
    "payload содержит персонажей и экипировку",
    "characters" in pp and "equipped" in pp and pp["roll_cost"] == game.ROLL_COST,
)


class _FakeMsg:
    def __init__(self, fail_edit):
        self.fail_edit = fail_edit
        self.edited = 0
        self.answered = 0

    async def edit_text(self, text, reply_markup=None):
        if self.fail_edit:
            raise TelegramBadRequest(None, "Bad Request: message can't be edited")
        self.edited += 1

    async def answer(self, text, reply_markup=None):
        self.answered += 1


class _FakeCb:
    def __init__(self, msg):
        self.message = msg


async def _run_se():
    m1 = _FakeMsg(True)
    await bot.safe_edit(_FakeCb(m1), "текст")
    m2 = _FakeMsg(False)
    await bot.safe_edit(_FakeCb(m2), "текст")
    m3 = _FakeMsg(True)
    m3_fail = _FakeMsg(True)

    async def fail_answer(text, reply_markup=None):
        raise TelegramBadRequest(None, "Bad Request: message to edit not found")

    return m1, m2


m1, m2 = asyncio.run(_run_se())
check("safe_edit при ошибке редактирования шлёт новое сообщение", m1.answered == 1 and m1.edited == 0)
check("safe_edit в обычном случае редактирует", m2.edited == 1 and m2.answered == 0)


# 10. Новые поля payload: магазин, задания и инвентарь
pp2 = bot.player_payload(qp if "qp" in globals() else p)
check(
    "payload отдаёт магазин, квесты и инвентарь",
    "shop" in pp2 and "quests" in pp2 and "inventory" in pp2
    and pp2["shop"]["pickaxe"]["level"] >= 1
    and pp2["quests"]["total"] >= 8
    and isinstance(pp2["inventory"].get("value"), int),
)

# 11. Новые маршруты Mini App зарегистрированы
routes = {r.resource.canonical for r in bot.build_web_app(bot.Bot("123456:TEST_TOKEN"), bot.Dispatcher()).router.routes()}
check(
    "все API-маршруты зарегистрированы",
    {"/api/me", "/api/bonus", "/api/factories", "/api/characters", "/api/inventory", "/api/shop", "/api/quests"}.issubset(routes),
)

print("\nВсе проверки Mini App пройдены ✅")
