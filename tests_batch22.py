"""Пакет 23: новое блюдо во время вопроса, проценты >100, бульон/консервы, сахар в чае, этикетка, меню."""
import os, asyncio, tempfile
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")

import database
database.DB_PATH = os.path.join(tempfile.mkdtemp(), "b22.db")
import ai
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
    low = (text or "").lower()
    if "салат" in low:
        return {"dish": "Салат Цезарь", "questions": ["С майонезом или без заправки?"]}
    return {"dish": text, "questions": []}


def fake_calc(name, details):
    low = (name or "").lower()
    if "салат" in low:
        return {"dish": "Салат Цезарь", "weight": 200, "calories": 300, "protein": 5,
                "fat": 20, "carbs": 10, "sugar": 0, "bad_fat": 0, "salt": 1,
                "is_liquid": False, "ml": None}
    return {"dish": "Творог 5%", "weight": 200, "calories": 240, "protein": 32,
            "fat": 10, "carbs": 6, "sugar": 0, "bad_fat": 0, "salt": 0.2,
            "is_liquid": False, "ml": None}


async def main():
    database.init_db()
    bot.ai.get_questions_for_ai = fake_questions
    bot.ai.calculate_nutrition = fake_calc

    uid = 9400
    database.create_user(uid); database.set_step(uid, 10)
    for k, v in [("week", 2), ("gender", "М"), ("height", 196), ("weight", 146),
                 ("age", 52), ("lifestyle", "сидячий")]:
        database.save_answer(uid, k, v)
    today = database._get_user_date(uid, 3)

    # 1. новое блюдо при висящем вопросе не склеивается со старым
    m1 = M(uid, "салат цезарь 200")
    await bot._handle_work(m1, uid, m1.text)
    check("вопрос по салату задан", "майонез" in " ".join(m1.sent).lower(), m1.sent[-1:])
    m2 = M(uid, "творог 5% 200")
    await bot._handle_work(m2, uid, m2.text)
    joined = " ".join(m2.sent)
    check("понял, что это новое блюдо", "новое блюдо" in joined.lower(), m2.sent[:2])
    rows = [dict(r) for r in database._connect().execute(
        "select dish, calories from food_log where user_id=? order by id", (uid,))]
    names = [r["dish"] for r in rows]
    check("две отдельные записи", len(rows) == 2, names)
    check("салат отдельно", any("Салат" in n for n in names), names)
    check("творог отдельно", any("Творог" in n for n in names), names)
    check("нет склейки в одном названии", not any("Салат" in n and "Творог" in n for n in names), names)

    # 2. перебор не обрезается до 100%
    check("проценты выше 100 не режутся", bot._calc_percent_range(2993, 2400, 2600) == "115–125",
          bot._calc_percent_range(2993, 2400, 2600))

    # 3. бульон и консервы не спрашивают «сырое/готовое»
    check("бульон без вопроса о приготовлении", ai.needs_cooking_question("куриный бульон", []) is False)
    check("консервы без вопроса о приготовлении", ai.needs_cooking_question("тунец консервированный", []) is False)
    check("курица по-прежнему спрашивает", ai.needs_cooking_question("куриная грудка", []) is True)

    # 4. «чай с сахаром» — спрашиваем количество сахара
    check("чай с сахаром: вопрос про сахар нужен", bot._needs_sugar_question("чай с сахаром") is True)
    fields, qs = bot._drink_fields("чай с сахаром", "tea")
    check("спрашиваем, сколько сахара", any("Сколько сахара" in q for q in qs), qs)
    check("«без сахара» не переспрашивает", bot._needs_sugar_question("чай 300 без сахара") is False)

    # 5. этикетка: вес порции не выдёргивается из текста, считается отдельно
    check("этикетка: ложный вес не берётся", ai._explicit_amount("На 100 г: 104 ккал, 130 г") == (None, None),
          ai._explicit_amount("На 100 г: 104 ккал, 130 г"))
    lab = ai.parse_label("На 100 г: 104 ккал, белки 11,2, жиры 5,0, углеводы 3,6, 130 г")
    calc = ai.calculate_from_label("Творожное зерно", lab, 130)
    check("этикетка: 130 г → 135 ккал", calc["weight"] == 130 and calc["calories"] == 135.2, calc)

    # 6. меню показывает все позиции и общую сумму
    txt = bot._zone_text({"dish": "А + Б + В", "calories": 600,
                          "items": [{"name": "А", "calories": 100}, {"name": "Б", "calories": 200},
                                    {"name": "В", "calories": 300}]})
    check("все три позиции видны", all(x in txt for x in ("<b>А</b>", "<b>Б</b>", "<b>В</b>")), txt)
    check("общая сумма показана", "всего 600 ккал" in txt, txt)

    # 7. меню не показывает зелёный вариант больше остатка
    uid2 = 9401
    database.create_user(uid2); database.set_step(uid2, 10)
    for k, v in [("week", 2), ("gender", "М"), ("height", 196), ("weight", 146),
                 ("age", 52), ("lifestyle", "сидячий")]:
        database.save_answer(uid2, k, v)
    today2 = database._get_user_date(uid2, 3)
    database.add_food(uid2, today2, "Тест", 2200, 0, 0, 0, 0, 0, 500)
    menu = {"is_menu": True, "week": 2,
            "green": {"dish": "Огромный обед", "calories": 900,
                      "items": [{"name": "Огромный обед", "calories": 900}]},
            "yellow": {"dish": "Средний обед", "calories": 500,
                       "items": [{"name": "Средний обед", "calories": 500}]},
            "red": {"dish": "Праздник", "calories": 1200,
                    "items": [{"name": "Праздник", "calories": 1200}]}}
    bot.ai.analyze_menu_and_build_traffic_light = lambda *a, **k: menu
    bot._pending_menu_mode[uid2] = {"waiting": True}
    m3 = M(uid2, "Меню: огромный обед, средний обед, праздник")
    await bot._handle_work(m3, uid2, m3.text)
    text3 = m3.sent[-1]
    check("зелёный сверх остатка убран", "Огромный обед" not in text3, text3[:120])
    check("жёлтый остался", "Средний обед" in text3, text3[:160])
    check("красный остался", "Праздник" in text3, text3[:160])

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
