import logging
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bot_database.db')

# Запись в SQLite сериализуем: соединения открываются в разных потоках
# (asyncio.to_thread), и без блокировки возможны SQLITE_BUSY под нагрузкой.
_WRITE_LOCK = threading.Lock()

_FIELD_TYPES = {
    "age": int,
    "height": int,
    "weight": float,
    "age_attempts": int,
    "week": int,
    "utc_offset": int,
}


def _connect():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


@contextmanager
def _db():
    """Соединение, которое всегда закрывается — даже при исключении."""
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()


def _num(value, default=0):
    """Приводим число к float.

    ИИ иногда отдаёт "450", "450 ккал" или None. Если положить такую строку
    в числовую колонку, SUM() в SQLite молча посчитает её нулём.
    """
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"-?\d+(?:[.,]\d+)?", str(value))
    return float(match.group(0).replace(",", ".")) if match else default


def local_today(utc_offset: int = 3):
    """Дата пользователя в его часовом поясе (строка YYYY-MM-DD)."""
    return _get_user_date(None, utc_offset)


def _get_user_date(user_id, utc_offset):
    """Возвращает текущую дату пользователя с учетом его часового пояса."""
    if utc_offset is None:
        utc_offset = 3
    user_now = datetime.now(timezone.utc) + timedelta(hours=utc_offset)
    return user_now.strftime('%Y-%m-%d')


