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
    check("курица: не больше двух вопросов", len(q) <= 2, q)

    q = bot._component_questions("Куриная ножка жареная", [])
    check("жареная курица: способ не переспрашивают", not any("приготов" in x.lower() for x in q), q)

    q = bot._component_questions("Салат", [])
    check("салат: спросили состав", any("салате" in x.lower() for x in q), q)
    check("салат: не больше двух", len(q) <= 2, q)

    q = bot._component_questions("Салат из капусты", [])
    check("салат с составом: не переспрашивают", not any("салате" in x.lower() for x in q), q)

    q = bot._component_questions("Суп", [])
    check("суп: спросили какой", any("какой суп" in x.lower() for x in q), q)

    q = bot._component_questions("Борщ", [])
    check("борщ: сорт не переспрашивают", not any("какой суп" in x.lower() for x in q), q)

    bad = [n for n, c in ok if not c]
    print(f"\nИтог: {len(ok)} проверок, провалено {len(bad)}")
    for n in bad: print("  ✗", n)

asyncio.run(main())
