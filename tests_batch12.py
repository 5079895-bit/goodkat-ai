"""Итог дня: доступен всегда, без процентов, оценка по состоянию дня."""
import os, asyncio, tempfile
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")

import database
database.DB_PATH = os.path.join(tempfile.mkdtemp(), "b12.db")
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
    calls = []

    def fake_summary(*a, **k):
        calls.append(a)
        return "Мягкая оценка дня."

    bot.ai.generate_day_summary = fake_summary

    def make_user(uid, gender="М", week=2):
        database.create_user(uid); database.set_step(uid, 10)
        for key, val in [("week", week), ("gender", gender), ("height", 178),
                         ("weight", 95), ("age", 45), ("lifestyle", "сидячий")]:
            database.save_answer(uid, key, val)
        return database._get_user_date(uid, 3)

    # 1. итог доступен днём, а не только после 19:00
    today = make_user(601, "М")
    database.add_food(601, today, "Завтрак", 300, 20, 10, 30, 0, 0, 200)
    m = M(601, "итог")
    await bot._handle_message_locked(m)
    reply = m.sent[-1]
    check("итог работает днём", "Твои итоги" in reply, reply[:80])
    check("без процентов", "%" not in reply, reply[:120])
    check("без «из нормы»", " из " not in reply, reply[:120])

    # 2. числа: калории, БЖУ, белок, жидкость
    database.add_food(601, today, "Обед", 1700, 100, 60, 150, 10, 5, 400)
    database.add_water(601, today, 900)
    m2 = M(601, bot.BTN_SUMMARY)
    await bot._handle_message_locked(m2)
    r2 = m2.sent[-1]
    check("калории числом", "Калории: 2000" in r2, r2[:160])
    check("белок числом", "Белок: 120" in r2, r2[:160])
    check("жиры и углеводы", "Жиры: 70" in r2 and "Углеводы: 180" in r2, r2[:160])
    check("жидкость числом", "Жидкость: 900" in r2, r2[:160])

    # 3. каждое нажатие — новый вызов ИИ
    before = len(calls)
    await bot._handle_message_locked(M(601, bot.BTN_SUMMARY))
    await bot._handle_message_locked(M(601, bot.BTN_SUMMARY))
    check("каждое нажатие считает заново", len(calls) == before + 2, len(calls) - before)

    # 4. стадии по калориям
    async def stage(uid, gender, kcal):
        d = make_user(uid, gender)
        database.add_food(uid, d, "Тест", kcal, 50, 40, 100, 0, 0, 500)
        calls.clear()
        await bot._handle_message_locked(M(uid, bot.BTN_SUMMARY))
        return calls[-1][3] if calls else None

    check("женщина 1200 ккал — «мало»", await stage(701, "Ж", 1200) == "little")
    check("мужчина 1400 ккал — «мало»", await stage(702, "М", 1400) == "little")
    check("мужчина 1600 ккал — хвалим (в диапазоне)", await stage(703, "М", 1600) == "loss")
    check("в норме похудения — хвалим", await stage(704, "М", 1800) == "loss")
    check("между снижением и поддержанием", await stage(705, "М", 2000) == "between")
    check("в диапазоне поддержания — достойный результат", await stage(707, "М", 2200) == "support")
    check("перебор — спокойно", await stage(706, "М", 2500) == "over")

    # 5. кнопка живёт в «Котик рядом»
    mk = M(601, bot.BTN_KOTIK)
    await bot._handle_message_locked(mk)
    inline = [b.text for row in mk.markup.inline_keyboard for b in row] if mk.markup else []
    check("в «Котик рядом» есть итоги", "🐾 ИТОГИ ДНЯ" in inline, inline)
    check("вечер удалён", not hasattr(bot, "BTN_EVENING"))

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