def init_db():
    with _db() as conn:
        cursor = conn.cursor()

        # WAL включаем один раз при инициализации, а не на каждое соединение
        cursor.execute("PRAGMA journal_mode=WAL")

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                name TEXT,
                gender TEXT,
                age INTEGER,
                height INTEGER,
                weight REAL,
                lifestyle TEXT,
                dislikes TEXT,
                restrictions TEXT,
                survey_step INTEGER DEFAULT 0,
                age_attempts INTEGER DEFAULT 0,
                created_at TEXT,
                week INTEGER DEFAULT 1,
                last_norms_update TEXT,
                utc_offset INTEGER DEFAULT 3
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS food_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                date TEXT,
                dish TEXT,
                calories INTEGER,
                protein REAL,
                fat REAL,
                carbs REAL,
                sugar REAL,
                bad_fat REAL,
                weight REAL,
                is_liquid INTEGER DEFAULT 0,
                ml INTEGER,
                salt REAL DEFAULT 0
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS meals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                date TEXT,
                source_type TEXT DEFAULT 'text',
                created_at TEXT,
                updated_at TEXT
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS water_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                date TEXT,
                ml INTEGER
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS dialogue_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                ts TEXT,
                dish TEXT,
                question TEXT,
                answer TEXT
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS weight_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                date TEXT,
                weight REAL
            )
        ''')

        def columns_of(table):
            cursor.execute(f"PRAGMA table_info({table})")
            return [row[1] for row in cursor.fetchall()]

        def add_column(table, column, ddl):
            if column in columns_of(table):
                return
            try:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
            except sqlite3.OperationalError as e:
                # полумигрированная база или параллельный старт — не падаем
                logging.getLogger(__name__).warning("ALTER %s.%s: %s", table, column, e)

        add_column("users", "age_attempts", "age_attempts INTEGER DEFAULT 0")
        add_column("users", "created_at", "created_at TEXT")
        add_column("users", "week", "week INTEGER DEFAULT 1")
        add_column("users", "last_norms_update", "last_norms_update TEXT")
        add_column("users", "utc_offset", "utc_offset INTEGER DEFAULT 3")

        add_column("food_log", "weight", "weight REAL")
        add_column("food_log", "is_liquid", "is_liquid INTEGER DEFAULT 0")
        add_column("food_log", "ml", "ml INTEGER")
        add_column("food_log", "salt", "salt REAL DEFAULT 0")
        add_column("food_log", "meal_id", "meal_id INTEGER")
        add_column("food_log", "is_estimated", "is_estimated INTEGER DEFAULT 0")
        add_column("food_log", "assumptions", "assumptions TEXT")

        cursor.execute('CREATE INDEX IF NOT EXISTS idx_food_log_user_date ON food_log (user_id, date)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_water_log_user_date ON water_log (user_id, date)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_weight_log_user_date ON weight_log (user_id, date)')

        conn.commit()


def get_user(user_id):
    with _db() as conn:
        row = conn.execute('SELECT * FROM users WHERE user_id = ?', (user_id,)).fetchone()
    if not row:
        return None
    user_dict = dict(row)
    user_dict['survey_step'] = int(user_dict.get('survey_step') or 0)
    user_dict['week'] = int(user_dict.get('week') or 1)
    try:
        user_dict['weight'] = float(user_dict['weight']) if user_dict.get('weight') else None
    except (TypeError, ValueError):
        user_dict['weight'] = None
    user_dict['utc_offset'] = int(user_dict.get('utc_offset') or 3)
    return user_dict


def save_answer(user_id, field, value):
    allowed = {"name", "gender", "age", "height", "weight", "lifestyle", "dislikes", "restrictions", "age_attempts", "week", "last_norms_update", "utc_offset"}
    if field not in allowed:
        raise ValueError(f"Недопустимое поле: {field}")
    caster = _FIELD_TYPES.get(field)
    if caster is not None:
        try:
            value = caster(value)
        except (TypeError, ValueError):
            value = caster(_num(value))
    with _WRITE_LOCK, _db() as conn:
        cur = conn.execute(f'UPDATE users SET {field} = ? WHERE user_id = ?', (value, user_id))
        conn.commit()
        if cur.rowcount == 0:
            logging.getLogger(__name__).warning("save_answer: пользователь %s не найден", user_id)


def set_step(user_id, step):
    with _WRITE_LOCK, _db() as conn:
        cur = conn.execute('UPDATE users SET survey_step = ? WHERE user_id = ?', (int(step), user_id))
        conn.commit()
        if cur.rowcount == 0:
            logging.getLogger(__name__).warning("set_step: пользователь %s не найден", user_id)


def create_user(user_id):
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    with _WRITE_LOCK, _db() as conn:
        conn.execute(
            'INSERT OR IGNORE INTO users (user_id, survey_step, created_at, week, last_norms_update) VALUES (?, 0, ?, 1, ?)',
            (user_id, now, now)
        )
        conn.commit()


def add_food(user_id, date, dish, calories, protein, fat, carbs, sugar, bad_fat, weight, is_liquid=0, ml=None, salt=0,
             meal_id=None, is_estimated=0, assumptions=None):
    if not is_liquid:
        weight_value = _num(weight, 100)
    else:
        weight_value = _num(weight, _num(ml, 100))
    with _WRITE_LOCK, _db() as conn:
        conn.execute('''
            INSERT INTO food_log (user_id, date, dish, calories, protein, fat, carbs, sugar, bad_fat, weight, is_liquid, ml, salt,
                                  meal_id, is_estimated, assumptions)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (user_id, date, dish or "без названия", int(round(_num(calories))), _num(protein), _num(fat), _num(carbs),
              _num(sugar), _num(bad_fat), weight_value, int(is_liquid or 0),
              int(_num(ml)) if ml is not None else None, _num(salt),
              meal_id, int(is_estimated or 0), assumptions))
        conn.commit()
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def get_day_summary(user_id, date):
    with _db() as conn:
        result = conn.execute('''
            SELECT SUM(calories) as cal, SUM(protein) as prot, SUM(fat) as fat,
                   SUM(carbs) as carb, SUM(sugar) as sug, SUM(bad_fat) as bad_fat, SUM(salt) as salt
            FROM food_log WHERE user_id = ? AND date = ?
        ''', (user_id, date)).fetchone()

    if not result or result['cal'] is None:
        return None

    return {
        "calories": round(_num(result['cal']), 1),
        "protein": round(_num(result['prot']), 1),
        "fat": round(_num(result['fat']), 1),
        "carbs": round(_num(result['carb']), 1),
        "sugar": round(_num(result['sug']), 1),
        "bad_fat": round(_num(result['bad_fat']), 1),
        "salt": round(_num(result['salt']), 1),
    }


