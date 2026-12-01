"""Составное фото: у каждого компонента — вес и один важный вопрос."""
import os, asyncio, tempfile
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")

import database
database.DB_PATH = os.path.join(tempfile.mkdtemp(), "b26.db")
import bot

ok = []
def check(name, cond, detail=""):
    ok.append((name, cond))
    print(("PASS  " if cond else "FAIL  ") + name + ((" | " + str(detail)) if detail else ""))


async def main():
    database.init_db()

    q = bot._component_questions("Курица", [])
    check("курица: спросили вес", any("грамм" in x.lower() or "сколь" in x.lower() for x in q), q)
    check("курица: спросили способ приготовления", any("приготов" in x.lower() for x in q), q)
    check("курица: спросили всё важное", len(q) >= 2, q)

    q = bot._component_questions("Куриная ножка жареная", [])
    check("жареная курица: способ не переспрашивают", not any("приготов" in x.lower() for x in q), q)

    q = bot._component_questions("Салат", [])
    check("салат: спросили состав", any("салате" in x.lower() for x in q), q)
    check("салат: спросили всё важное", len(q) >= 2, q)

    q = bot._component_questions("Салат из капусты", [])
    check("салат с составом: не переспрашивают", not any("салате" in x.lower() for x in q), q)

    q = bot._component_questions("Суп", [])
    check("суп: спросили какой", any("какой суп" in x.lower() for x in q), q)

    q = bot._component_questions("Мясо", ["Сколько грамм?", "Какое мясо?", "С соусом?"])
    check("лимита в два вопроса нет", len(q) >= 3, q)
    check("вопросы ИИ не теряются", all(x in q for x in ["Какое мясо?", "С соусом?"]), q)

    q = bot._component_questions("Окорочек", [])
    check("окорочек без способа: вес + приготовление",
          any("грамм" in x.lower() for x in q) and any("приготов" in x.lower() for x in q), q)

    q = bot._component_questions("Жареный окорочек", [])
    check("жареный окорочек: только вес", len(q) == 1 and "грамм" in q[0].lower(), q)

    q = bot._component_questions("Борщ", [])
    check("борщ: сорт не переспрашивают", not any("какой суп" in x.lower() for x in q), q)

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
