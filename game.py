"""Игровая логика Crystal Map: чистая логика без Telegram + JSON-хранилище."""
from __future__ import annotations

import json
import os
import random
import time
import logging
from typing import Any

log = logging.getLogger("crystal-map.game")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.getenv("DATA_FILE") or os.path.join(BASE_DIR, "data", "players.json")

REGEN_SECONDS = 45          # 1 энергия каждые 45 секунд
BASE_MAX_ENERGY = 20
ENERGY_PER_UPGRADE = 5
DAILY_COOLDOWN = 24 * 3600
PICKAXE_LUCK = 0.15         # +15% к весам редких кристаллов за уровень кирки
LOCATION_LUCK_STEP = 0.06   # +6% удачи за каждый следующий уровень локации

RARITIES: list[dict[str, Any]] = [
    {"id": "quartz",   "name": "Кварц",           "emoji": "💠", "sell": 5,   "xp": 4,   "weight": 60.0, "tier": 0},
    {"id": "amethyst", "name": "Аметист",         "emoji": "🟣", "sell": 14,  "xp": 9,   "weight": 25.0, "tier": 1},
    {"id": "emerald",  "name": "Изумруд",         "emoji": "🟢", "sell": 35,  "xp": 18,  "weight": 10.0, "tier": 2},
    {"id": "ruby",     "name": "Рубин",           "emoji": "🔴", "sell": 80,  "xp": 40,  "weight": 4.0,  "tier": 3},
    {"id": "sapphire", "name": "Сапфир",          "emoji": "🔵", "sell": 180, "xp": 90,  "weight": 1.0,  "tier": 4},
    {"id": "void",     "name": "Кристалл Бездны", "emoji": "🌌", "sell": 500, "xp": 250, "weight": 0.2,  "tier": 5},
]
RARITY_BY_ID = {r["id"]: r for r in RARITIES}

LOCATIONS: list[dict[str, Any]] = [
    {"id": "cave",    "name": "Пещера",            "emoji": "🕳",  "level": 1,  "cost": 10, "xp_mult": 1.0,  "luck": 0.00},
    {"id": "mines",   "name": "Кристальные шахты", "emoji": "⛏",  "level": 2,  "cost": 12, "xp_mult": 1.25, "luck": 0.08},
    {"id": "peak",    "name": "Ледяной пик",       "emoji": "🏔",  "level": 4,  "cost": 15, "xp_mult": 1.6,  "luck": 0.18},
    {"id": "volcano", "name": "Вулкан",            "emoji": "🌋",  "level": 6,  "cost": 18, "xp_mult": 2.1,  "luck": 0.30},
    {"id": "temple",  "name": "Затерянный храм",   "emoji": "🏛",  "level": 9,  "cost": 22, "xp_mult": 2.8,  "luck": 0.45},
    {"id": "abyss",   "name": "Бездна",            "emoji": "🌌",  "level": 12, "cost": 28, "xp_mult": 3.8,  "luck": 0.65},
]
LOCATION_BY_ID = {loc["id"]: loc for loc in LOCATIONS}
LOCATION_INDEX = {loc["id"]: i for i, loc in enumerate(LOCATIONS)}


def get_location(loc_id: str) -> dict[str, Any] | None:
    return LOCATION_BY_ID.get(loc_id)


def xp_needed(level: int) -> int:
    return 50 + (level - 1) * 45


def pickaxe_cost(p: dict[str, Any]) -> int:
    return round(60 * (p["pickaxe"] ** 1.7))


def energy_cost(p: dict[str, Any]) -> int:
    return round(45 * (p["energy_lvl"] ** 1.6))