def update_last_food(user_id, date, new_dish, calories, protein, fat, carbs, sugar, bad_fat, weight, is_liquid=None, ml=None, salt=0):
    """is_liquid/ml = None означают «не менять»; weight и salt обновляются всегда."""
    with _WRITE_LOCK, _db() as conn:
        row = conn.execute('SELECT id FROM food_log WHERE user_id = ? AND date = ? ORDER BY id DESC LIMIT 1',
                           (user_id, date)).fetchone()
        if not row:
            return
        last_id = row['id']
        if is_liquid is not None:
            conn.execute('''
                UPDATE food_log SET dish = ?, calories = ?, protein = ?, fat = ?, carbs = ?, sugar = ?, bad_fat = ?, weight = ?, is_liquid = ?, ml = ?, salt = ?
                WHERE id = ?
            ''', (new_dish or "без названия", int(round(_num(calories))), _num(protein), _num(fat), _num(carbs), _num(sugar),
                  _num(bad_fat), _num(weight, 100), int(is_liquid or 0),
                  int(_num(ml)) if ml is not None else None, _num(salt), last_id))
        else:
            conn.execute('''
                UPDATE food_log SET dish = ?, calories = ?, protein = ?, fat = ?, carbs = ?, sugar = ?, bad_fat = ?, weight = ?, salt = ?
                WHERE id = ?
            ''', (new_dish or "без названия", int(round(_num(calories))), _num(protein), _num(fat), _num(carbs), _num(sugar),
                  _num(bad_fat), _num(weight, 100), _num(salt), last_id))
        conn.commit()


def delete_last_food(user_id, date):
    """Удаляет последнюю запись за день и возвращает её название (или None)."""
    with _WRITE_LOCK, _db() as conn:
        row = conn.execute('SELECT id, dish FROM food_log WHERE user_id = ? AND date = ? ORDER BY id DESC LIMIT 1',
                           (user_id, date)).fetchone()
        if not row:
            return None
        conn.execute('DELETE FROM food_log WHERE id = ?', (row['id'],))
        conn.commit()
        return row['dish'] or "без названия"


def link_food_to_meal(food_id: int, meal_id: int) -> None:
    """Привязывает старую запись без приёма к созданному приёму (для правки)."""
    with _WRITE_LOCK, _db() as conn:
        conn.execute('UPDATE food_log SET meal_id = ? WHERE id = ?', (meal_id, food_id))
        conn.commit()


def drop_empty_meals(user_id: int) -> None:
    """Удаляет приёмы без позиций (после удаления единственного блюда)."""
    with _WRITE_LOCK, _db() as conn:
        conn.execute(
            "DELETE FROM meals WHERE user_id = ? AND id NOT IN "
            "(SELECT DISTINCT meal_id FROM food_log WHERE meal_id IS NOT NULL)",
            (user_id,),
        )
        conn.commit()


def get_last_food(user_id, date):
    with _db() as conn:
        row = conn.execute('SELECT * FROM food_log WHERE user_id = ? AND date = ? ORDER BY id DESC LIMIT 1',
                           (user_id, date)).fetchone()
    return dict(row) if row else None


def get_last_dish(user_id, date):
    with _db() as conn:
        row = conn.execute('SELECT dish FROM food_log WHERE user_id = ? AND date = ? ORDER BY id DESC LIMIT 1',
                           (user_id, date)).fetchone()
    return row['dish'] if row else None


def add_water(user_id, date, ml):
    amount = int(round(_num(ml)))
    if amount <= 0:
        raise ValueError("Объём воды должен быть больше нуля")
    with _WRITE_LOCK, _db() as conn:
        conn.execute('INSERT INTO water_log (user_id, date, ml) VALUES (?, ?, ?)', (user_id, date, amount))
        conn.commit()


