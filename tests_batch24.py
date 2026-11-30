"""Пакет 25: этикетка — вопросы только про вес, расчёт строго по этикетке."""
import os, asyncio, tempfile
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")

import database
database.DB_PATH = os.path.join(tempfile.mkdtemp(), "b24.db")
import ai
import bot

ok = []
def check(name, cond, detail=""):
    ok.append((name, cond))
    print(("PASS  " if cond else "FAIL  ") + name + ((" | " + str(detail)) if detail else ""))


DESC = ("Упаковка творожного зерна в сливках, массовая доля жира 5,0%. "
        "Пищевая ценность на 100 г: жиры 5,0 г, белки 11,2 г, углеводы 3,6 г, "
        "калорийность 104 ккал (436 кДж). Общий вес на фото не виден.")
DESC_W = ("Творог Домашний 4%. На 100 г: жир 4,0, белок 12,0, углеводы 2,6, 94 ккал. Масса 70 г.")


class Photo:
    file_id = "x"; file_unique_id = "x"; width = 800; height = 600


class M:
    def __init__(self, uid, text=None, photo=False):
        self.from_user = type("U", (), {"id": uid})()
        self.text = text; self.photo = [Photo()] if photo else None
        self.caption = None
        self.chat = type("C", (), {"id": uid})(); self.message_id = 1
        self.sent = []
    async def answer(self, text, **kw): self.sent.append(text); return self
    async def edit_text(self, text, **kw): self.sent.append(text); return self
    async def edit_reply_markup(self, reply_markup=None): return self


class FakeBot:
    async def get_file(self, fid): return type("F", (), {"file_path": "photos/x.jpg"})()
    async def download_file(self, path, dest): open(dest, "wb").write(b"x")


bot.bot = FakeBot()


async def run_photo(uid, desc, name, answers, week=2):
    bot.ai.analyze_photo = lambda path: {
        "is_food": True, "is_drink": False, "is_compound": False,
        "confident": True, "name": name, "description": desc,
    }
    database.create_user(uid); database.set_step(uid, 10)
    for k, v in [("week", week), ("gender", "М"), ("height", 196), ("weight", 146),
                 ("age", 52), ("lifestyle", "сидячий")]:
        database.save_answer(uid, k, v)
    msgs = []
    for t, ph in [(None, True)] + [(a, False) for a in answers]:
        m = M(uid, t, ph)
        await bot._handle_message_locked(m)
        msgs.extend(m.sent)

    rows = [dict(r) for r in database._connect().execute(
        "select dish, weight, calories, protein, fat, carbs from food_log where user_id=?", (uid,))]
    return msgs, rows


async def main():
    database.init_db()

    # 1. этикетка разбирается
    lab = ai.parse_label(DESC)
    check("этикетка: 104 ккал", lab and lab["kcal"] == 104.0, lab)
    check("этикетка: белок 11,2", lab and lab["protein"] == 11.2, lab)
    check("этикетка без веса", lab and lab["weight"] is None, lab)
    lab2 = ai.parse_label(DESC_W)
    check("этикетка: вес 70 г", lab2 and lab2["weight"] == 70.0, lab2)
    check("этикетка: белок 12 (слово «белок»)", lab2 and lab2["protein"] == 12.0, lab2)

    # 2. фото с этикеткой: только вопрос про вес, без жирности и сахара
    msgs, rows = await run_photo(9501, DESC, "Творожное зерно в сливках", ["да", "300"])
    joined = " ".join(msgs).lower()
    check("спросили вес", "сколько примерно грамм" in joined, msgs)
    check("не спросили жирность", "жирност" not in joined, msgs)
    check("не спросили сахар", "сахар" not in joined, msgs)
    check("записан вес 300", rows and rows[0]["weight"] == 300.0, rows)
    check("калории 312 по этикетке", rows and rows[0]["calories"] == 312, rows)
    check("белок 33,6", rows and rows[0]["protein"] == 33.6, rows)
    check("жир 15", rows and rows[0]["fat"] == 15.0, rows)
    check("углеводы 10,8", rows and rows[0]["carbs"] == 10.8, rows)

    # 3. вес есть на упаковке — вопросов нет, сразу запись
    msgs2, rows2 = await run_photo(9502, DESC_W, "Творог Домашний 4%", ["да"])
    joined2 = " ".join(msgs2).lower()
    check("вес с упаковки: без вопросов", "сколько" not in joined2, msgs2)
    check("вес с упаковки: 70 г", rows2 and rows2[0]["weight"] == 70.0, rows2)
    check("калории 66", rows2 and rows2[0]["calories"] == 66, rows2)
    check("белок 8,4", rows2 and rows2[0]["protein"] == 8.4, rows2)

    # 4. старый баг: вес из этикетки не выдёргивается как порция
    check("этикетка не даёт ложный вес", ai._explicit_amount(DESC) == (None, None),
          ai._explicit_amount(DESC))

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