def new_player(uid: int, name: str, username: str | None = None) -> dict[str, Any]:
    now = time.time()
    return {
        "id": uid,
        "name": name or "Игрок",
        "username": username or "",
        "coins": 0,
        "xp": 0,
        "level": 1,
        "energy": BASE_MAX_ENERGY,
        "max_energy": BASE_MAX_ENERGY,
        "last_energy_ts": now,
        "pickaxe": 1,
        "energy_lvl": 1,
        "crystals": {},
        "mined": 0,
        "mined_value": 0,
        "last_bonus": 0.0,
        "characters": {},              # выбитые герои: id -> сколько штук
        "equipped": "",                # экипированный герой
        "factories": [{"level": 1}],   # стартовый завод: 1 монета в минуту
        "factory_ts": now,             # с какого момента копится копилка заводов
        "factory_bank": 0.0,           # уже накоплено (дробная часть при пересчёте)
        "sold_total": 0,               # всего монет от продажи кристаллов
        "rolls_total": 0,              # всего круток персонажей
        "collected_total": 0,          # всего монет собрано с заводов
        "bonuses_total": 0,            # всего получено бонусов
        "pickaxe_buys": 0,             # всего улучшений кирки
        "quests": {"claimed": []},     # выполненные задания
        "created": now,
    }