def get_day_liquid(user_id, date):
    with _db() as conn:
        water_row = conn.execute('SELECT SUM(ml) as total FROM water_log WHERE user_id = ? AND date = ?',
                                 (user_id, date)).fetchone()
        food_row = conn.execute('SELECT SUM(ml) as total FROM food_log WHERE user_id = ? AND date = ? AND is_liquid = 1',
                                (user_id, date)).fetchone()
    water_total = _num(water_row['total']) if water_row else 0
    food_total = _num(food_row['total']) if food_row else 0
    return int(water_total + food_total)


def get_water_range(user, norms):
    corrected_weight = norms.get('corrected_weight', norms.get('weight', 70))
    center = int(round(corrected_weight * 25 / 50.0) * 50)
    if center > 3000:
        return 2400, 3000
    low = int(round(center * 0.9 / 50.0) * 50)
    high = min(int(round(center * 1.1 / 50.0) * 50), 3000)
    return low, high


def get_days_since_registration(user_id, utc_offset):
    with _db() as conn:
        row = conn.execute('SELECT created_at FROM users WHERE user_id = ?', (user_id,)).fetchone()
    if not row or not row['created_at']:
        return 0
    try:
        reg_date = datetime.strptime(row['created_at'], '%Y-%m-%d %H:%M:%S').date()
        user_now = (datetime.now(timezone.utc) + timedelta(hours=utc_offset)).date()
        return (user_now - reg_date).days
    except ValueError:
        return 0


def get_unique_food_days(user_id):
    with _db() as conn:
        row = conn.execute('SELECT COUNT(DISTINCT date) as days FROM food_log WHERE user_id = ?', (user_id,)).fetchone()
    return row['days'] if row else 0


def get_unique_food_days_for_week(user_id, days_passed, utc_offset=3):
    """Сколько дней за последние N дней человек вёл дневник.

    Границу считаем в часовом поясе пользователя: date('now') в SQLite — это UTC,
    и вечером по Москве «сегодня» у человека уже наступило, а в UTC ещё нет.
    Из-за этого недельный счёт съезжал на день.
    """
    days_passed = max(1, int(days_passed))
    cutoff = (datetime.now(timezone.utc) + timedelta(hours=utc_offset)
              - timedelta(days=days_passed)).strftime('%Y-%m-%d')
    with _db() as conn:
        row = conn.execute('SELECT COUNT(DISTINCT date) as days FROM food_log WHERE user_id = ? AND date >= ?',
                           (user_id, cutoff)).fetchone()
    return row['days'] if row else 0


def add_weight(user_id, date, weight):
    with _WRITE_LOCK, _db() as conn:
        conn.execute('INSERT INTO weight_log (user_id, date, weight) VALUES (?, ?, ?)',
                     (user_id, date, _num(weight)))
        conn.commit()


def get_last_weight(user_id):
    with _db() as conn:
        row = conn.execute('SELECT weight FROM weight_log WHERE user_id = ? ORDER BY date DESC, id DESC LIMIT 1',
                           (user_id,)).fetchone()
    return row['weight'] if row else None


def get_calories_history(user_id, days=7, utc_offset=3):
    """Записи по дням за последние `days` дней, включая сегодняшний."""
    cutoff = (datetime.now(timezone.utc) + timedelta(hours=utc_offset)
              - timedelta(days=int(days))).strftime('%Y-%m-%d')
    with _db() as conn:
        rows = conn.execute('''
            SELECT date, SUM(calories) as total_cal
            FROM food_log
            WHERE user_id = ? AND date >= ?
            GROUP BY date ORDER BY date ASC
        ''', (user_id, cutoff)).fetchall()
    return [dict(r) for r in rows]


def reset_test(user_id):
    """Полный сброс пользователя для теста: еда, вода, вес, неделя."""
    now_str = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    with _WRITE_LOCK, _db() as conn:
        conn.execute('DELETE FROM food_log WHERE user_id = ?', (user_id,))
        conn.execute('DELETE FROM water_log WHERE user_id = ?', (user_id,))
        conn.execute('DELETE FROM weight_log WHERE user_id = ?', (user_id,))
        conn.execute('UPDATE users SET week = 1, created_at = ?, last_norms_update = ? WHERE user_id = ?',
                     (now_str, now_str, user_id))
        conn.commit()


