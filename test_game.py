"""Быстрые проверки игровой логики: python test_game.py"""
import os
import random
import tempfile
import time

import game


def check(name, cond):
    if not cond:
        raise AssertionError(f"FAIL: {name}")
    print(f"ok  - {name}")


# 1. Новый игрок
p = game.new_player(1, "Тест")
check("старт: 20 энергии", p["energy"] == 20 and p["max_energy"] == 20)
check("старт: 1 уровень, 0 монет", p["level"] == 1 and p["coins"] == 0)

# 2. Копание в первой локации
rng = random.Random(42)
res = game.dig(p, "cave", rng)
check("копание успешно", res["ok"] is True)
check("энергия списана", p["energy"] == 10)
check("кристалл в инвентаре", sum(p["crystals"].values()) >= 1)
check("опыт начислен", p["xp"] > 0 or p["level"] > 1)

# 3. Закрытая локация
res_locked = game.dig(p, "abyss", rng)
check("бездна закрыта на 1 уровне", res_locked["ok"] is False and res_locked["reason"] == "locked")

# 4. Нехватка энергии
p["energy"] = 3
res_e = game.dig(p, "cave", rng)
check("нет энергии — отказ", res_e["ok"] is False and res_e["reason"] == "energy")

# 5. Регенерация
now = time.time()
p["energy"] = 5
p["max_energy"] = 20
p["last_energy_ts"] = now - game.REGEN_SECONDS * 3 - 1
gained = game.apply_regen(p, now)
check("реген: +3 энергии", gained == 3 and p["energy"] == 8)

# 6. Продажа
p["crystals"] = {"quartz": 2, "emerald": 1}
p["coins"] = 0
sold = game.sell_all(p)
check("продажа считает монеты", sold["coins"] == 2 * 5 + 35 and sold["count"] == 3)
check("инвентарь пуст", p["crystals"] == {} and p["coins"] == 45)

# 7. Улучшения
p["coins"] = 1000
c1 = game.pickaxe_cost(p)
b1 = game.buy_pickaxe(p)
check("покупка кирки", b1["ok"] and p["pickaxe"] == 2 and p["coins"] == 1000 - c1)
c2 = game.energy_cost(p)
b2 = game.buy_energy(p)
check("покупка заряда", b2["ok"] and p["max_energy"] == 25 and p["energy_lvl"] == 2)
p["coins"] = 0
check("без денег купить нельзя", game.buy_pickaxe(p)["ok"] is False)

# 8. Ежедневный бонус
p["last_bonus"] = 0
b = game.daily_bonus(p)
check("бонус получен", b["ok"] and b["coins"] == 100 + 25 * p["level"] and p["energy"] == p["max_energy"])
b2 = game.daily_bonus(p)
check("повторный бонус заблокирован", b2["ok"] is False and b2["remaining"] > 0)

# 9. Шансы
ch1 = game.rarity_chances(1, 0)
ch2 = game.rarity_chances(5, 5)
check("сумма шансов = 1", abs(sum(ch1.values()) - 1) < 1e-9)
check("с киркой/локацией редкие чаще", ch2["ruby"] > ch1["ruby"] and ch2["quartz"] < ch1["quartz"])

# 10. Прокачка уровня
p2 = game.new_player(2, "Лвл")
p2["xp"] = game.xp_needed(1) - 1
p2["level"] = 1
res = None
rng = random.Random(1)
for _ in range(200):
    p2["energy"] = 100
    p2["max_energy"] = 100
    res = game.dig(p2, "cave", rng)
    if p2["level"] > 1:
        break
check("уровень повышается", p2["level"] >= 2 and p2["xp"] < game.xp_needed(p2["level"]))

# 11. Хранилище: сохранение и загрузка
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "players.json")
    s = game.Store(path)
    pl = s.get(123, "Игрок")
    pl["coins"] = 777
    s.save_player(pl)
    s2 = game.Store(path)
    check("данные пережили перезапуск", s2.get(123)["coins"] == 777)

# 12. Лидерборд
s3 = game.Store(os.path.join(tempfile.gettempdir(), "cm_test_lb.json"))
s3.players = {
    "1": {"id": 1, "name": "A", "level": 1, "mined_value": 10, "mined": 1},
    "2": {"id": 2, "name": "B", "level": 3, "mined_value": 500, "mined": 20},
}
top = game.leaderboard(s3.players, 10)
check("лидерборд сортирует по ценности", top[0]["name"] == "B" and game.rank_of(s3.players, 1) == 2)

# 13. Заводы: старт, накопление, сбор, улучшение, покупка
fp = game.new_player(500, "Заводчик")
check("на старте один завод с доходом 1/мин", len(fp["factories"]) == 1 and game.factory_rate(fp) == 1)
t0 = 1_700_000_000.0
fp["factory_ts"] = t0
check("за минуту накапливается 1 монета", int(game.factory_pending(fp, t0 + 60)) == 1)
check("копилка ограничена 8 часами", int(game.factory_pending(fp, t0 + 100 * 3600)) == 480)
res = game.factory_collect(fp, t0 + 600)
check("сбор начисляет 10 монет за 10 минут", res["ok"] and res["coins"] == 10 and fp["coins"] == 10)
check("после сбора копилка пустая", int(game.factory_pending(fp, t0 + 600)) == 0)
fp["coins"] = 25
res = game.factory_upgrade(fp, 0, t0 + 600)
check("улучшение стоит 25 и даёт 2/мин", res["ok"] and fp["coins"] == 0 and fp["factories"][0]["level"] == 2 and game.factory_rate(fp) == 2)
check("улучшение без денег отклоняется", game.factory_upgrade(fp, 0, t0 + 660)["error"] == "not_enough")
fp["coins"] = 40
res = game.factory_buy(fp, t0 + 660)
check("второй завод стоит 40 и даёт +1/мин", res["ok"] and len(fp["factories"]) == 2 and game.factory_rate(fp) == 3 and fp["coins"] == 0)
fp["factories"] = [{"level": 10}] * game.FACTORY_MAX
check("лимит заводов", game.factory_buy(fp)["error"] == "max")
check("лимит уровня", game.factory_upgrade(fp, 0)["error"] == "max_level")
f2 = game.new_player(501, "Тест")
f2["factory_ts"] = t0
f2["factories"] = [{"level": 2}]
check("2/мин за 90 секунд = 3 монеты", game.factory_collect(f2, t0 + 90)["coins"] == 3)

print("\nВсе проверки пройдены ✅")
