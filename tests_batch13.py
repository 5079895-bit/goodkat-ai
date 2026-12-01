"""«Тёплый вечер» удалён: кнопки нет, логики нет, итоги на его месте."""
import os, asyncio, tempfile
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")

import database
database.DB_PATH = os.path.join(tempfile.mkdtemp(), "b13.db")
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
        self.sent = []; self.markup = None
    async def answer(self, text, **kw):
        self.sent.append(text)
        if kw.get("reply_markup") is not None: self.markup = kw["reply_markup"]
        return self
    async def edit_text(self, text, **kw): self.sent.append(text); return self
    async def edit_reply_markup(self, reply_markup=None): return self


def make_user(uid):
    database.create_user(uid); database.set_step(uid, 10)
    for k, v in [("name", "Дим"), ("week", 2), ("gender", "М"), ("height", 196),
                 ("weight", 146), ("age", 52), ("lifestyle", "сидячий")]:
        database.save_answer(uid, k, v)


async def main():
    database.init_db()

    check("кнопки вечера больше нет", not hasattr(bot, "BTN_EVENING"))
    check("состояния вечера больше нет", not hasattr(bot, "_evening"))
    check("текстов вечера больше нет",
          not any(hasattr(bot, n) for n in ("EVENING_INTRO", "EVENING_TOUCHES", "EVENING_BYE")))
    check("функции вечера в ИИ больше нет", not hasattr(ai, "evening_messages"))

    make_user(7001)
    m = M(7001, bot.BTN_KOTIK)
    await bot._handle_message_locked(m)
    labels = [b.text for row in m.markup.inline_keyboard for b in row] if m.markup else []
    check("в «Котик рядом»: подскажи, итоги, вес — без «Назад»",
          labels == ["🐾 КОТИК, ПОДСКАЖИ", "🐾 ИТОГИ ДНЯ", "⚖️ МОЙ ВЕС"], labels)

    # «хватит» больше не прощается по-вечернему
    m = M(7001, "хватит")
    await bot._handle_message_locked(m)
    text = " ".join(m.sent)
    check("нет вечернего прощания", "не отвлекаю" not in text and "вечера" not in text.lower(), text[:80])

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