def log_dialogue(user_id: int, dish: str, question: str, answer: str) -> None:
    """Сохраняет вопрос бота и ответ пользователя, чтобы диалог можно было посмотреть."""
    try:
        with _db() as conn:
            conn.execute(
                "INSERT INTO dialogue_log (user_id, ts, dish, question, answer) VALUES (?, datetime('now','localtime'), ?, ?, ?)",
                (user_id, dish or "", question or "", answer or ""),
            )
            conn.commit()
    except Exception:
        logging.getLogger(__name__).debug("Не удалось записать диалог", exc_info=True)


def get_dialogue(user_id: int, limit: int = 50):
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(
            "SELECT * FROM dialogue_log WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)
        )]


def create_meal(user_id: int, date: str, source_type: str = "text") -> int:
    with _WRITE_LOCK, _db() as conn:
        conn.execute(
            "INSERT INTO meals (user_id, date, source_type, created_at, updated_at) "
            "VALUES (?, ?, ?, datetime('now','localtime'), datetime('now','localtime'))",
            (user_id, date, source_type or "text"),
        )
        conn.commit()
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def touch_meal(meal_id: int) -> None:
    with _WRITE_LOCK, _db() as conn:
        conn.execute("UPDATE meals SET updated_at = datetime('now','localtime') WHERE id = ?", (meal_id,))
        conn.commit()


def get_meal(meal_id: int):
    with _db() as conn:
        row = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
        return dict(row) if row else None


def get_meal_items(meal_id: int):
    with _db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM food_log WHERE meal_id = ? ORDER BY id", (meal_id,)
        )]


def get_last_meal(user_id: int, within_minutes: int = 120):
    """Последний приём пищи, если он обновлялся недавно — к нему можно слать правки."""
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM meals WHERE user_id = ? "
            "AND updated_at >= datetime('now','localtime', ?) ORDER BY id DESC LIMIT 1",
            (user_id, f"-{int(within_minutes)} minutes"),
        ).fetchone()
        return dict(row) if row else None


def replace_meal_items(user_id: int, meal_id: int, date: str, items) -> None:
    """Полная замена позиций приёма пищи (после правки)."""
    with _WRITE_LOCK, _db() as conn:
        conn.execute("DELETE FROM food_log WHERE meal_id = ?", (meal_id,))
        for it in items:
            is_liquid = 1 if it.get("is_liquid") else 0
            weight = _num(it.get("weight"), _num(it.get("ml"), 100))
            conn.execute(
                "INSERT INTO food_log (user_id, date, dish, calories, protein, fat, carbs, sugar, bad_fat, "
                "weight, is_liquid, ml, salt, meal_id, is_estimated, assumptions) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, date, it.get("dish") or "без названия", int(round(_num(it.get("calories")))),
                 _num(it.get("protein")), _num(it.get("fat")), _num(it.get("carbs")),
                 _num(it.get("sugar")), _num(it.get("bad_fat")), weight, is_liquid,
                 int(_num(it.get("ml"))) if it.get("ml") is not None else None,
                 _num(it.get("salt")), meal_id, int(it.get("is_estimated") or 0), it.get("assumptions")),
            )
        conn.execute("UPDATE meals SET updated_at = datetime('now','localtime') WHERE id = ?", (meal_id,))
        conn.commit()


def get_meal_totals(meal_id: int):
    with _db() as conn:
        row = conn.execute(
            "SELECT SUM(calories) cal, SUM(protein) protein, SUM(fat) fat, SUM(carbs) carbs, "
            "SUM(weight) weight FROM food_log WHERE meal_id = ?", (meal_id,)
        ).fetchone()
        return dict(row) if row and row["cal"] is not None else None
