"""Пакет 24: вода попадает в жидкость, а не отдельным блюдом в дневник еды."""
import os, asyncio, tempfile
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")

import database
database.DB_PATH = os.path.join(tempfile.mkdtemp(), "b23.db")
import bot

ok = []
def check(name, cond, detail=""):
    ok.append((name, cond))
    print(("PASS  " if cond else "FAIL  ") + name + ((" | " + str(detail)) if detail else ""))


class M:
    def __init__(self, uid, text=None):
        self.from_user = type("U", (), {"id": uid})()
        self.text = text; self.photo = None; self.caption = None
        self.chat = type("C", (), {"id": uid})(); self.message_id = 1
        self.sent = []
    async def answer(self, text, **kw): self.sent.append(text); return self
    async def edit_text(self, text, **kw): self.sent.append(text); return self
    async def edit_reply_markup(self, reply_markup=None): return self


def fake_questions(text):
    return {"dish": text, "questions": []}


def fake_calc(name, details):
    return {"dish": "Салат", "weight": 100, "calories": 150, "protein": 3,
            "fat": 10, "carbs": 8, "sugar": 0, "bad_fat": 0, "salt": 0.5,
            "is_liquid": False, "ml": None}


def fake_split(text):
    return ["салат 100", "вода 300"]


def water_rows(uid):
    return [dict(r) for r in database._connect().execute(
        "select ml from water_log where user_id=?", (uid,))]


def food_rows(uid):
    return [dict(r) for r in database._connect().execute(
        "select dish, ml, is_liquid from food_log where user_id=?", (uid,))]


async def fresh(uid):
    database.create_user(uid); database.set_step(uid, 10)
    for k, v in [("week", 2), ("gender", "М"), ("height", 196), ("weight", 146),
                 ("age", 52), ("lifestyle", "сидячий")]:
        database.save_answer(uid, k, v)


async def ask(uid, text):
    m = M(uid, text)
    await bot._handle_work(m, uid, text)
    return m


async def main():
    database.init_db()
    bot.ai.get_questions_for_ai = fake_questions
    bot.ai.calculate_nutrition = fake_calc

    # 1. «вода» без объёма — спрашиваем мл и пишем в water_log
    u1 = 9801; await fresh(u1)
    m = await ask(u1, "вода")
    check("«вода» просит миллилитры", "Сколько миллилитров" in m.sent[-1], m.sent[-1])
    m = await ask(u1, "250")
    check("вода в water_log", water_rows(u1) == [{"ml": 250}], water_rows(u1))
    check("в дневнике еды воды нет", food_rows(u1) == [], food_rows(u1))
    check("жидкость считается", database.get_day_liquid(u1, database._get_user_date(u1, 3)) == 250)

    # 2. «вода 300» — сразу в жидкость
    u2 = 9802; await fresh(u2)
    await ask(u2, "вода 300")
    check("«вода 300» в water_log", water_rows(u2) == [{"ml": 300}], water_rows(u2))
    check("«вода 300» без записи в еде", food_rows(u2) == [], food_rows(u2))

    # 3. «стакан воды» и «минеральная вода 0,5»
    u3 = 9803; await fresh(u3)
    await ask(u3, "стакан воды")
    check("стакан воды = 250 мл", water_rows(u3) == [{"ml": 250}], water_rows(u3))
    u4 = 9804; await fresh(u4)
    await ask(u4, "минеральная вода 0,5")
    check("0,5 л = 500 мл", water_rows(u4) == [{"ml": 500}], water_rows(u4))

    # 4. вода в составном сообщении — в жидкость, еда отдельно
    u5 = 9805; await fresh(u5)
    bot.ai.split_components = fake_split
    await ask(u5, "салат 100 и вода 300")
    check("вода из составного — в water_log", water_rows(u5) == [{"ml": 300}], water_rows(u5))
    f = food_rows(u5)
    check("еда из составного записана", len(f) == 1 and f[0]["dish"] == "Салат", f)
    check("воды в дневнике еды нет", not any("Вод" in x["dish"] for x in f), f)

    # 5. «вода с лимоном» — не простая вода
    check("вода с лимоном не считается простой водой", bot._water_amount("вода с лимоном") is None)
    check("«вода и огурец» не вода", bot._water_amount("вода и огурец") is None)

    # 6. меню: пункт «Вода» — в жидкость, а не в еду
    u6 = 9806; await fresh(u6)
    menu = {"week": 2, "green": {"dish": "Вода", "calories": 0,
                                 "items": [{"name": "Вода", "calories": 0}]},
            "yellow": None, "red": None, "all_dishes": ["Вода"],
            "all_items": [{"name": "Вода", "dish": {"dish": "Вода"}}]}
    bot._active_menu[u6] = menu
    m = await ask(u6, "вода")
    check("меню: вода просит мл", "Сколько миллилитров" in m.sent[-1], m.sent[-1])
    await ask(u6, "400")
    check("меню: вода в water_log", water_rows(u6) == [{"ml": 400}], water_rows(u6))
    check("меню: воды в еде нет", food_rows(u6) == [], food_rows(u6))

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
