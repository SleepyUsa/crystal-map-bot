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

# 14. Персонажи: крутка на сервере, экипировка, сохранение
import random as _rnd
cp = game.new_player(700, "Коллекционер")
cp["coins"] = 100
c1 = game.roll_character(cp, rng=_rnd.Random(1))
check("крутка списывает 25 монет и выдаёт героя", c1["ok"] and cp["coins"] == 75 and cp["characters"].get(c1["id"]) == 1 and game.equipped_character(cp) == c1["id"])
c2 = game.roll_character(cp, rng=_rnd.Random(2))
c3 = game.roll_character(cp, rng=_rnd.Random(3))
c4 = game.roll_character(cp, rng=_rnd.Random(4))
check("после 4 круток остаётся 0 монет", c2["ok"] and c3["ok"] and c4["ok"] and cp["coins"] == 0)
check("крутка без монет не работает", (not game.roll_character(cp)["ok"]) and cp["coins"] == 0)
eq1 = game.equip_character(cp, c1["id"])
check("можно экипировать выбитого героя", eq1["ok"] and game.equipped_character(cp) == c1["id"])
unowned = next(i for i, _ in game.CHAR_POOL if i not in cp["characters"])
check("нельзя экипировать невыбитого", not game.equip_character(cp, unowned)["ok"])
check("неизвестный id отклоняется", not game.equip_character(cp, "godzilla")["ok"])
ip = game.new_player(701, "Импорт")
game.import_characters(ip, ["archer", "unknown_hero", "archer"])
check("перенос добавляет только известных и без дублей", ip["characters"] == {"archer": 1} and game.equipped_character(ip) == "archer")
ch = game.char_chances()
check("шансы персонажей суммируются в 100", abs(sum(ch.values()) - 100.0) < 1e-9 and abs(ch["chessmaster"] - 3.0) < 1e-9)

with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "players.json")
    st = game.Store(path)
    pl = st.get(321, "Сейв")
    pl["coins"] = 500
    pl["characters"] = {"doctor": 2}
    pl["equipped"] = "doctor"
    pl["factories"] = [{"level": 3}, {"level": 1}]
    st.save_player(pl)
    st2 = game.Store(path)
    p2 = st2.get(321)
    check("персонажи/экипировка/заводы переживают перезапуск", p2["characters"] == {"doctor": 2} and p2["equipped"] == "doctor" and len(p2["factories"]) == 2 and p2["coins"] == 500)
    st2.save_player(pl)
    with open(path, "w", encoding="utf-8") as f:
        f.write("{broken")
    st3 = game.Store(path)
    check("битый файл: восстановление из .bak", st3.get(321).get("equipped") == "doctor")

with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "players.json")
    st = game.Store(path)
    st.get(555, "Автосейв")
    st2 = game.Store(path)
    check("новый игрок сохраняется сразу при создании", st2.get(555).get("name") == "Автосейв")


# 15. Магазин и задания
qp = game.new_player(801, "Квесты")
qp["coins"] = 1000
check("магазин отдаёт цены и уровни", game.shop_info(qp)["pickaxe"]["cost"] == 60 and game.shop_info(qp)["energy"]["cost"] == 45)
before_coins = qp["coins"]
pick_res = game.buy_pickaxe(qp)
energy_res = game.buy_energy(qp)
check("покупка кирки и заряда списывает монеты", pick_res["ok"] and energy_res["ok"] and qp["coins"] == before_coins - pick_res["cost"] - energy_res["cost"])
check("заряд увеличивает максимум энергии на 5", qp["max_energy"] == game.BASE_MAX_ENERGY + 5)

qinfo = game.quests_info(qp)
check("все задания и readiness", qinfo["total"] == 8 and qinfo["ready"] == 1)
claim1 = game.claim_quest(qp, "pickaxe")
check("награда за квест начисляется", claim1["ok"] and claim1["coins"] == 75)
check("квест нельзя забрать дважды", not game.claim_quest(qp, "pickaxe")["ok"])
check("недоступный квест не выдаёт награду", not game.claim_quest(qp, "dig25")["ok"])
check("неизвестный квест отклоняется", not game.claim_quest(qp, "godmode")["ok"])
qp["mined"] = 30
qp["crystals"] = {"quartz": 20}
sell_res = game.sell_all(qp)
check("продажа кристаллов обновляет счётчик квестов", sell_res["coins"] == 100 and qp["sold_total"] == 100 and game.quests_info(qp)["ready"] >= 3)

with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "players.json")
    st = game.Store(path)
    q2 = st.get(802, "КвестыСейв")
    q2["quests"]["claimed"] = ["bonus"]
    st.save_player(q2)
    st2 = game.Store(path)
    check("выполненные задания переживают перезапуск", st2.get(802)["quests"]["claimed"] == ["bonus"])

print("\nВсе проверки пройдены ✅")
