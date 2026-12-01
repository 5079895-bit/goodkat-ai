"""«Мой вес»: запись, сравнение, мягкий комментарий, пересчёт норм."""
import os, asyncio, tempfile
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")

import database
database.DB_PATH = os.path.join(tempfile.mkdtemp(), "b25.db")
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


def make_user(uid, weight=100):
    database.create_user(uid); database.set_step(uid, 10)
    for k, v in [("name", "Тест"), ("week", 2), ("gender", "М"), ("height", 180),
                 ("weight", weight), ("age", 40), ("lifestyle", "сидячий")]:
        database.save_answer(uid, k, v)
    return database.get_user(uid)


async def send(uid, text):
    m = M(uid, text)
    await bot._handle_message_locked(m)
    return m


async def main():
    database.init_db()

    check("кнопки «Назад» больше нет", not hasattr(bot, "BTN_BACK"))

    # 1. старт: 100 кг, первое взвешивание — 98,5
    make_user(8001, 100)
    m = await send(8001, bot.BTN_WEIGHT)
    check("«Мой вес» просит вес", "Напиши текущий вес" in m.sent[-1], m.sent[-1][:60])
    check("ждёт ввод веса", 8001 in bot._pending_weight)

    m = await send(8001, "98,5 кг")
    check("вес сохранён", database.get_last_weight(8001) == 98.5, database.get_last_weight(8001))
    check("сравнил со стартовым: минус 1,5", "1,5" in m.sent[-1] or "1.5" in m.sent[-1], m.sent[-1][:120])
    check("предложил пересчитать нормы", "Пересчитать нормы" in m.sent[-1], m.sent[-1][-60:])
    check("ждёт ответ про пересчёт", 8001 in bot._pending_weight_recalc)

    m = await send(8001, "да")
    check("профиль обновлён на новый вес", database.get_user(8001)["weight"] == 98.5, database.get_user(8001)["weight"])
    check("показал новые нормы", "Поддержание:" in m.sent[-1] and "Снижение:" in m.sent[-1], m.sent[-1][:120])

    # 2. второе взвешивание — тот же вес
    await send(8001, bot.BTN_WEIGHT)
    m = await send(8001, "98,5")
    check("второй раз сравнивает с прошлым, не со стартом",
          ("тот же" in m.sent[-1].lower() or "не изменилась" in m.sent[-1].lower()), m.sent[-1][:100])
    check("при том же весе не предлагает пересчёт", 8001 not in bot._pending_weight_recalc)

    # 3. плюс на весах
    await send(8001, bot.BTN_WEIGHT)
    m = await send(8001, "99,5")
    low = m.sent[-1].lower()
    check("плюс объясняет водой и солью", "вода" in low and "не катастрофа" in low, m.sent[-1][:120])
    check("при плюсе не предлагает пересчёт", 8001 not in bot._pending_weight_recalc)

    # 4. отказ от пересчёта
    make_user(8002, 90)
    await send(8002, bot.BTN_WEIGHT)
    m = await send(8002, "89")
    check("минус предложил пересчёт", 8002 in bot._pending_weight_recalc)
    m = await send(8002, "нет")
    check("отказ: профиль не тронут", database.get_user(8002)["weight"] == 90, database.get_user(8002)["weight"])
    check("отказ: спокойный ответ", "оставил нормы" in m.sent[-1].lower(), m.sent[-1][:80])

    # 5. мусор вместо цифры
    await send(8002, bot.BTN_WEIGHT)
    m = await send(8002, "привет")
    check("нечисло: переспрашивает", "цифрами" in m.sent[-1], m.sent[-1][:60])
    check("нечисло: всё ещё ждёт вес", 8002 in bot._pending_weight)

    # 6. «97,2 кг» парсится
    check("вес с «кг» парсится", bot._parse_weight("97,2 кг") == 97.2, bot._parse_weight("97,2 кг"))

    # 7. подменю инлайновые: нет «Назад», есть «Мой вес», главное меню не подменяется
    m = await send(8002, bot.BTN_KOTIK)
    labels = [b.text for row in m.markup.inline_keyboard for b in row] if m.markup else []
    check("нет «Назад» в подменю", all("Назад" not in t for t in labels), labels)
    check("«Мой вес» в котике", "⚖️ МОЙ ВЕС" in labels, labels)
    m = await send(8002, bot.BTN_MENU)
    labels = [b.text for row in m.markup.inline_keyboard for b in row] if m.markup else []
    check("нет «Назад» в меню-подменю", all("Назад" not in t for t in labels), labels)

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