def apply_regen(p: dict[str, Any], now: float | None = None) -> int:
    """Начисляет восстановленную энергию. Возвращает, сколько добавилось."""
    now = time.time() if now is None else now
    if p["energy"] >= p["max_energy"]:
        p["last_energy_ts"] = now
        return 0
    gained = int((now - p["last_energy_ts"]) // REGEN_SECONDS)
    if gained <= 0:
        return 0
    new_energy = min(p["max_energy"], p["energy"] + gained)
    real_gained = new_energy - p["energy"]
    p["energy"] = new_energy
    p["last_energy_ts"] += gained * REGEN_SECONDS
    if p["energy"] >= p["max_energy"]:
        p["last_energy_ts"] = now
    return real_gained


def seconds_to_next_energy(p: dict[str, Any], now: float | None = None) -> int:
    if p["energy"] >= p["max_energy"]:
        return 0
    now = time.time() if now is None else now
    return max(1, int(REGEN_SECONDS - ((now - p["last_energy_ts"]) % REGEN_SECONDS)))


def rarity_chances(pickaxe: int, location_index: int) -> dict[str, float]:
    """Шансы выпадения кристаллов (сумма = 1)."""
    luck = 1.0 + PICKAXE_LUCK * (pickaxe - 1) + LOCATION_LUCK_STEP * location_index
    weights: dict[str, float] = {}
    for r in RARITIES:
        w = r["weight"] if r["tier"] == 0 else r["weight"] * (luck ** r["tier"])
        weights[r["id"]] = w
    total = sum(weights.values())
    return {k: v / total for k, v in weights.items()}


def _roll_crystal(pickaxe: int, location_index: int, rng: random.Random) -> dict[str, Any]:
    chances = rarity_chances(pickaxe, location_index)
    roll = rng.random()
    acc = 0.0
    for r in RARITIES:
        acc += chances[r["id"]]
        if roll <= acc:
            return r
    return RARITIES[0]


def dig(p: dict[str, Any], loc_id: str, rng: random.Random | None = None) -> dict[str, Any]:
    """Копнуть в локации. Меняет p на месте. Возвращает результат-словарь."""
    rng = rng or random
    loc = get_location(loc_id)
    if loc is None:
        return {"ok": False, "error": "Локация не найдена", "reason": "unknown"}
    apply_regen(p)
    if p["level"] < loc["level"]:
        return {"ok": False, "error": f"🔒 Локация откроется на {loc['level']} уровне", "reason": "locked"}
    if p["energy"] < loc["cost"]:
        wait = seconds_to_next_energy(p)
        return {
            "ok": False,
            "error": "😴 Энергия закончилась",
            "reason": "energy",
            "wait": wait,
        }

    p["energy"] -= loc["cost"]
    idx = LOCATION_INDEX[loc["id"]]

    crystal = _roll_crystal(p["pickaxe"], idx, rng)
    qty = 1
    double_chance = min(0.45, 0.12 + 0.04 * (p["pickaxe"] - 1))
    doubled = rng.random() < double_chance
    if doubled:
        qty = 2

    value = crystal["sell"] * qty
    xp_gain = round(crystal["xp"] * loc["xp_mult"]) * qty
    coins_bonus = 0
    if rng.random() < 0.12:
        coins_bonus = round((8 + 4 * idx) * (1 + 0.15 * (p["level"] - 1)))

    p["crystals"][crystal["id"]] = p["crystals"].get(crystal["id"], 0) + qty
    p["mined"] += qty
    p["mined_value"] += value
    p["coins"] += coins_bonus

    levels_gained = 0
    p["xp"] += xp_gain
    while p["xp"] >= xp_needed(p["level"]):
        p["xp"] -= xp_needed(p["level"])
        p["level"] += 1
        levels_gained += 1

    return {
        "ok": True,
        "location": loc,
        "crystal": crystal,
        "qty": qty,
        "value": value,
        "xp": xp_gain,
        "doubled": doubled,
        "coins_bonus": coins_bonus,
        "levels_gained": levels_gained,
        "new_level": p["level"],
        "energy": p["energy"],
    }


def sell_all(p: dict[str, Any]) -> dict[str, int]:
    """Продаёт все кристаллы из инвентаря."""
    count = 0
    coins = 0
    for cid, c in list(p["crystals"].items()):
        if c > 0 and cid in RARITY_BY_ID:
            count += c
            coins += c * RARITY_BY_ID[cid]["sell"]
    p["crystals"] = {}
    p["coins"] += coins
    p["sold_total"] = int(p.get("sold_total", 0)) + coins
    return {"count": count, "coins": coins}


def inventory_value(p: dict[str, Any]) -> tuple[int, int]:
    count = 0
    value = 0
    for cid, c in p["crystals"].items():
        if c > 0 and cid in RARITY_BY_ID:
            count += c
            value += c * RARITY_BY_ID[cid]["sell"]
    return count, value


def buy_pickaxe(p: dict[str, Any]) -> dict[str, Any]:
    cost = pickaxe_cost(p)
    if p["coins"] < cost:
        return {"ok": False, "error": f"Не хватает {cost - p['coins']} 💰", "cost": cost}
    p["coins"] -= cost
    p["pickaxe"] += 1
    p["pickaxe_buys"] = int(p.get("pickaxe_buys", 0)) + 1
    return {"ok": True, "level": p["pickaxe"], "cost": cost}


def buy_energy(p: dict[str, Any]) -> dict[str, Any]:
    cost = energy_cost(p)
    if p["coins"] < cost:
        return {"ok": False, "error": f"Не хватает {cost - p['coins']} 💰", "cost": cost}
    p["coins"] -= cost
    p["energy_lvl"] += 1
    p["max_energy"] += ENERGY_PER_UPGRADE
    p["energy"] = min(p["max_energy"], p["energy"] + ENERGY_PER_UPGRADE)
    return {"ok": True, "level": p["energy_lvl"], "max_energy": p["max_energy"], "cost": cost}


def daily_bonus_info(p: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """Состояние ежедневного бонуса: готовность, остаток кулдауна и размер награды."""
    now = time.time() if now is None else now
    elapsed = now - p.get("last_bonus", 0.0)
    remaining = max(0, int(DAILY_COOLDOWN - elapsed))
    return {
        "ready": remaining <= 0,
        "remaining": remaining,
        "reward": 100 + 25 * p["level"],
        "cooldown": DAILY_COOLDOWN,
    }


def daily_bonus(p: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    info = daily_bonus_info(p, now)
    if not info["ready"]:
        return {"ok": False, "remaining": info["remaining"]}
    reward = info["reward"]
    p["coins"] += reward
    p["energy"] = p["max_energy"]
    p["last_energy_ts"] = now
    p["last_bonus"] = now
    p["bonuses_total"] = int(p.get("bonuses_total", 0)) + 1
    return {"ok": True, "coins": reward}


# ---------- Персонажи: крутка и экипировка (на сервере) ----------
ROLL_COST = 25

CHAR_RARITIES: dict[str, dict[str, Any]] = {
    "rare":   {"label": "Редкий",       "weight": 65.5},
    "epic":   {"label": "Эпик",         "weight": 25.0},
    "mythic": {"label": "Мифик",        "weight": 7.0},
    "legend": {"label": "Легендарный",  "weight": 2.2},
    "divine": {"label": "Запредельный", "weight": 0.3},
}
CHAR_POOL: list[tuple[str, str]] = [
    ("archer", "rare"), ("doctor", "rare"), ("butcher", "rare"), ("geologist", "rare"),
    ("phantom", "epic"), ("pyromancer", "epic"), ("glitch", "epic"), ("alchemist", "epic"), ("shaman", "epic"),
    ("miner", "mythic"), ("lumberjack", "mythic"), ("golem", "mythic"),
    ("chessmaster", "legend"), ("dragon", "legend"), ("timekeeper", "legend"), ("magnate", "legend"),
    ("demiurge", "divine"),
]
CHAR_IDS = {cid for cid, _ in CHAR_POOL}


def char_chances() -> dict[str, float]:
    """Шанс выпадения каждого персонажа в процентах (сумма = 100)."""
    counts: dict[str, int] = {}
    for _, r in CHAR_POOL:
        counts[r] = counts.get(r, 0) + 1
    return {cid: CHAR_RARITIES[r]["weight"] / counts[r] for cid, r in CHAR_POOL}


def owned_characters(p: dict[str, Any]) -> dict[str, int]:
    """Чистый словарь выбитых героев id -> количество (только существующие id)."""
    out: dict[str, int] = {}
    for cid, cnt in (p.get("characters") or {}).items():
        try:
            n = int(cnt)
        except (TypeError, ValueError):
            continue
        if cid in CHAR_IDS and n > 0:
            out[cid] = n
    return out


def equipped_character(p: dict[str, Any]) -> str:
    eq = p.get("equipped") or ""
    return eq if eq in owned_characters(p) else ""


def roll_character(p: dict[str, Any], rng: Any = None) -> dict[str, Any]:
    """Крутка: списывает ROLL_COST монет, выбирает героя, сохраняет в коллекцию."""
    rng = rng or random
    if p["coins"] < ROLL_COST:
        return {"ok": False, "error": "not_enough", "cost": ROLL_COST}
    p["coins"] -= ROLL_COST
    chances = char_chances()
    r = rng.random() * 100.0
    acc = 0.0
    chosen = CHAR_POOL[-1][0]
    for cid, _ in CHAR_POOL:
        acc += chances[cid]
        if r <= acc:
            chosen = cid
            break
    chars = p.setdefault("characters", {})
    is_new = int(chars.get(chosen, 0) or 0) <= 0
    chars[chosen] = int(chars.get(chosen, 0) or 0) + 1
    if not equipped_character(p):
        p["equipped"] = chosen
    p["rolls_total"] = int(p.get("rolls_total", 0)) + 1
    return {"ok": True, "id": chosen, "is_new": is_new, "coins_spent": ROLL_COST}


def equip_character(p: dict[str, Any], char_id: str) -> dict[str, Any]:
    if char_id not in CHAR_IDS:
        return {"ok": False, "error": "unknown_character"}
    if owned_characters(p).get(char_id, 0) <= 0:
        return {"ok": False, "error": "not_owned"}
    p["equipped"] = char_id
    return {"ok": True, "equipped": char_id}


def import_characters(p: dict[str, Any], ids: Any) -> dict[str, Any]:
    """Одноразовый перенос героев, которые раньше хранились только в браузере."""
    if not isinstance(ids, list):
        ids = []
    chars = p.setdefault("characters", {})
    added = 0
    for cid in ids:
        if isinstance(cid, str) and cid in CHAR_IDS and int(chars.get(cid, 0) or 0) <= 0:
            chars[cid] = 1
            added += 1
    if not equipped_character(p) and owned_characters(p):
        p["equipped"] = next(iter(owned_characters(p).keys()))
    return {"ok": True, "added": added}


# ---------- Защищённый снапшот прогресса (переживает очистку диска Render) ----------

SNAPSHOT_FIELDS = [
    "id", "created", "level", "xp", "coins", "energy", "max_energy", "last_energy_ts",
    "pickaxe", "energy_lvl", "crystals", "mined", "mined_value", "last_bonus",
    "characters", "equipped", "factories", "factory_ts", "factory_bank",
    "sold_total", "rolls_total", "collected_total", "bonuses_total", "pickaxe_buys", "quests",
]


def _snap_norm(obj: Any) -> Any:
    """Нормализация чисел/структур, чтобы подпись не зависела от формата JSON в JS (0.0 vs 0)."""
    if isinstance(obj, float):
        return int(obj) if obj.is_integer() else round(obj, 6)
    if isinstance(obj, dict):
        return {str(k): _snap_norm(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_snap_norm(v) for v in obj]
    return obj


def _snap_sig(fields: dict[str, Any], secret: bytes) -> str:
    import hashlib
    import hmac
    body = json.dumps(_snap_norm(fields), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hmac.new(secret, body.encode("utf-8"), hashlib.sha256).hexdigest()


def make_snapshot(p: dict[str, Any], secret: bytes) -> dict[str, Any]:
    fields = {k: p.get(k) for k in SNAPSHOT_FIELDS}
    fields["saved_at"] = time.time()
    snap = dict(fields)
    snap["sig"] = _snap_sig(fields, secret)
    return snap


def verify_snapshot(snap: Any, secret: bytes) -> dict[str, Any] | None:
    import hmac
    if not isinstance(snap, dict) or "sig" not in snap:
        return None
    fields = {k: snap[k] for k in SNAPSHOT_FIELDS + ["saved_at"] if k in snap}
    if "created" not in fields or "id" not in fields:
        return None
    expected = _snap_sig(fields, secret)
    if not hmac.compare_digest(str(snap.get("sig") or ""), expected):
        return None
    return fields


def apply_snapshot(p: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    """Применяет проверенный снапшот к игроку (не сбрасывая кулдаун бонуса сервера)."""
    defaults = new_player(int(p.get("id") or snap.get("id") or 0), p.get("name") or "Игрок", p.get("username"))
    for k in SNAPSHOT_FIELDS:
        if k in snap:
            p[k] = snap[k]
    for k, v in defaults.items():
        if k not in p or p[k] is None:
            p[k] = v
    p["id"] = int(p["id"])
    # числа и типы приводим аккуратно, без доверия мусору
    for k in ("level", "xp", "coins", "max_energy", "pickaxe", "energy_lvl", "mined", "mined_value",
              "sold_total", "rolls_total", "collected_total", "bonuses_total", "pickaxe_buys"):
        try:
            p[k] = max(0, int(p.get(k) or 0))
        except (TypeError, ValueError):
            p[k] = defaults.get(k, 0)
    p["level"] = max(1, p["level"])
    p["pickaxe"] = max(1, p["pickaxe"])
    p["max_energy"] = max(1, p["max_energy"])
    try:
        p["energy"] = max(0, min(p["max_energy"], int(p.get("energy") or 0)))
    except (TypeError, ValueError):
        p["energy"] = p["max_energy"]
    try:
        p["last_bonus"] = max(0.0, float(p.get("last_bonus") or 0.0))
    except (TypeError, ValueError):
        p["last_bonus"] = 0.0
    try:
        p["created"] = float(p.get("created") or time.time())
    except (TypeError, ValueError):
        p["created"] = time.time()
    if not isinstance(p.get("crystals"), dict):
        p["crystals"] = {}
    p["crystals"] = {k: max(0, int(v)) for k, v in p["crystals"].items()
                     if k in RARITY_BY_ID and isinstance(v, (int, float)) and v > 0}
    p["characters"] = owned_characters(p)
    if not isinstance(p.get("factories"), list) or not p["factories"]:
        p["factories"] = [{"level": 1}]
    if not isinstance(p.get("quests"), dict) or not isinstance(p.get("quests").get("claimed"), list):
        p["quests"] = {"claimed": []}
    apply_regen(p)
    return p


# ---------- Заводы (пассивный доход) ----------
FACTORY_MAX = 6                 # максимум заводов у игрока
FACTORY_MAX_LEVEL = 10          # максимальный уровень одного завода
FACTORY_CAP_SECONDS = 8 * 3600  # копилка завода копит не больше 8 часов
FACTORY_UPGRADE_BASE = 25       # улучшение завода уровня L стоит 25 * L^2
FACTORY_BUY_BASE = 40           # N-й завод стоит 40 * N^2


def factory_rate(p: dict[str, Any]) -> int:
    """Суммарный доход всех заводов: монет в минуту."""
    return sum(int(f.get("level", 1)) for f in p.get("factories", []))


def factory_upgrade_cost(level: int) -> int:
    return FACTORY_UPGRADE_BASE * level * level


def factory_buy_cost(count: int) -> int:
    return FACTORY_BUY_BASE * count * count


def factory_pending(p: dict[str, Any], now: float | None = None) -> float:
    """Сколько монет уже накопилось в копилке заводов."""
    now = time.time() if now is None else now
    elapsed = min(max(0.0, now - float(p.get("factory_ts", now))), FACTORY_CAP_SECONDS)
    return float(p.get("factory_bank", 0.0)) + factory_rate(p) * elapsed / 60.0


def _factory_materialize(p: dict[str, Any], now: float) -> None:
    """Фиксирует накопленное в bank и запускает таймер заново (перед сменой дохода)."""
    p["factory_bank"] = factory_pending(p, now)
    p["factory_ts"] = now


def factory_collect(p: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """Забрать накопленные заводами монеты."""
    now = time.time() if now is None else now
    pending = factory_pending(p, now)
    coins = int(pending)
    if coins <= 0:
        return {"ok": False, "error": "empty", "coins": 0}
    p["coins"] += coins
    p["factory_bank"] = pending - coins
    p["factory_ts"] = now
    p["collected_total"] = int(p.get("collected_total", 0)) + coins
    return {"ok": True, "coins": coins}


def factory_buy(p: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """Построить ещё один завод (начинает с 1 уровня)."""
    now = time.time() if now is None else now
    factories = p.setdefault("factories", [])
    count = len(factories)
    if count >= FACTORY_MAX:
        return {"ok": False, "error": "max"}
    cost = factory_buy_cost(count)
    if p["coins"] < cost:
        return {"ok": False, "error": "not_enough", "cost": cost}
    _factory_materialize(p, now)
    p["coins"] -= cost
    factories.append({"level": 1})
    return {"ok": True, "cost": cost, "count": len(factories)}


def factory_upgrade(p: dict[str, Any], index: int, now: float | None = None) -> dict[str, Any]:
    """Улучшить завод: +1 монета в минуту."""
    now = time.time() if now is None else now
    factories = p.setdefault("factories", [])
    if not (0 <= index < len(factories)):
        return {"ok": False, "error": "no_factory"}
    level = int(factories[index].get("level", 1))
    if level >= FACTORY_MAX_LEVEL:
        return {"ok": False, "error": "max_level"}
    cost = factory_upgrade_cost(level)
    if p["coins"] < cost:
        return {"ok": False, "error": "not_enough", "cost": cost}
    _factory_materialize(p, now)
    p["coins"] -= cost
    factories[index]["level"] = level + 1
    return {"ok": True, "cost": cost, "level": level + 1, "index": index}


def factories_info(p: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """Данные о заводах для Mini App."""
    now = time.time() if now is None else now
    factories = []
    for i, f in enumerate(p.get("factories", [])):
        lvl = int(f.get("level", 1))
        factories.append({
            "index": i,
            "level": lvl,
            "rate": lvl,
            "upgrade_cost": None if lvl >= FACTORY_MAX_LEVEL else factory_upgrade_cost(lvl),
        })
    count = len(factories)
    rate = factory_rate(p)
    pending = factory_pending(p, now)
    return {
        "factories": factories,
        "rate": rate,
        "pending": int(pending),
        "pending_exact": round(pending, 3),
        "cap": int(rate * FACTORY_CAP_SECONDS / 60),
        "cap_seconds": FACTORY_CAP_SECONDS,
        "buy_cost": None if count >= FACTORY_MAX else factory_buy_cost(count),
        "max": FACTORY_MAX,
        "max_level": FACTORY_MAX_LEVEL,
    }


# ---------- Задания и магазин (на сервере) ----------

QUESTS: list[dict[str, Any]] = [
    {"id": "dig5",     "title": "Первые находки",  "desc": "Выкопай 5 кристаллов в шахте",  "icon": "gem",     "goal": 5,   "reward": 30,  "stat": lambda p: p.get("mined", 0)},
    {"id": "dig25",    "title": "Глубокий забой",  "desc": "Выкопай 25 кристаллов",         "icon": "mine",    "goal": 25,  "reward": 120, "stat": lambda p: p.get("mined", 0)},
    {"id": "sell",     "title": "Торговец",        "desc": "Продай кристаллы на 100 монет", "icon": "coin",    "goal": 100, "reward": 60,  "stat": lambda p: p.get("sold_total", 0)},
    {"id": "pickaxe",  "title": "Мастер кирки",    "desc": "Улучши кирку до 2 уровня",      "icon": "pick",    "goal": 2,   "reward": 75,  "stat": lambda p: p.get("pickaxe", 1)},
    {"id": "factory",  "title": "Первая прибыль",  "desc": "Собери 10 монет с заводов",     "icon": "factory", "goal": 10,  "reward": 50,  "stat": lambda p: p.get("collected_total", 0)},
    {"id": "bonus",    "title": "Верный старатель","desc": "Забери ежедневный бонус",       "icon": "gift",    "goal": 1,   "reward": 40,  "stat": lambda p: p.get("bonuses_total", 0)},
    {"id": "roll",     "title": "Коллекционер",    "desc": "Сделай 3 крутки персонажей",    "icon": "roll",    "goal": 3,   "reward": 80,  "stat": lambda p: p.get("rolls_total", 0)},
    {"id": "chars",    "title": "Знакомство",      "desc": "Собери 3 разных героя",         "icon": "hero",    "goal": 3,   "reward": 100, "stat": lambda p: len(owned_characters(p))},
]
QUEST_BY_ID = {q["id"]: q for q in QUESTS}


def _claimed_quests(p: dict[str, Any]) -> set[str]:
    q = p.get("quests")
    if not isinstance(q, dict):
        q = {"claimed": []}
        p["quests"] = q
    claimed = q.get("claimed")
    if not isinstance(claimed, list):
        claimed = []
        q["claimed"] = claimed
    return {str(x) for x in claimed}


def quests_info(p: dict[str, Any]) -> dict[str, Any]:
    claimed = _claimed_quests(p)
    items = []
    for q in QUESTS:
        prog = max(0, min(q["goal"], int(q["stat"](p) or 0)))
        done = prog >= q["goal"]
        is_claimed = q["id"] in claimed
        items.append({
            "id": q["id"],
            "title": q["title"],
            "desc": q["desc"],
            "icon": q["icon"],
            "goal": q["goal"],
            "progress": prog,
            "done": done,
            "claimed": is_claimed,
            "reward": q["reward"],
        })
    return {
        "list": items,
        "ready": sum(1 for x in items if x["done"] and not x["claimed"]),
        "claimed": len(claimed),
        "total": len(items),
    }


def claim_quest(p: dict[str, Any], qid: str) -> dict[str, Any]:
    q = QUEST_BY_ID.get(str(qid or ""))
    if q is None:
        return {"ok": False, "error": "unknown_quest"}
    claimed = _claimed_quests(p)
    if q["id"] in claimed:
        return {"ok": False, "error": "already_claimed"}
    if int(q["stat"](p) or 0) < q["goal"]:
        return {"ok": False, "error": "not_ready"}
    claimed.add(q["id"])
    p["quests"]["claimed"] = sorted(claimed)
    p["coins"] += q["reward"]
    return {"ok": True, "id": q["id"], "coins": q["reward"]}


def shop_info(p: dict[str, Any]) -> dict[str, Any]:
    lvl = int(p.get("pickaxe", 1))
    elvl = int(p.get("energy_lvl", 1))
    mx = int(p.get("max_energy", BASE_MAX_ENERGY))
    return {
        "coins": int(p.get("coins", 0)),
        "pickaxe": {
            "level": lvl,
            "cost": pickaxe_cost(p),
            "luck": round(PICKAXE_LUCK * 100 * (lvl - 1), 1),
            "double": min(45, 12 + 4 * (lvl - 1)),
        },
        "energy": {
            "level": elvl,
            "cost": energy_cost(p),
            "max_energy": mx,
            "next_max": mx + ENERGY_PER_UPGRADE,
            "bonus": ENERGY_PER_UPGRADE,
        },
    }


def mine_info(p: dict[str, Any]) -> dict[str, Any]:
    """Локации шахты с ценой, шансами и статусом для Mini App."""
    apply_regen(p)
    level = int(p.get("level", 1))
    pickaxe = int(p.get("pickaxe", 1))
    locs: list[dict[str, Any]] = []
    for i, loc in enumerate(LOCATIONS):
        chances = rarity_chances(pickaxe, i)
        locs.append({
            "id": loc["id"],
            "name": loc["name"],
            "level": loc["level"],
            "cost": loc["cost"],
            "xp_mult": loc["xp_mult"],
            "luck": loc["luck"],
            "unlocked": level >= loc["level"],
            "chances": {k: round(v * 100, 2) for k, v in chances.items()},
            "index": i,
        })
    return {
        "locations": locs,
        "energy": int(p.get("energy", 0)),
        "max_energy": int(p.get("max_energy", BASE_MAX_ENERGY)),
        "energy_next_in": seconds_to_next_energy(p),
        "double_chance": round(min(0.45, 0.12 + 0.04 * (pickaxe - 1)) * 100, 1),
    }


def leaderboard(players: dict[str, dict[str, Any]], limit: int = 10) -> list[dict[str, Any]]:
    rows = sorted(
        players.values(),
        key=lambda x: (x.get("mined_value", 0), x.get("level", 1), x.get("mined", 0)),
        reverse=True,
    )
    return rows[:limit]


def rank_of(players: dict[str, dict[str, Any]], uid: int) -> int:
    rows = sorted(
        players.values(),
        key=lambda x: (x.get("mined_value", 0), x.get("level", 1), x.get("mined", 0)),
        reverse=True,
    )
    for i, row in enumerate(rows, start=1):
        if str(row.get("id")) == str(uid):
            return i
    return len(rows)


class Store:
    """Простое JSON-хранилище игроков (файл на диске)."""

    def __init__(self, path: str | None = None):
        self.path = path or DATA_FILE
        self.players: dict[str, dict[str, Any]] = {}
        self._load()

    def _read_file(self, path: str) -> dict[str, dict[str, Any]]:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in data.items():
            if isinstance(v, dict):
                out[str(k)] = v
        return out

    def _load(self) -> None:
        for candidate in (self.path, self.path + ".bak"):
            try:
                self.players = self._read_file(candidate)
                return
            except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
                continue
        self.players = {}

    def save(self) -> None:
        import shutil
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.players, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        # бэкап прошлой удачной версии — пригодится, если основной файл повредится
        if os.path.exists(self.path):
            try:
                shutil.copyfile(self.path, self.path + ".bak")
            except OSError:
                pass
        os.replace(tmp, self.path)

    def save_safe(self) -> None:
        """Сохранение не должно ронять запрос, даже если диск недоступен."""
        try:
            self.save()
        except OSError:
            log.warning("Не удалось сохранить данные игроков в %s", self.path)

    def get(self, uid: int, name: str | None = None, username: str | None = None) -> dict[str, Any]:
        key = str(uid)
        p = self.players.get(key)
        changed = False
        if p is None or not isinstance(p, dict):
            p = new_player(int(uid), name or "Игрок", username)
            self.players[key] = p
            changed = True
        else:
            if name and p.get("name") != name:
                p["name"] = name
                changed = True
            if username is not None and p.get("username") != (username or ""):
                p["username"] = username or ""
                changed = True
            # страховка от старых/неполных записей
            for k, v in new_player(int(uid), p.get("name") or "Игрок").items():
                if k not in p:
                    p[k] = v
                    changed = True
            if not isinstance(p.get("factories"), list) or not p["factories"]:
                p["factories"] = [{"level": 1}]
                changed = True
            if not isinstance(p.get("characters"), dict):
                p["characters"] = {}
                changed = True
        gained = apply_regen(p)
        if gained or changed:
            self.save_safe()
        return p

    def save_player(self, p: dict[str, Any]) -> None:
        self.players[str(p["id"])] = p
        self.save_safe()
