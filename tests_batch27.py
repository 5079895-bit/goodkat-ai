"""Без профиля не считаем нормы по умолчанию 70 кг: просим заполнить."""
import os, asyncio, tempfile
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")

import database
database.DB_PATH = os.path.join(tempfile.mkdtemp(), "b27.db")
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
        self.sent = []; self.markup = None
    async def answer(self, text, **kw):
        self.sent.append(text)
        if kw.get("reply_markup") is not None: self.markup = kw["reply_markup"]
        return self
    async def edit_text(self, text, **kw): self.sent.append(text); return self
    async def edit_reply_markup(self, reply_markup=None): return self


async def main():
    database.init_db()
    bot.ai.generate_day_summary = lambda *a, **k: "ОЦЕНКА"

    # 1. пустой профиль: итоги показывают цифры, но не оценивают и просят заполнить
    uid = 8801
    database.create_user(uid); database.set_step(uid, 10); database.save_answer(uid, "week", 1)
    database.add_food(uid, database._get_user_date(uid, 3), "Тест", 2000, 100, 70, 200, 10, 5, 500)
    m = M(uid, bot.BTN_SUMMARY)
    await bot._handle_message_locked(m)
    reply = m.sent[-1]
    check("без профиля: цифры есть", "Калории: 2000" in reply, reply[:100])
    check("без профиля: не оценивает", "ОЦЕНКА" not in reply, reply[-120:])
    check("без профиля: просит заполнить", "Заполним" in reply, reply[-120:])
    check("без профиля: ждём «да»", uid in bot._pending_profile_ask)

    # 2. «да» запускает анкету с пола
    m = M(uid, "да")
    await bot._handle_message_locked(m)
    check("«да» → вопрос о поле", "М</b> или <b>Ж" in m.sent[-1], m.sent[-1][:80])
    check("шаг анкеты = 4", database.get_user(uid)["survey_step"] == 4, database.get_user(uid)["survey_step"])

    # 3. «нет» — спокойно оставляем без оценки
    uid2 = 8802
    database.create_user(uid2); database.set_step(uid2, 10)
    database.add_food(uid2, database._get_user_date(uid2, 3), "Тест", 500, 20, 10, 50, 0, 0, 100)
    m = M(uid2, bot.BTN_SUMMARY); await bot._handle_message_locked(m)
    m = M(uid2, "нет"); await bot._handle_message_locked(m)
    check("«нет»: без анкеты", database.get_user(uid2)["survey_step"] == 10, database.get_user(uid2)["survey_step"])

    # 4. «Мой вес» без профиля: вес становится стартовым
    uid3 = 8803
    database.create_user(uid3); database.set_step(uid3, 10); database.save_answer(uid3, "week", 2)
    database.add_weight(uid3, database._get_user_date(uid3, 3), 120)
    m = M(uid3, bot.BTN_WEIGHT); await bot._handle_message_locked(m)
    m = M(uid3, "118"); await bot._handle_message_locked(m)
    check("первый вес стал профильным", database.get_user(uid3)["weight"] == 118, database.get_user(uid3)["weight"])
    check("пояснил, что вес стартовый", "стартовым" in m.sent[-1].lower(), m.sent[-1][:90])

    # 5. с полным профилем оценка работает
    uid4 = 8804
    database.create_user(uid4); database.set_step(uid4, 10)
    for k, v in [("week", 2), ("gender", "М"), ("height", 180), ("weight", 90), ("lifestyle", "сидячий")]:
        database.save_answer(uid4, k, v)
    database.add_food(uid4, database._get_user_date(uid4, 3), "Тест", 2000, 100, 70, 200, 10, 5, 500)
    m = M(uid4, bot.BTN_SUMMARY); await bot._handle_message_locked(m)
    check("с профилем: оценивает", "ОЦЕНКА" in m.sent[-1], m.sent[-1][-80:])

    # 6. борщ с говядиной: не спрашиваем «сырое/готовое», считаем добавки
    bot.ai.get_questions_for_ai = lambda t: {"dish": t, "questions": []}
    check("борщ: без вопроса про приготовление", not bot.ai.needs_cooking_question("борщ с говядиной и сметаной", []))
    check("суп: без вопроса про приготовление", not bot.ai.needs_cooking_question("суп с курицей", []))
    check("котлета: вопрос про приготовление остаётся", bot.ai.needs_cooking_question("котлета", []))
    check("правило добавок в промпте", "380–430" in bot.ai.FOOD_RULES, "нет правила")
    check("жирность спрашивают про сметану", "сметана" in bot.ai.fat_question("борщ со сметаной").lower())
    check("жирность творога — про творог", "творога" in bot.ai.fat_question("творог 200").lower())
    check("жирность молока — общий вопрос", "1%" in bot.ai.fat_question("кефир"))

    # 7. кофе с молоком: всего → молоко → какое молоко → сахар, без трёх вопросов про объём
    check("кофе: вопрос про молоко, не про объём", "молока" in bot._drink_fields("кофе с молоком 300", "other")[1][0].lower())
    check("кофе: объём не спрашивают повторно", "volume" not in bot._drink_fields("кофе с молоком 300", "other")[0], bot._drink_fields("кофе с молоком 300", "other")[0])
    check("кофе: всего 4 вопроса максимум", len(bot._drink_fields("кофе с молоком 300", "other")[1]) == 3)
    check("кофе: 50 мл молока парсится", bot._parse_drink_answer("milk_amount", "50 мл", "other") == "молока 50 мл")
    check("кофе: 2 ложки = 30 мл", bot._parse_drink_answer("milk_amount", "2 ложки", "other") == "молока 30 мл")

    # 8. расчёт кофе с молоком считаем сами
    c1 = bot._coffee_milk_nutrition("кофе с молоком 300, молока 50 мл, обычное молоко 2,5%, без сахара", 300)
    check("кофе: вес = общий объём", c1 and c1["weight"] == 300, c1)
    check("кофе: 300 + 50 мл 2,5% ≈ 32 ккал", c1 and c1["calories"] == 32, c1)
    c2 = bot._coffee_milk_nutrition("кофе с молоком 300, молока 100 мл, растительное молоко", 300)
    check("кофе на растительном ≈ 54 ккал", c2 and c2["calories"] == 54, c2)
    c3 = bot._coffee_milk_nutrition("кофе с молоком 250, молока 50 мл, обычное 2,5%, сахар 1 ч.л.", 250)
    check("кофе с сахаром: +16 ккал", c3 and c3["calories"] == 46, c3)
    check("не кофе — не берёмся", bot._coffee_milk_nutrition("чай с молоком 300, молока 50", 300) is None)

    # 9. кофе с молоком одним блюдом, без дублей
    check("кофе 400 + 100 мл = 59 ккал", bot._coffee_milk_nutrition("кофе с молоком 400, молоко 2,5%, 100 мл, без сахара", 400)["calories"] == 59)
    check("кофе не разбивается на компоненты", bot.ai._coffee_with_milk("кофе с молоком 400, молока 100"))
    check("кофе с готовой жирностью: только сахар", bot._drink_fields("кофе с молоком 400, молоко 2,5%, 100 мл", "other")[0] == ["sugar"])

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
