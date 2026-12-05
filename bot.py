import asyncio
import logging
import random
import os
import re
import tempfile
from datetime import datetime, timedelta
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import (
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove,
    InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
)
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
import database
import ai

# фото складываем во временную папку, а не в рабочий каталог
_downloads_dir = os.path.join(tempfile.gettempdir(), "goodkat_photos")

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
INVITE_CODE = os.getenv("INVITE_CODE", "1234")

if not TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN. Положи токен от BotFather в файл .env: BOT_TOKEN=123456:ABC...")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)

if INVITE_CODE == "1234":
    logger.warning("INVITE_CODE не задан в .env — вход открыт по стандартному коду 1234")

bot = Bot(
    token=TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)
dp = Dispatcher()

_user_locks: dict[int, asyncio.Lock] = {}
_help_mode: set[int] = set()
_help_waiting_answer: set[int] = set()
_pending_clarification: dict[int, dict] = {}
_active_meal: dict[int, int] = {}
_fix_target: dict[int, int] = {}  # user_id -> meal_id последнего приёма
_pending_week_end: set[int] = set()
_pending_weekly_weight: set[int] = set()
_pending_weight: set[int] = set()
_pending_weight_recalc: dict[int, float] = {}
_pending_profile_ask: set[int] = set()
_pending_agree: set[int] = set()

# ПЕРЕМЕННЫЕ ДЛЯ МЕНЮ
_pending_menu_mode: dict[int, dict] = {}
_active_menu: dict[int, dict] = {}

# ПЕРЕМЕННЫЕ ДЛЯ ФОТО НАПИТКОВ
_pending_water: set[int] = set()

_no_guilt_shown_today: dict[int, str] = {}

BTN_EAT = "🍽 ЗАПИСАТЬ ЕДУ"
BTN_SUMMARY = "🐾 ИТОГИ ДНЯ"
BTN_HELP = "🐾 КОТИК, ПОДСКАЖИ"
BTN_MENU = "✨ ЗАЙТИ КРАСИВО"
BTN_WATER = "💧 ВОДА"
BTN_KOTIK = "🐾 КОТИК РЯДОМ"
BTN_MENU_SEARCH = "🐾 ПОИЩЕМ ПО МЕНЮ"
BTN_EAT_OUT = "🐾 ПОЕДИМ НЕ ДОМА"
BTN_WEIGHT = "⚖️ МОЙ ВЕС"
BTN_CONTINUE = "➡️ Продолжаем?"
BTN_AGREE = "✅ Согласна / Согласен"
BTN_HELP_YES = "🐾 Да"
BTN_HELP_NO = "😺 Нет"

# Маркеры, по которым понимаем, что ИИ не уверен в напитке
_CONTROL_BUTTONS = (
    BTN_EAT, BTN_HELP, BTN_SUMMARY, BTN_MENU, BTN_WATER,
    BTN_KOTIK, BTN_MENU_SEARCH, BTN_EAT_OUT, BTN_WEIGHT, BTN_CONTINUE,
)


DIARY_HELP_TEXT = (
    "📝 <b>Как вести дневник (это просто!)</b>\n\n"
    "Пиши, что съел и выпил, — как вспомнится. Точность до грамма не нужна:\n"
    "🍲 Борщ с мясом и сметаной 300 г — отлично!\n"
    "🍗 Жареная куриная котлета 100 г и картофельное пюре на молоке 3,2% — прекрасно!\n\n"
    "Можно и покороче:\n"
    "🍎 Яблоко, одно среднее (или 150 г)\n"
    "🥛 Кефир 2,5%, стакан\n"
    "💧 Вода 300 мл (воду просто напиши текстом — кнопка не нужна)\n"
    "☕ Кофе с молоком, без сахара\n\n"
    "А если вес не знаешь — просто скажи «не знаю». Я возьму средний показатель и всё запишу, без лишних вопросов. 💚\n\n"
    "Что-то забыл — не беда, записывай по ходу дня, как удобно.\n\n"
    "📷 Мы только учимся распознавать еду по фото. Если что-то не пойму — уточню, без переживаний."
)
DIARY_HELP_TAIL = "Расскажи, пожалуйста, что ты сегодня уже ел и пил. Поехали! 💚"

def _esc(text) -> str:
    if text is None: return ""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_ALLOWED_TAGS = ("b", "i", "u", "s", "code", "pre", "em", "strong")

def _html_safe(text) -> str:
    """Экранируем всё, что вернул ИИ, но оставляем <b> и <i>.

    Telegram падает с ошибкой, если в HTML-сообщении встретится «&» или «<»
    без экранирования. ИИ такие символы выдаёт регулярно («белки & жиры»,
    «< 10 г»), и сообщение просто не отправлялось.
    """
    safe = _esc(text)
    pattern = r"&lt;(/?)(" + "|".join(_ALLOWED_TAGS) + r")&gt;"
    return re.sub(pattern, r"<\1\2>", safe)


async def _ai(func, *args, **kwargs):
    """Синхронный вызов ИИ — в отдельном потоке.

    Раньше запрос к модели выполнялся прямо в обработчике и на 5-20 секунд
    замораживал ВСЕХ пользователей бота: пока думает один, остальные ждут.
    """
    return await asyncio.to_thread(func, *args, **kwargs)


# блюда, у которых калорийность сильно зависит от состава — их считаем через вопрос
AMBIGUOUS_DISHES = {
    "котлета", "тефтеля", "плов", "шашлык", "гуляш", "шаурма", "салат", "паста",
    "пицца", "каша", "картофель", "пюре", "творог", "суп",
}

_LIQUID_NAMES = {
    "кола", "сок", "пиво", "вино", "крепкое", "вода", "кофе", "чай", "смузи", "кисель",
    "кефир", "молоко", "капучино", "латте", "раф", "американо", "эспрессо", "какао", "бабл ти",
}


SUGAR_DRINKS = (
    "чай", "кофе", "американо", "эспрессо", "капучино", "латте", "раф", "какао",
    "глинтвейн", "сок", "морс", "компот", "кисель", "лимонад", "коктейл", "смузи", "бабл",
    "кола", "пепси", "тоник", "энергетик", "фанта", "спрайт",
)

# напитки, у которых сахар по умолчанию есть — спрашиваем «обычная или Zero»
SWEET_BY_DEFAULT = ("кола", "пепси", "тоник", "энергетик", "фанта", "спрайт")
# основы слов: «кола», «колой», «колы» — одно и то же
SWEET_STEMS = ("кол", "пепси", "тоник", "фант", "спрайт", "энергетик")


def _has_stem(text: str, stems) -> bool:
    """Ищет слово с любым окончанием: «колой» -> основа «кол»."""
    low = (text or "").lower().replace("ё", "е")
    return any(re.search(rf"(?<![а-яё]){st}[а-яё]{{0,3}}(?![а-яё])", low) for st in stems)

# сок: важен не сахар в ложках, а свежевыжатый он или пакетированный
JUICE_WORDS = ("сок", "нектар")
# компот, морс, кисель: либо сладкий, либо без сахара
COMPOTE_WORDS = ("компот", "морс", "кисель")


# крепкое и вино: в смеси с колой это один напиток, а не составное блюдо
ALCOHOL_WORDS = ("виски", "водк", "ром", "джин", "коньяк", "текил", "ликер", "бренди",
                 "самогон", "абсент", "мартини", "шампанск", "вино", "пиво", "спирт")


def _needs_sugar_question(text: str) -> bool:
    """Напиток, про который не сказано про сахар — спрашиваем один раз."""
    low = (text or "").lower().replace("ё", "е")
    if not (any(d in low for d in SUGAR_DRINKS) or _has_stem(low, SWEET_STEMS)):
        return False
    has_amount = bool(re.search(r"\d+\s*(г|гр|грамм|ложк|ч\.?\s*л|ст\.?\s*л|кубик)", low))
    if "без сахар" in low:
        return False
    if "сахар" in low:
        # «с сахаром» без количества — количество всё равно надо спросить
        return not has_amount
    return not any(w in low for w in ("сладк", "несладк", "без добавок", "зеро", "zero", "диетическ"))


def _water_amount(text: str):
    """«вода», «водичка», «стакан воды», «минеральная вода 0,5» → мл, «ask» или None."""
    low = (text or "").lower().replace("ё", "е").strip().rstrip(".!")
    m0 = re.fullmatch(r"(?:выпил[аи]?\s+)?(стакан|бутылк\w*)\s+(?:вод[аы]|водичк[аи])", low)
    if m0:
        return 250 if m0.group(1) == "стакан" else 500
    m = re.fullmatch(
        r"(?:выпил[аи]?|выпито)?\s*(?:(?:минеральн\w*|питьев\w*|чист\w*)\s+)?"
        r"(?:вод[аы]|водичк[аи])(?:\s+(.+))?", low)
    if not m:
        return None
    tail = (m.group(1) or "").strip()
    if not tail:
        return "ask"
    if tail.startswith("с ") or re.search(r"(?:^|\s)и(?:\s|$)", tail):
        return None  # «вода с лимоном», «вода и огурец» — это не просто вода
    if "стакан" in tail and not re.search(r"\d", tail):
        return 250
    if "бутылк" in tail and not re.search(r"\d", tail):
        return 500
    m2 = re.search(r"(\d+(?:[.,]\d+)?)\s*(мл|л|литр\w*)?", tail)
    if not m2:
        return "ask"
    n = float(m2.group(1).replace(",", "."))
    unit = (m2.group(2) or "").lower()
    if not unit and n < 10:
        unit = "л"  # «вода 0,5» — это пол-литра, а не полмиллилитра
    ml = int(round(n * 1000)) if unit.startswith("л") else int(round(n))
    return ml if 0 < ml <= 5000 else None


COFFEE_MILK_WORDS = ("латте", "капучино", "раф", "флэт", "мокка", "маккиато", "кофе с молоком")


_FAT_WORDS = {
    "обезжирен": 0, "без жира": 0, "нулев": 0, "ноль": 0,
    "полтора": 1.5, "полторы": 1.5,
    "три и два": 3.2, "три, два": 3.2, "три с половиной": 3.5,
    "два с половиной": 2.5, "две с половиной": 2.5,
    "один": 1, "одна": 1, "единиц": 1, "два": 2, "две": 2, "три": 3,
    "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10, "пятнадцать": 15, "двадцать": 20,
}


def _parse_fat(text: str):
    """Жирность из свободного ответа: «15%», «один», «три и два», «20 г, 15%»."""
    low = (text or "").lower().replace("ё", "е").strip()

    # 1) процент — самый надёжный
    pct = re.search(r"(\d+(?:[.,]\d+)?)\s*%", low)
    if pct:
        v = float(pct.group(1).replace(",", "."))
        if 0 <= v <= 60:
            return v

    # 2) число без единиц — но не то, что с граммами/миллилитрами
    for m in re.finditer(r"(\d+(?:[.,]\d+)?)(\s*(?:г|гр|грамм\w*|мл))?", low):
        if m.group(2):
            continue
        v = float(m.group(1).replace(",", "."))
        if 0 <= v <= 60:
            return v

    # 3) словами
    for word, value in sorted(_FAT_WORDS.items(), key=lambda kv: -len(kv[0])):
        if word in low:
            return value
    return None


def _drink_fields(text: str, kind: str):
    """Раздельные вопросы про напиток: объём, сахар, молоко — по одному."""
    low = (text or "").lower().replace("ё", "е")
    fields, qs = [], []
    if not _has_volume(text):
        fields.append("volume")
        qs.append("Сколько миллилитров? Например: 250 или 0,5 л.")
    if kind == "sweet":
        fields.append("sugar")
        qs.append("Обычная или Zero?")
    elif kind == "juice":
        fields.append("sugar")
        qs.append("Свежевыжатый или пакетированный?")
    elif kind == "compote":
        fields.append("sugar")
        qs.append("Сладкий или без сахара?")
    elif any(w in low for w in COFFEE_MILK_WORDS):
        # кофе с молоком: сколько молока и какое оно — до вопроса про сахар
        if not ai._milk_amount_given(low):
            fields.append("milk_amount")
            qs.append("Сколько в нём молока — миллилитров или ложек?")
        milk_known = bool(re.search(r"\d+(?:[.,]\d+)?\s*%", low)) or any(
            w in low for w in ("растительн", "овсян", "миндальн", "соев", "кокосов", "безлактоз", "обезжир"))
        if not milk_known:
            fields.append("milk")
            qs.append("Какое молоко — обычное, растительное или безлактозное, и какой жирности?")
        fields.append("sugar")
        if "сахар" in low:
            qs.append("Сколько сахара — ложек или граммов?")
        else:
            qs.append("С сахаром или без? Если с сахаром — сколько ложек или граммов?")
    else:
        fields.append("sugar")
        if "сахар" in low:
            qs.append("Сколько сахара — ложек или граммов?")
        else:
            qs.append("С сахаром или без? Если с сахаром — сколько ложек или граммов?")
    return fields[:4], qs[:4]


def _coffee_milk_nutrition(details: str, vol: int):
    """Кофейные напитки считаем сами: кофе/эспрессо + молоко по жирности (+ сахар, сироп)."""
    low = (details or "").lower().replace("ё", "е")
    if not any(w in low for w in ("кофе", "капучино", "латте", "раф", "флэт", "американо", "эспрессо")):
        return None

    vol = int(vol or 0) or 250
    black = any(w in low for w in ("черн", "американо", "эспрессо")) or "без молока" in low

    _m = ai.milk_amount(low)
    if black:
        milk_ml = 0.0
    elif _m is not None:
        milk_ml = _m
    elif "капучино" in low:
        milk_ml = vol * 0.5
    elif any(w in low for w in ("латте", "раф", "флэт")):
        milk_ml = vol * 0.65
    else:
        milk_ml = min(50.0, vol)  # кофе с молоком «как обычно» — ложка-две
    milk_ml = max(0.0, min(milk_ml, vol))

    fat = None
    mf = re.search(r"(\d+(?:[.,]\d+)?)\s*%", low)
    if mf:
        fat = float(mf.group(1).replace(",", "."))
    plant = any(w in low for w in ("растительн", "овсян", "миндальн", "соев", "кокосов", "безлактоз"))
    if milk_ml <= 0:
        kcal100 = prot100 = fat100 = carb100 = 0.0
    elif fat is not None:
        kcal100 = 33 + fat * 8
        prot100, fat100, carb100 = 3.0, fat, 4.7
    elif plant:
        kcal100, prot100, fat100, carb100 = 50, 1.0, 2.5, 6.5
    else:
        kcal100, prot100, fat100, carb100 = 52, 3.0, 2.5, 4.7

    k = milk_ml / 100.0
    calories = 2.0 * (vol - milk_ml) / 100.0 + kcal100 * k
    protein = prot100 * k
    fat_g = fat100 * k
    carbs = carb100 * k

    m_sug = re.search(r"сахар[а]?\s*(\d+(?:[.,]\d+)?)\s*(г|гр|грамм|ч\.?\s*л|ложк\w*)", low)
    sugar_g = 0.0
    if m_sug:
        n = float(m_sug.group(1).replace(",", "."))
        sugar_g = n if m_sug.group(2).startswith(("г", "гр", "грамм")) else n * 4
        calories += sugar_g * 4
        carbs += sugar_g

    syrup = "сироп" in low and "без сиропа" not in low
    if syrup:
        calories += 60  # два насоса сиропа
        carbs += 15

    if "капучино" in low:
        base = "Капучино"
    elif "латте" in low:
        base = "Латте"
    elif "раф" in low:
        base = "Раф"
    elif "флэт" in low:
        base = "Флэт уайт"
    elif "американо" in low:
        base = "Американо"
    elif "эспрессо" in low:
        base = "Эспрессо"
    else:
        base = "Кофе чёрный" if black else "Кофе с молоком"

    fat_txt = f" {fat:g}%" if (fat is not None and milk_ml > 0) else ""
    dish = f"{base}{fat_txt}"
    if syrup:
        dish += " с сиропом"
    if sugar_g:
        dish += f", сахар {sugar_g:g} г"
    return {"dish": dish, "weight": vol, "calories": int(round(calories)),
            "protein": round(protein, 1), "fat": round(fat_g, 1), "carbs": round(carbs, 1),
            "is_liquid": True, "ml": vol}


def _parse_drink_answer(field: str, answer: str, kind: str) -> str:
    a = (answer or "").lower().replace("ё", "е").strip()

    if field == "volume":
        if any(w in a for w in ("не знаю", "незнаю", "на глаз", "как обычно")):
            return "объём не указан — возьми стандартную порцию"
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(мл|л|литр\w*)", a)
        if m:
            n = float(m.group(1).replace(",", "."))
            if m.group(2).startswith(("л", "литр")):
                return f"{int(round(n * 1000))} мл"
            return f"{int(round(n))} мл"
        m = re.search(r"\b(\d{1,4})\b", a)
        if m:
            return f"{int(m.group(1))} мл"
        return ""

    if field == "sugar":
        if kind == "sweet":
            if any(w in a for w in ("zero", "зеро", "лайт", "диетическ", "без сахар", "нет")):
                return "без сахара (зеро)"
            return "обычная, с сахаром"
        if kind == "juice":
            if any(w in a for w in ("свеж", "фреш")):
                return "свежевыжатый, без добавленного сахара"
            if any(w in a for w in ("без сахар",)):
                return "пакетированный, без добавленного сахара"
            if any(w in a for w in ("пакет", "магазин", "коробк")):
                return "пакетированный, с сахаром"
            return ""
        if kind == "compote":
            if any(w in a for w in ("сладк", "с сахаром")):
                return "сладкий, с сахаром"
            if any(w in a for w in ("без сахар", "нет")):
                return "без сахара"
        if any(w in a for w in ("без сахар", "нет", "неа", "ничего", "просто")):
            return "без сахара"
        spoons = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ложк|ч\.?\s*л)", a)
        if spoons:
            return f"сахар {spoons.group(1).replace(',', '.')} ч.л."
        grams = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:г|гр|грамм)", a)
        if grams:
            return f"сахар {grams.group(1).replace(',', '.')} г"
        bare = re.search(r"\b([1-9])\b", a)
        if bare:
            return f"сахар {bare.group(1)} ч.л."
        return "без сахара"

    if field == "milk_amount":
        if any(w in a for w in ("не знаю", "незнаю", "на глаз", "как обычно")):
            return ""  # количество неизвестно — берём типичное для этого напитка
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(ложк\w*|ст\.?\s*л|ч\.?\s*л|мл|л)", a)
        if m:
            n = float(m.group(1).replace(",", ".")); unit = m.group(2)
            if unit.startswith(("ложк", "ст")):
                return f"молока {int(round(n * 15))} мл"
            if unit.startswith("ч"):
                return f"молока {int(round(n * 5))} мл"
            if unit.startswith("л"):
                return f"молока {int(round(n * 1000))} мл"
            return f"молока {int(round(n))} мл"
        bare = re.search(r"\b(\d{1,4})\b", a)
        if bare:
            return f"молока {int(bare.group(1))} мл"
        return ""

    if field == "milk":
        if any(w in a for w in ("безлактоз", "овсян", "миндальн", "соев", "растительн", "кокосов")):
            return "растительное или безлактозное молоко"
        if "обезжир" in a:
            return "обезжиренное молоко"
        if any(w in a for w in ("обычн", "2,5")):
            return "обычное молоко 2,5%"
        return ""

    return answer


def _has_volume(text: str) -> bool:
    """Назван ли объём/вес: «300», «0,5 л», «стакан», «две чашки»."""
    low = (text or "").lower().replace("ё", "е")
    if re.search(r"\d", low):
        return True
    return any(w in low for w in ("стакан", "чашк", "кружк", "бокал", "рюмк", "стопк", "бутылк", "полтора", "пол литра", "пол-литра"))


def _sugar_kind(text: str) -> str:
    """Какой вопрос уместен: сок / компот / обычная-или-Zero / ложки."""
    low = (text or "").lower().replace("ё", "е")
    if any(w in low for w in JUICE_WORDS):
        return "juice"
    if any(w in low for w in COMPOTE_WORDS):
        return "compote"
    if _has_stem(low, SWEET_STEMS):
        return "sweet"
    return "spoon"


_DRINK_WORDS = ("кофе", "капучино", "латте", "американо", "эспрессо", "флэт", "раф",
                "чай", "сок", "кола", "лимонад", "вода", "вино", "пиво", "компот",
                "коктейль", "какао", "смузи", "бабл", "морс", "квас", "милкшейк")

def _is_drink_name(name: str) -> bool:
    low = (name or "").lower()
    return any(w in low for w in _DRINK_WORDS)

def _fix_menu_variant(v):
    """В варианте не больше одного напитка и без повторов позиций."""
    if not isinstance(v, dict):
        return v
    items = [dict(i) for i in (v.get("items") or []) if isinstance(i, dict)]
    if not items:
        return v
    seen_names, kept, seen_drink = set(), [], False
    for it in items:
        nm = _normalize(it.get("name") or "")
        if not nm or nm in seen_names:
            continue
        if _is_drink_name(nm):
            if seen_drink:
                continue
            seen_drink = True
        seen_names.add(nm)
        kept.append(it)
    if len(kept) == len(items):
        return v
    out = dict(v)
    out["items"] = kept
    out["dish"] = " + ".join(str(i.get("name") or "") for i in kept)
    old_cal = float(v.get("calories") or 0)
    new_cal = sum(float(i.get("calories") or 0) for i in kept)
    out["calories"] = int(round(new_cal))
    # позиции не хранят БЖУ — масштабируем суммарные, чтобы данные не расходились
    if old_cal > 0:
        k = new_cal / old_cal
        for f in ("protein", "fat", "carbs"):
            if v.get(f) is not None:
                out[f] = round(float(v.get(f) or 0) * k, 1)
    return out

def _zone_choice(raw: str):
    """Какой из трёх вариантов выбрал человек: номер, цвет или слово."""
    t = (raw or "").lower().replace("ё", "е").strip()
    if t in ("1", "первый", "первое", "первая"):
        return "green"
    if t in ("2", "второй", "второе", "вторая"):
        return "yellow"
    if t in ("3", "третий", "третье", "третья"):
        return "red"
    if any(w in t for w in ("зелен", "похуден", "худеть")):
        return "green"
    if any(w in t for w in ("желт", "поддерж")):
        return "yellow"
    if any(w in t for w in ("красн", "праздник", "поплотнее")):
        return "red"
    return None


def _zone_text(zone: dict) -> str:
    """«Капучино (140 ккал) + Круасан (320 ккал)» — калории по каждой позиции."""
    parts = []
    for item in (zone.get("items") or []):
        name = (item.get("name") or "").strip()
        if not name:
            continue
        parts.append(f"<b>{_esc(name)}</b> ({int(item.get('calories') or 0)} ккал)")
    if parts:
        out = " + ".join(parts)
        if len(parts) > 1:
            out += f" — всего {int(zone.get('calories') or 0)} ккал"
        return out
    return f"<b>{_esc(zone.get('dish'))}</b> ({int(zone.get('calories') or 0)} ккал)"


def _quick_details(text: str):
    """Если количество уже названо — считаем сразу, без вопросов (BUG-16/17/22)."""
    # вино без типа (сухое/сладкое) сразу не считаем
    if ai.needs_wine_question(text, []):
        return None
    # рецептные блюда («по-французски») считаем через ИИ, а не как ингредиент
    if ai.needs_recipe_question(text, []):
        return None
    # мясо и рыба: без способа приготовления «сразу» не считаем
    if ai.needs_cooking_question(text, []):
        return None
    # молочные: без жирности «сразу» не считаем
    if ai.needs_fat_question(text, []):
        return None
    low = text.lower().replace("ё", "е").strip()
    modifiers = []
    for phrase in ("без сахара", "с сахаром", "без молока", "с молоком", "несладкий",
                   "сладкий", "без сиропа", "с сиропом", "без меда", "с медом"):
        if phrase in low:
            modifiers.append(phrase)
            low = low.replace(phrase, " ")
    low = " ".join(low.split())
    suffix = (", " + ", ".join(modifiers)) if modifiers else ""

    match = re.match(
        r"^(?P<name>[а-яa-z0-9\s\-]+?)\s*(?P<num>\d+(?:[.,]\d+)?)\s*"
        r"(?P<unit>г|гр|грамм\w*|мл|л|литр\w*|шт|штук\w*)?$",
        low,
    )
    if not match:
        return None

    name = match.group("name").strip()
    amount = float(match.group("num").replace(",", "."))
    unit = (match.group("unit") or "").lower()

    key = None
    for candidate in sorted(list(ai.STANDARDS) + list(ai.SIZE_MIDDLE), key=len, reverse=True):
        if candidate.replace("ё", "е") in name:
            key = candidate
            break
    if not key or key in AMBIGUOUS_DISHES:
        return None

    if unit.startswith(("шт", "штук")):
        per = ai.SIZE_MIDDLE.get(key) or ai.STANDARDS.get(key) or 100
        return f"{int(round(amount * per))} г ({amount:g} шт по {per} г)" + suffix

    if unit.startswith(("л", "литр")):
        return f"{int(round(amount * 1000))} мл" + suffix
    if unit.startswith("мл"):
        return f"{int(round(amount))} мл" + suffix
    if unit.startswith(("г", "гр", "грамм")):
        return f"{int(round(amount))} г" + suffix

    # единицы нет: для напитков это мл, для штучных — штуки, иначе граммы
    if key in _LIQUID_NAMES:
        # «2,5» без единицы — это жирность, а не объём; «0,5» — пол-литра
        if "%" in low:
            return None
        if amount < 1:
            return f"{int(round(amount * 1000))} мл" + suffix
        if amount <= 20:
            return None
        return f"{int(round(amount))} мл" + suffix
    if amount <= 10:
        # «яйцо 2», «сырники 3» — это штуки, а не граммы
        per = ai.SIZE_MIDDLE.get(key) or ai.STANDARDS.get(key)
        if per:
            return f"{int(round(amount * per))} г ({amount:g} шт по {per} г)" + suffix
        return None
    return f"{int(round(amount))} г" + suffix


def _merge_component(acc: dict, fd: dict, fallback_name: str = "") -> dict:
    """Складываем компоненты блюда, не теряя «жидкость», объём, сахар и вредные жиры.

    Раньше суммировались только калории/БЖУ/вес/соль, поэтому «виски + кола»
    записывалось как твёрдая еда с нулевым сахаром и без объёма.
    """
    for field in ("calories", "protein", "fat", "carbs", "weight", "salt", "sugar", "bad_fat"):
        acc[field] = acc.get(field, 0) + (fd.get(field, 0) or 0)
    if fd.get("is_liquid"):
        acc["is_liquid"] = True
        acc["ml"] = (acc.get("ml") or 0) + (fd.get("ml") or fd.get("weight") or 0)
    if not isinstance(acc.get("dish"), list):
        acc["dish"] = [acc["dish"]] if acc.get("dish") else []
    acc["dish"].append(fd.get("dish") or fallback_name)
    return acc


def _get_lock(user_id: int) -> asyncio.Lock:
    if user_id not in _user_locks:
        _user_locks[user_id] = asyncio.Lock()
    return _user_locks[user_id]

WEIGHT_DOWN = (
    "🎉 Минус {diff} кг с прошлого раза — и это спокойным шагом, без рывков. Ты молодец! 💚",
    "🎉 Вес пошёл вниз: {diff} кг. Отличная работа — так и держим. 💚",
    "🎉 Есть результат: {diff} кг меньше. Это твой труд, и он виден. 💚",
)
WEIGHT_SAME = (
    "⚖️ Вес тот же, что и в прошлый раз. Это не застой: тело часто держит воду из-за соли, жары, сна или нагрузки. Плавное снижение идёт волнами — через месяц картина будет видна, главное продолжать путь. 💚",
    "⚖️ Цифра не изменилась — и это нормально. Вес колеблется из-за воды и соли, а жир уходит медленнее, чем хочется. Через месяц результат будет заметен, просто продолжаем. 💚",
)
WEIGHT_UP = (
    "⚖️ Небольшой плюс — чаще всего это вода и соль, а не жир: так тело реагирует на солёное, недосып или нагрузку. Это не катастрофа и не откат. Идём плавно, результат будет через месяц, главное — продолжать. 💚",
    "⚖️ Плюс на весах — почти всегда вода, особенно после солёного или тяжёлого дня. Жир так быстро не приходит, это не катастрофа и не откат. Не ругаем себя, продолжаем спокойно: через месяц увидим настоящую динамику. 💚",
)


async def _send_weight_result(message: types.Message, user: dict, weight: float, prev_weight):
    if prev_weight is None:
        await message.answer(
            f"⚖️ Записал вес: {weight:g} кг. Буду сравнивать со следующим взвешиванием. 💚",
            reply_markup=_main_menu_keyboard(user))
        return

    if not user.get("weight"):
        database.save_answer(message.from_user.id, "weight", weight)
        await message.answer(
            f"⚖️ Записал вес: {weight:g} кг. Теперь он будет стартовым для расчётов. 💚",
            reply_markup=_main_menu_keyboard(database.get_user(message.from_user.id)))
        return

    diff = round(weight - prev_weight, 1)
    if diff <= -0.1:
        text = random.choice(WEIGHT_DOWN).format(diff=f"{abs(diff):g}".replace(".", ","))
        _pending_weight_recalc[message.from_user.id] = weight
        text += "\n\nПересчитать нормы под новый вес? Напиши «да» или «нет»."
    elif diff >= 0.1:
        text = random.choice(WEIGHT_UP)
    else:
        text = random.choice(WEIGHT_SAME)

    await message.answer(text, reply_markup=_main_menu_keyboard(user))


def _main_menu_keyboard(user: dict) -> ReplyKeyboardMarkup:
    buttons = [[KeyboardButton(text=BTN_EAT)]]
    buttons.append([KeyboardButton(text=BTN_KOTIK)])
    buttons.append([KeyboardButton(text=BTN_MENU)])

    return ReplyKeyboardMarkup(
        keyboard=buttons,
        resize_keyboard=True, is_persistent=True,
    )

def _continue_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_CONTINUE)]], resize_keyboard=True, is_persistent=True)

def _agree_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_AGREE)]], resize_keyboard=True, is_persistent=True)

def _timezone_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="UTC+2 (Калининград)")], [KeyboardButton(text="UTC+3 (Москва, Питер)")],
            [KeyboardButton(text="UTC+4 (Самара, Ижевск)")], [KeyboardButton(text="UTC+5 (Екатеринбург, Ташкент)")],
            [KeyboardButton(text="UTC+6 (Омск, Астана)")], [KeyboardButton(text="UTC+7 (Новосибирск, Красноярск)")],
        ],
        resize_keyboard=True, is_persistent=True,
    )

def _food_inline_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Исправить", callback_data="fix_last")],
        [InlineKeyboardButton(text="🗑 Убрать из дневника", callback_data="delete_last")]
    ])

def _menu_inline_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🐾 Поищем по меню", callback_data="menu_build")],
        [InlineKeyboardButton(text="🍽 Иду в ресторан", callback_data="menu_restaurant")]
    ])

def _help_yes_no_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=BTN_HELP_YES, callback_data="help_yes"),
         InlineKeyboardButton(text=BTN_HELP_NO, callback_data="help_no")]
    ])

def _calc_norms(user: dict) -> dict:
    weight = float(user['weight']) if user and user.get('weight') else 70.0
    height = user.get('height') if user and user.get('height') else 170
    age = user.get('age') if user and user.get('age') else 30
    gender = user.get('gender') if user and user.get('gender') else 'Ж'
    lifestyle = (user.get('lifestyle') or 'умеренный').lower()

    if gender == "М": bmr = (10 * weight) + (6.25 * height) - (5 * age) + 5
    else: bmr = (10 * weight) + (6.25 * height) - (5 * age) - 161

    if "сидяч" in lifestyle: mult = 1.2
    elif "актив" in lifestyle: mult = 1.55
    else: mult = 1.375

    support_center = int(bmr * mult)
    support_low = int(round((support_center - 100) / 50.0) * 50)
    support_high = int(round((support_center + 100) / 50.0) * 50)
    loss_center = max(support_center - 400, 1500 if gender == "М" else 1200)
    loss_low = int(round((loss_center - 100) / 50.0) * 50)
    loss_high = int(round((loss_center + 100) / 50.0) * 50)

    ideal_weight = height - (100 if gender == "М" else 110)
    corrected_weight = ideal_weight + (weight - ideal_weight) * 0.25
    prot_center = corrected_weight * 1.2
    prot_low, prot_high = int(prot_center * 0.9), int(prot_center * 1.1)

    norms = {"support_low": support_low, "support_high": support_high, "loss_low": loss_low, "loss_high": loss_high,
             "protein_low": prot_low, "protein_high": prot_high, "weight": weight, "corrected_weight": corrected_weight}
    water_low, water_high = database.get_water_range(user, norms)
    norms['water_low'], norms['water_high'] = water_low, water_high
    return norms

def _calc_percent(current, target):
    if not target or target == 0:
        return 0
    return max(0, int(round((current / target) * 100)))

def _calc_percent_range(current, low, high):
    """Процент от диапазона: сначала к верхней границе, потом к нижней (23–24 %)."""
    return f"{_calc_percent(current, max(low, high))}–{_calc_percent(current, min(low, high))}"

def _normalize(text: str) -> str:
    """Нормализация для сверки блюд: без кавычек, регистра, ё/е, лишних пробелов."""
    if not text:
        return ""
    t = str(text).lower().strip()
    t = t.replace("ё", "е")
    t = re.sub(r"[«»\"'`„“”]", "", t)
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"[,;.!?]+$", "", t).strip()
    return t

SUMMARY_FALLBACKS = {
    "little": "Записей пока мало — оценивать день не берусь. Если что-то ещё было, спокойно допиши. 💚",
    "loss": "Хороший день: ты в своём диапазоне, без надрыва. Продолжаем мягко. 💚",
    "between": "Чуть плотнее, чем для снижения, но это нормально: продолжаем худеть, просто не так быстро. 💚",
    "support": "Достойный результат: при таком подходе вес точно не набирается. 💚",
    "over": "Это результаты одного дня. Завтра вернёмся к привычному порядку — без вины и запретов. 💚",
}
SUMMARY_ACCENTS = ("белок", "вода", "ритм", "лёгкость", "завтра")


_PROFILE_QUESTIONS = {
    "gender": "🐾 Для расчётов мне нужно знать твой пол. Напиши <b>М</b> или <b>Ж</b>.",
    "height": "А какой у тебя рост в см? (например, 170)",
    "weight": "Теперь вес в кг — можно с дробной частью (например, 70.5).",
    "lifestyle": ("Как обычно проходит твой день?\n"
                  "1️⃣ Больше сижу (работа за компьютером, машина)\n"
                  "2️⃣ Двигаюсь умеренно (прогулки, домашние дела)\n"
                  "3️⃣ Много двигаюсь (активная работа, спорт)\n\n"
                  "Напиши 1, 2 или 3. 💚"),
}


def _missing_profile(user) -> list:
    if not user:
        return ["gender", "height", "weight", "lifestyle"]
    return [f for f in ("gender", "height", "weight", "lifestyle") if not user.get(f)]


async def _send_day_summary(message: types.Message, user_id: int):
    user = database.get_user(user_id)
    today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3))
    summary = database.get_day_summary(user_id, today_str)
    liquid_total = database.get_day_liquid(user_id, today_str)

    if summary is None and liquid_total == 0:
        await message.answer("Сегодня ты еще ничего не записывал. Присылай, что съел!")
        return

    missing = _missing_profile(user)
    day_cal = int(summary['calories']) if summary else 0
    if missing:
        day_prot = summary['protein'] if summary else 0
        day_fat = summary['fat'] if summary else 0
        day_carb = summary['carbs'] if summary else 0
        _pending_profile_ask.add(user_id)
        await message.answer(
            f"🐾 <b>Твои итоги дня:</b>\n"
            f"🔥 Калории: {day_cal} ккал\n"
            f"🥩 Белок: {day_prot:g} г\n"
            f"🍞 Жиры: {day_fat:g} г · Углеводы: {day_carb:g} г\n"
            f"💧 Жидкость: {liquid_total} мл\n\n"
            "Пока не хватает данных профиля (пол, рост, вес, активность), поэтому не берусь оценивать день — "
            "иначе цифры будут неточными. Заполним? Напиши «да».",
            reply_markup=_main_menu_keyboard(user))
        return

    norms = _calc_norms(user)
    day_prot = summary['protein'] if summary else 0
    day_fat = summary['fat'] if summary else 0
    day_carb = summary['carbs'] if summary else 0

    # «очень мало»: 1300 ккал для женщин, 1500 для мужчин
    little_limit = 1500 if (user.get('gender') or 'Ж') == 'М' else 1300
    if day_cal < little_limit:
        stage = "little"
    elif day_cal <= norms['loss_high']:
        stage = "loss"
    elif day_cal < norms['support_low']:
        stage = "between"
    elif day_cal <= norms['support_high']:
        stage = "support"
    else:
        stage = "over"

    # каждый раз новый акцент — тексты не повторяются от нажатия к нажатию
    accent = random.choice(SUMMARY_ACCENTS)
    low_protein = day_prot < norms['protein_low']
    low_water = liquid_total < norms['water_low']
    ai_text = await _ai(ai.generate_day_summary, user, summary, liquid_total,
                        stage, accent, low_protein, low_water)
    if not ai_text:
        ai_text = SUMMARY_FALLBACKS[stage]

    text = (
        f"🐾 <b>Твои итоги дня:</b>\n"
        f"🔥 Калории: {day_cal} ккал — {round(day_cal / norms['support_high'] * 100)}% от поддержания\n"
        f"🥩 Белок: {day_prot:g} г\n"
        f"🍞 Жиры: {day_fat:g} г · Углеводы: {day_carb:g} г\n"
        f"💧 Жидкость: {liquid_total} мл\n\n"
        f"{_html_safe(ai_text)}"
    )
    await message.answer(text, reply_markup=_main_menu_keyboard(user))

# ==================== ОБРАБОТЧИКИ КНОПОК МЕНЮ (INLINE) ====================

@dp.callback_query(F.data == "menu_build")
async def cb_menu_build(callback: CallbackQuery):
    user_id = callback.from_user.id
    _pending_menu_mode[user_id] = {"waiting": True}
    await callback.message.edit_text("Пришли меню (фото или текстом), и я подскажу, что выбрать. Соберу для тебя вкусный и удобный вариант, глядя на твои цифры. Без запретов, просто чтобы ты видел картину. 💚")
    await callback.answer()

@dp.callback_query(F.data == "menu_restaurant")
async def cb_menu_restaurant(callback: CallbackQuery):
    await callback.message.edit_text("Ой, эту кнопку мы ещё пилим! 🐾 Бот пока не умеет искать меню по названию заведения. Но мы работаем над этим с утра до ночи и скоро настроим. А пока — просто нажми «Собери меню» или пришли фото меню, и я помогу сориентироваться!")
    await callback.answer()

# ==================== ОБРАБОТЧИКИ КНОПОК ДА/НЕТ В ПОМОЩИ ====================

@dp.callback_query(F.data == "help_yes")
async def cb_help_yes(callback: CallbackQuery):
    user_id = callback.from_user.id
    _help_waiting_answer.discard(user_id)
    await callback.message.edit_text("🐾 Ушки на макушке, слушаю 💚")
    await callback.answer()

@dp.callback_query(F.data == "help_no")
async def cb_help_no(callback: CallbackQuery):
    user_id = callback.from_user.id
    _help_waiting_answer.discard(user_id)
    _help_mode.discard(user_id)
    user = database.get_user(user_id)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.debug("Не удалось убрать кнопки", exc_info=True)
    await callback.message.answer("😺 Хорошо, возвращаемся к записи еды. Присылай, что съел — текстом или фото.",
                                  reply_markup=_main_menu_keyboard(user))
    await callback.answer()

# ==================== СТАРЫЕ ОБРАБОТЧИКИ ====================

def _day_summary_lines(user_id: int, today_str: str, user: dict) -> str:
    """Сводка за день в том же виде, что и после записи еды."""
    norms = _calc_norms(user)
    summary = database.get_day_summary(user_id, today_str)
    liquid_total = database.get_day_liquid(user_id, today_str)

    day_cal = int(summary['calories']) if summary else 0
    day_prot = summary['protein'] if summary else 0
    day_fat = summary['fat'] if summary else 0
    day_carb = summary['carbs'] if summary else 0

    if day_cal == 0:
        return "📊 <b>За сегодня:</b> пока пусто"

    if user.get('week', 1) == 1:
        return (f"📊 <b>За сегодня:</b> {day_cal} ккал | Б {day_prot} / Ж {day_fat} / У {day_carb}\n"
                f"💧 Жидкость: {liquid_total} мл")

    target_cal = norms['loss_high']
    target_prot = norms['protein_high']
    target_water = norms['water_high']
    return (f"📊 <b>За сегодня:</b> {day_cal} ккал из {norms['loss_low']}–{norms['loss_high']}"
            f" · {round(day_cal / norms['support_high'] * 100)}% от поддержания\n"
            f"🥩 Белок: {day_prot} из {target_prot} г\n"
            f"💧 Жидкость: {liquid_total} из {target_water} мл")


@dp.callback_query(F.data == "delete_last")
async def cb_delete_last(callback: CallbackQuery):
    user_id = callback.from_user.id
    user = database.get_user(user_id)
    today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3))

    removed = database.delete_last_food(user_id, today_str)
    if not removed:
        await callback.message.answer("Не нашёл последнюю запись за сегодня.")
        await callback.answer()
        return

    database.drop_empty_meals(user_id)
    _active_meal.pop(user_id, None)
    _fix_target.pop(user_id, None)

    text = f"🗑 Запись удалена: <b>{_esc(removed)}</b>"
    try:
        await callback.message.edit_text(text, reply_markup=None)
    except Exception:
        logger.debug("Не удалось отредактировать сообщение об удалении", exc_info=True)
        await callback.message.answer(text)
    await callback.answer()

async def cb_sugar(callback: CallbackQuery):
    user_id = callback.from_user.id
    pending = _pending_clarification.get(user_id)
    if not pending or not pending.get("sugar"):
        await callback.answer("Это уже неактуально")
        return

    values = {
        "sugar_0": "без сахара",
        "sugar_1": "1 ложка сахара",
        "sugar_2": "2 ложки сахара",
        "sugar_yes": "обычная, с сахаром",
        "sugar_zero": "без сахара (зеро)",
        "sugar_fresh": "свежевыжатый, без добавленного сахара",
        "sugar_pack": "пакетированный, с сахаром",
        "sugar_sweet": "сладкий, с сахаром",
    }
    value = values.get(callback.data)
    if not value:
        await callback.answer("Это уже неактуально")
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.debug("Не удалось убрать кнопки сахара", exc_info=True)

    user = database.get_user(user_id) or {}
    today_str = database._get_user_date(user_id, (user.get("utc_offset") or 3))
    await _handle_clarification_answer(callback.message, user_id, value, today_str)
    await callback.answer()


@dp.callback_query(F.data.in_({"sugar_0", "sugar_1", "sugar_2", "sugar_yes", "sugar_zero",
                               "sugar_fresh", "sugar_pack", "sugar_sweet"}))
async def cb_sugar_router(callback: CallbackQuery):
    await cb_sugar(callback)


@dp.callback_query(F.data.in_({"photo_yes", "photo_no"}))
async def cb_photo_confirm(callback: CallbackQuery):
    user_id = callback.from_user.id
    answer = "да" if callback.data == "photo_yes" else "нет"
    user = database.get_user(user_id)
    today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3) if user else 3)
    await callback.answer()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _handle_clarification_answer(callback.message, user_id, answer, today_str)


@dp.callback_query(F.data == "kotik_help")
async def cb_kotik_help(callback: CallbackQuery):
    user_id = callback.from_user.id
    _help_mode.add(user_id)
    _active_menu.pop(user_id, None)
    _pending_menu_mode.pop(user_id, None)
    await callback.answer()
    await callback.message.answer("Я тут! Спрашивай, что тебя интересует про еду или питание. 💚")


@dp.callback_query(F.data == "kotik_summary")
async def cb_kotik_summary(callback: CallbackQuery):
    await callback.answer()
    await _send_day_summary(callback.message, callback.from_user.id)


@dp.callback_query(F.data == "kotik_weight")
async def cb_kotik_weight(callback: CallbackQuery):
    user_id = callback.from_user.id
    _pending_weight.add(user_id)
    _pending_clarification.pop(user_id, None)
    _pending_menu_mode.pop(user_id, None)
    user = database.get_user(user_id)
    await callback.answer()
    await callback.message.answer(
        "⚖️ Напиши текущий вес в кг — например, 92,5. Сравню с прошлым и скажу, что происходит. 💚",
        reply_markup=_main_menu_keyboard(user) if user else None)


@dp.callback_query(F.data == "go_menu_search")
async def cb_go_menu_search(callback: CallbackQuery):
    _pending_menu_mode[callback.from_user.id] = {"waiting": True}
    await callback.answer()
    await callback.message.answer(
        "🐾 Пришли меню (фото или текстом) — подскажу, что выбрать под твои цифры. "
        "Без запретов, просто чтобы ты видел картину. 💚")


@dp.callback_query(F.data == "go_eat_out")
async def cb_go_eat_out(callback: CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "🐾 Пока не умею искать меню по названию заведения — эту кнопку мы ещё делаем. "
        "А если пришлёшь фото меню или напишешь блюда текстом, я помогу сориентироваться прямо сейчас.")


@dp.callback_query(F.data == "fix_last")
async def cb_fix_last(callback: CallbackQuery):
    user_id = callback.from_user.id
    user = database.get_user(user_id)
    today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3))

    last = database.get_last_meal(user_id, within_minutes=24 * 60)
    if not last:
        # старая запись без приёма — заводим приём и привязываем её
        lf = database.get_last_food(user_id, today_str)
        if lf:
            mid = database.create_meal(user_id, lf.get("date") or today_str, "text")
            database.link_food_to_meal(lf["id"], mid)
            last = database.get_meal(mid)
    if not last:
        await callback.message.answer("Не нашёл запись за сегодня. Напиши, что записать?")
        await callback.answer()
        return

    _fix_target[user_id] = last["id"]
    _active_meal[user_id] = last["id"]
    _active_menu.pop(user_id, None)
    _pending_menu_mode.pop(user_id, None)
    _pending_water.discard(user_id)
    _pending_clarification.pop(user_id, None)

    items = database.get_meal_items(last["id"])
    names = ", ".join(i["dish"] for i in items)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        f"✏️ Правим: <b>{_esc(names)}</b>\n"
        "Напиши, что поменять — например: «это 100 г», «добавь майонез», «убери хлеб».",
        reply_markup=_main_menu_keyboard(user) if user else None,
    )
    await callback.answer()

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    user = database.get_user(user_id)
    if user is None:
        await message.answer("Привет! Мы ещё в стадии теста, поэтому введи код-приглашение — без него пользоваться ботом не получится. 🐾")
        return
    step = user['survey_step']
    if step == 99:
        await message.answer("🐾 Мы уже говорили про возраст. Когда тебе исполнится 18, будем рады познакомиться поближе!")
    elif step == 0:
        database.set_step(user_id, 1)
        await message.answer("Давай познакомимся. Как тебя зовут?")
    elif step < 10:
        await message.answer("Мы не закончили знакомство. Продолжим? Напиши любое сообщение.")
    else:
        await message.answer("Привет! Присылай, что съел.", reply_markup=_main_menu_keyboard(user))

@dp.message(Command("reset_test"))
async def cmd_reset_test(message: types.Message):
    user_id = message.from_user.id
    if not database.get_user(user_id):
        await message.answer("Сначала /start.")
        return
    try:
        database.reset_test(user_id)
    except Exception:
        logger.exception("reset_test: сброс пользователя %s не удался", user_id)
        await message.answer("Не смог сбросить — попробуй ещё раз.")
        return
    database.set_step(user_id, 10)
    _help_mode.discard(user_id)
    _help_waiting_answer.discard(user_id)
    _pending_clarification.pop(user_id, None)
    _pending_week_end.discard(user_id)
    _pending_weekly_weight.discard(user_id)
    _pending_agree.discard(user_id)
    _no_guilt_shown_today.pop(user_id, None)
    _active_menu.pop(user_id, None)
    _pending_menu_mode.pop(user_id, None)
    _pending_water.discard(user_id)
    await message.answer("🧹 Тест сброшен. Всё удалено. Ты на первой неделе.", reply_markup=_main_menu_keyboard(database.get_user(user_id)))

@dp.message()
async def handle_message(message: types.Message):
    async with _get_lock(message.from_user.id):
        await _handle_message_locked(message)

async def _handle_message_locked(message: types.Message):
    user_id = message.from_user.id
    user = database.get_user(user_id)
    text = message.text.strip() if message.text else ""
    text_lower = text.lower()
    try:
        logger.info("Сообщение от %s: %r", user_id, text[:300])
    except Exception:
        pass

    if user is None:
        if text == INVITE_CODE:
            database.create_user(user_id)
            database.set_step(user_id, 1)
            await message.answer("Код верный! Давай познакомимся. Как тебя зовут?")
        else:
            await message.answer("Код не подошёл. Попробуй ещё раз — без кода пользоваться ботом не получится. 🐾")
        return

    if user_id in _pending_agree:
        if text == BTN_AGREE:
            _pending_agree.discard(user_id)
            await message.answer("🐾 Давай сверим часы, чтобы я понимал твой день. Выбери свой часовой пояс:", reply_markup=_timezone_keyboard())
            database.set_step(user_id, 35)
        else:
            await message.answer("Нажми, пожалуйста, кнопку ниже — без этого дальше не получится. 🐾", reply_markup=_agree_keyboard())
        return

    if user['survey_step'] == 35:
        tz_map = {"UTC+2 (Калининград)": 2, "UTC+3 (Москва, Питер)": 3, "UTC+4 (Самара, Ижевск)": 4, "UTC+5 (Екатеринбург, Ташкент)": 5, "UTC+6 (Омск, Астана)": 6, "UTC+7 (Новосибирск, Красноярск)": 7}
        if text in tz_map:
            database.save_answer(user_id, "utc_offset", tz_map[text])
            database.set_step(user_id, 3)
            await message.answer(
                "Отлично, часы сверены! Теперь я знаю твой часовой пояс. ⏰\n\n"
                "🐾 У нас есть два пути:\n\n"
                "1️⃣ <b>Неделя привычек</b> (рекомендовано) — мягкий старт. Семь дней просто записываем еду и напитки.\n\n"
                "2️⃣ <b>Полная программа</b> — сразу настроим ориентиры для снижения веса.\n\n"
                "Напиши 1 или 2.", reply_markup=ReplyKeyboardRemove()
            )
        else:
            await message.answer("Пожалуйста, выбери пояс из кнопок ниже.", reply_markup=_timezone_keyboard())
        return

    if user_id in _pending_weekly_weight:
        weight = _parse_weight(text)
        if weight is None:
            await message.answer("Пожалуйста, напиши вес цифрами (например: 75 или 75.5).")
            return
        _pending_weekly_weight.discard(user_id)
        today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3))
        database.add_weight(user_id, today_str, weight)
        database.save_answer(user_id, "week", user.get('week', 1) + 1)
        await message.answer(f"⚖️ Вес записан: {weight} кг. Нормы обновим раз в 3 недели. Продолжаем!", reply_markup=_main_menu_keyboard(database.get_user(user_id)))
        return

    # «Мой вес»: сравнение и мягкий комментарий
    if user_id in _pending_weight and text in _CONTROL_BUTTONS and text != BTN_WEIGHT:
        _pending_weight.discard(user_id)

    if user_id in _pending_weight:
        weight = _parse_weight(text)
        if weight is None:
            await message.answer("Напиши, пожалуйста, вес цифрами — например 92,5. 💚")
            return
        _pending_weight.discard(user_id)
        today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3))
        prev_weight = database.get_last_weight(user_id)
        if prev_weight is None and user.get('weight'):
            prev_weight = float(user['weight'])
        database.add_weight(user_id, today_str, weight)
        await _send_weight_result(message, user, weight, prev_weight)
        return

    # пересчёт норм после снижения веса
    _answer = text.strip().lower()
    if user_id in _pending_weight_recalc:
        if _answer in ("да", "ага", "угу", "конечно", "давай", "пересчитай", "пересчитать"):
            new_weight = _pending_weight_recalc.pop(user_id)
            database.save_answer(user_id, "weight", new_weight)
            user = database.get_user(user_id)
            norms = _calc_norms(user)
            await message.answer(
                f"🐾 Готово, нормы обновил под вес {new_weight:g} кг:\n"
                f"🔥 Поддержание: {norms['support_low']}–{norms['support_high']} ккал\n"
                f"🎯 Снижение: {norms['loss_low']}–{norms['loss_high']} ккал\n\n"
                "Продолжаем спокойным шагом. 💚",
                reply_markup=_main_menu_keyboard(user))
            return
        if _answer in ("нет", "не", "неа", "оставь", "не надо"):
            _pending_weight_recalc.pop(user_id)
            await message.answer("Хорошо, оставил нормы как есть. 💚", reply_markup=_main_menu_keyboard(user))
            return
        _pending_weight_recalc.pop(user_id)

    if user_id in _pending_profile_ask:
        low = text.strip().lower()
        if low in ("да", "ага", "угу", "давай", "конечно", "ок"):
            _pending_profile_ask.discard(user_id)
            database.set_step(user_id, 4)
            await message.answer(_PROFILE_QUESTIONS["gender"])
            return
        if low in ("нет", "не", "потом", "не сейчас"):
            _pending_profile_ask.discard(user_id)
            await message.answer("Хорошо, пока просто записываем без оценки. Когда захочешь — нажми «Итоги дня» и скажи «да». 💚")
            return
        _pending_profile_ask.discard(user_id)

    step = user['survey_step']
    if step < 10:
        await _handle_survey(message, user, user_id, text, step)
        return
    if step == 99:
        await message.answer("🐾 Мы уже говорили про возраст.")
        return
    if user_id in _pending_week_end:
        if text == BTN_CONTINUE:
            _pending_week_end.discard(user_id)
            database.set_step(user_id, 4)
            database.save_answer(user_id, "week", 2)
            await message.answer("🐾 <b>Первая неделя позади!</b>\n\nОтлично, теперь давай настроим твои ориентиры. Задам несколько вопросов. 💚", reply_markup=ReplyKeyboardRemove())
            await message.answer("🐾 Для расчётов мне нужно знать твой пол. Напиши <b>М</b> или <b>Ж</b>.")
            return
        await message.answer("Жми «Продолжаем?».", reply_markup=_continue_keyboard())
        return

    if step == 10:
        await _handle_work(message, user_id, text)

async def _handle_survey(message, user, user_id, text, step):
    if step == 1:
        database.save_answer(user_id, "name", text)
        database.set_step(user_id, 2)
        await message.answer("Сколько тебе лет?")
    elif step == 2:
        if not text.isdigit():
            await message.answer("Цифрами, пожалуйста.")
            return
        age = int(text)
        if age < 18:
            if user.get('age_attempts', 0) >= 1:
                await message.answer("🐾 <b>Давай немного подождём!</b>\n\nGOODKAT AI доступен с 18 лет. Береги себя! 🐾💚")
                database.set_step(user_id, 99)
                return
            database.save_answer(user_id, "age_attempts", 1)
            await message.answer("Точно? Введи возраст еще раз.")
            return
        database.save_answer(user_id, "age", age)
        database.set_step(user_id, 3)
        _pending_agree.add(user_id)
        await message.answer(
            "💚 <b>Пара важных слов перед началом</b>\n\n"
            "Забота о себе — это здорово и важно в любом возрасте. Я очень хочу помочь тебе на этом пути.\n\n"
            "Но чтобы наше путешествие было безопасным: если у тебя есть хронические заболевания, особенности здоровья или ты ждешь малыша — пожалуйста, сначала посоветуйся с врачом.\n\n"
            "Я берегу твое здоровье, ведь оно важнее любых цифр. 🐾",
            reply_markup=_agree_keyboard()
        )
    elif step == 3:
        if text == "1":
            database.set_step(user_id, 10)
            database.save_answer(user_id, "week", 1)
            await message.answer(
                "🐾 <b>НЕДЕЛЯ ПРИВЫЧЕК</b>\n\n"
                "7 дней, чтобы лучше узнать себя. Ты будешь рассказывать мне о своём питании, а я помогу всё записать.\n\n"
                + DIARY_HELP_TEXT + "\n\n" + DIARY_HELP_TAIL,
                reply_markup=_main_menu_keyboard(database.get_user(user_id))
            )
        elif text == "2":
            database.set_step(user_id, 4)
            await message.answer(
                "🐾 <b>ПОЛНАЯ ПРОГРАММА</b>\n\n"
                "Отлично, идём настраиваться! Задам несколько коротких вопросов.\n\n"
                "———\n\n"
                "🐾 Для расчётов мне нужно знать твой пол. Напиши <b>М</b> или <b>Ж</b>."
            )
        else:
            await message.answer("Напиши <b>1</b> или <b>2</b>.")
    elif step == 4:
        if text.upper() not in ["М", "Ж"]:
            await message.answer("Пожалуйста, напиши <b>М</b> или <b>Ж</b>. 🙏")
            return
        database.save_answer(user_id, "gender", text.upper())
        database.set_step(user_id, 5)
        await message.answer("Спасибо! А какой у тебя рост в см? (например, 170)")
    elif step == 5:
        if not text.isdigit():
            await message.answer("Напиши, пожалуйста, рост цифрами — например, 170. 🙂")
            return
        database.save_answer(user_id, "height", int(text))
        database.set_step(user_id, 6)
        await message.answer("Записал. Теперь вес в кг — можно с дробной частью (например, 70.5).")
    elif step == 6:
        weight = _parse_weight(text)
        if weight is None:
            await message.answer("Напиши, пожалуйста, вес цифрами — например, 70 или 70.5. 🙂")
            return
        database.save_answer(user_id, "weight", weight)
        today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3))
        database.add_weight(user_id, today_str, weight)
        database.set_step(user_id, 7)
        await message.answer(
            "🐾 Нам остался последний шаг, чтобы посчитать твои нормы.\n\n"
            "Как обычно проходит твой день?\n"
            "1️⃣ Больше сижу (работа за компьютером, машина)\n"
            "2️⃣ Двигаюсь умеренно (прогулки, домашние дела)\n"
            "3️⃣ Много двигаюсь (активная работа, спорт)\n\n"
            "Напиши 1, 2 или 3. 💚"
        )
    elif step == 7:
        mapping = {"1": "сидячий", "2": "умеренный", "3": "активный"}
        if text not in mapping:
            await message.answer("Напиши, пожалуйста, <b>1</b>, <b>2</b> или <b>3</b>. 🙂")
            return
        database.save_answer(user_id, "lifestyle", mapping[text])
        database.set_step(user_id, 9)
        database.save_answer(user_id, "week", 2)
        await _show_norms_and_finish(message, user_id)

async def _show_norms_and_finish(message: types.Message, user_id: int):
    user = database.get_user(user_id)
    norms = _calc_norms(user)
    database.set_step(user_id, 10)
    database.save_answer(user_id, "last_norms_update", datetime.now().strftime('%Y-%m-%d %H:%M:%S'))

    text_result = (
        "🐾 <b>Теперь у нас есть важные ориентиры!</b>\n\n"
        f"🔥 <b>Чтобы вес оставался примерно таким же</b> — около <b>{norms['support_low']}–{norms['support_high']}</b> ккал в день.\n\n"
        f"🎯 <b>Если хочется немного снизить вес</b> — попробуем диапазон <b>{norms['loss_low']}–{norms['loss_high']}</b> ккал в день.\n\n"
        f"🥚 <b>Белок</b> — примерно <b>{norms['protein_low']}–{norms['protein_high']}</b> г в день.\n\n"
        f"💧 <b>Жидкость</b> — около <b>{norms['water_low']}–{norms['water_high']}</b> мл.\n\n"
        "🧂 <b>Соль</b> — ориентир около <b>5 г</b> в день.\n\n"
        "Будем разбираться во всём постепенно, шаг за шагом. 💚"
    )
    await message.answer(text_result)

    await asyncio.sleep(1)
    await message.answer(DIARY_HELP_TEXT + "\n\n" + DIARY_HELP_TAIL, reply_markup=_main_menu_keyboard(user))

THANKS_WORDS = ("спасибо", "благодарю", "спс", "thanks")
GREET_WORDS = ("привет", "здравствуй", "хай", "добрый день", "добрый вечер", "доброе утро")
BYE_WORDS = ("пока", "до свидания", "до встречи", "бай")
_SMALLTALK_WORDS = THANKS_WORDS + GREET_WORDS + BYE_WORDS
OK_WORDS = ("ок", "окей", "хорошо", "понял", "поняла", "ясно", "ага", "угу")

def _word_hit(text: str, words) -> bool:
    """Совпадение по целым словам: «рибай» — это не «бай»."""
    for w in words:
        if re.search(r"(?<![а-яa-z])" + re.escape(w) + r"(?![а-яa-z])", text):
            return True
    return False


def _service_reply(text_lower: str):
    if _word_hit(text_lower, THANKS_WORDS): return "Пожалуйста! Если что — я рядом. 💚"
    if _word_hit(text_lower, GREET_WORDS): return "Привет! Присылай, что съел."
    if _word_hit(text_lower, BYE_WORDS): return "До связи! Не забудь записать. 👋"
    if text_lower in OK_WORDS: return "Хорошо! Жду, что съел."
    return None

_MEAT_HINTS = ("куриц", "курин", "мяс", "говяд", "свин", "индейк", "рыб", "котлет", "фарш", "телят", "баран",
               "окороч", "ножк", "бедр", "крыл", "грудк", "филе", "стейк")
_READY_HINTS = ("варён", "варен", "жарен", "запеч", "пару", "гриль", "копч", "тушён", "тушен", "готов")
_SALAD_FILL = ("капуст", "огурц", "помидор", "морков", "свекл", "редис", "авокадо", "листь", "руккол", "шпинат")
_SOUP_KINDS = ("борщ", "щи", "рассольник", "окрошк", "солянк", "уха", "крем", "грибн", "курин", "молочн", "харчо")


def _component_questions(comp: str, ai_questions: list) -> list:
    """Все важные вопросы по компоненту: вес, способ, состав, вид — без искусственного лимита."""
    qs = []
    for q in ai.ensure_questions(comp, ai_questions):
        if q and q not in qs:
            qs.append(q)
    low = (comp or "").lower().replace("ё", "е")

    # салат не варят и не жарят — вопрос о приготовлении лишний
    if "салат" in low or any(w in low for w in ("сыр", "свеж", "зелень", "овощ")):
        qs = [q for q in qs if "приготов" not in q.lower() and "сырое" not in q.lower()]

    def has(*words):
        return any(any(w in q.lower() for w in words) for q in qs)

    if any(w in low for w in _MEAT_HINTS) and not any(w in low for w in _READY_HINTS):
        if not has("приготов", "сыр", "жарен", "варён", "варен"):
            qs.append("Как приготовлено — сырое, варёное, на пару, жареное или запечённое?")

    if "салат" in low and not any(w in low for w in _SALAD_FILL):
        if not has("состав", "что в"):
            qs.append("Что в салате и с какой заправкой?")

    if "суп" in low and not any(w in low for w in _SOUP_KINDS):
        if not has("какой суп"):
            qs.append("Какой суп — например, борщ, щи, рассольник?")

    return qs


_PATCH_MARKERS = ("добав", "ещё", "еще", "плюс", "вместо", "это", "на самом деле", "был", "была", "не то", "без ",
                  "соус", "майонез", "сметан", "ложк", "кокосов", "сахар", "поправ", "исправ", "уточн", "жарен", "варен", "запеч", "гриль", "на пару", "готов")


async def _handle_meal_patch(message, user_id, text, today_str, meal_id=None):
    """Правка к последнему приёму: «добавил сосиску», «400 на кокосовом два сахара»."""
    meal_id = meal_id or _active_meal.get(user_id)
    meal = database.get_meal(meal_id) if meal_id else None
    if not meal:
        meal = database.get_last_meal(user_id, within_minutes=120)
    if not meal or meal.get("user_id") != user_id:
        return False
    items = database.get_meal_items(meal["id"])
    if not items:
        return False

    # «100», «100 г», «это 100 г» для одного блюда — это новый вес, а не новое блюдо
    num = re.fullmatch(r"\s*(?:это\s+)?(\d{1,4}(?:[.,]\d+)?)\s*(?:г|гр|грамм[а-я]*|мл)?\s*",
                       text or "", re.IGNORECASE)
    if num:
        weight = float(num.group(1).replace(",", "."))
        if 5 <= weight <= 3000:
            it = items[0]
            data = None
            try:
                data = await _ai(ai.calculate_nutrition, it["dish"], f"{it['dish']} {weight:g} г")
            except Exception:
                logger.debug("Не удалось пересчитать вес", exc_info=True)
            if data and data.get("calories") is not None:
                ai_w = float(data.get("weight") or weight)
                k = (weight / ai_w) if ai_w > 0 else 1
                new_items = [{
                    "dish": data.get("dish") or it["dish"], "weight": weight,
                    "calories": round(data["calories"] * k, 1), "protein": round((data.get("protein") or 0) * k, 1),
                    "fat": round((data.get("fat") or 0) * k, 1), "carbs": round((data.get("carbs") or 0) * k, 1),
                    "sugar": round((data.get("sugar") or 0) * k, 1), "bad_fat": data.get("bad_fat") or 0,
                    "salt": data.get("salt") or 0, "is_liquid": data.get("is_liquid") or 0,
                    "ml": weight if data.get("is_liquid") else None,
                }] + [dict(i) for i in items[1:]]
            else:
                k = weight / float(it.get("weight") or weight)
                new_items = [dict(it, weight=weight,
                                  calories=round((it.get("calories") or 0) * k, 1),
                                  protein=round((it.get("protein") or 0) * k, 1),
                                  fat=round((it.get("fat") or 0) * k, 1),
                                  carbs=round((it.get("carbs") or 0) * k, 1))] + [dict(i) for i in items[1:]]
            res = {"intent": "patch", "note": f"вес {weight:g} г", "items": new_items}
        else:
            await message.answer("Не понял вес. Напиши, например: «это 100 г». 🐾")
            return True
    else:
        try:
            res = await _ai(ai.parse_meal_patch, items, text)
        except Exception:
            logger.debug("Патч не удался", exc_info=True)
            return False
    if not res:
        return False
    if res.get("intent") == "new_meal":
        return False
    if res.get("intent") == "clarify":
        await message.answer("Не совсем понял, что поправить. Напиши, например: «добавь ложку сметаны».")
        return True

    for it in res["items"]:
        it["dish"] = re.sub(r"\s*\([^)]*(?:примерно|порци|стандарт|~)[^)]*\)", "", it.get("dish") or "").strip() or it.get("dish")

    old_by_dish = {(i.get("dish") or "").strip().lower(): i for i in items}
    for it in res["items"]:
        old_it = old_by_dish.get((it.get("dish") or "").strip().lower())
        if not old_it:
            continue
        if (it.get("weight") and old_it.get("weight") and abs(it["weight"] - old_it["weight"]) > 0.1
                and abs((it.get("calories") or 0) - (old_it.get("calories") or 0)) < 0.5):
            try:
                data = await _ai(ai.calculate_nutrition, it["dish"], f"{it['dish']} {it['weight']:g} г")
            except Exception:
                data = None
            if data and data.get("calories") is not None:
                for k in ("calories", "protein", "fat", "carbs", "sugar", "bad_fat", "salt"):
                    it[k] = data.get(k) or 0
                it["dish"] = data.get("dish") or it["dish"]
                it["weight"] = data.get("weight") or it["weight"]

    database.replace_meal_items(user_id, meal["id"], meal["date"], res["items"])
    _active_meal[user_id] = meal["id"]
    totals = database.get_meal_totals(meal["id"]) or {}
    day = database.get_day_summary(user_id, meal["date"]) or {}

    def _item_label(i):
        w = i.get("weight")
        unit = "мл" if i.get("is_liquid") else "г"
        return f"{i['dish']} ({int(w)} {unit})" if w else i["dish"]
    dish_list = ", ".join(_item_label(i) for i in res["items"])
    reply = f"Обновил приём: {_esc(dish_list)}\n"
    reply += f"🔥 {int(totals.get('cal') or 0)} ккал | Б {totals.get('protein') or 0} / Ж {totals.get('fat') or 0} / У {totals.get('carbs') or 0}\n"
    if res.get("note"):
        reply += f"{_esc(res['note'])}\n"
    reply += f"\n📊 За сегодня: {int(day.get('calories') or 0)} ккал"
    await message.answer(reply, reply_markup=_food_inline_keyboard())
    return True


async def _handle_work(message, user_id, text):
    text_lower = text.lower().strip()
    # любая кнопка сбрасывает «ожидание цифры», иначе вода съест следующее блюдо
    if text in _CONTROL_BUTTONS:
        if text != BTN_WATER:
            _pending_water.discard(user_id)
        if text != BTN_WEIGHT:
            _pending_weight.discard(user_id)
    user = database.get_user(user_id)
    today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3))

    # Проверка на режим "Собери меню"
    if user_id in _pending_menu_mode:
        if text in _CONTROL_BUTTONS:
            _pending_menu_mode.pop(user_id, None)
        else:
            if message.photo:
                await message.answer("Вижу фото меню. Исследую, разбираю на молекулы... 🐾")
                photo = message.photo[-1]
                file = await bot.get_file(photo.file_id)
                os.makedirs(_downloads_dir, exist_ok=True)
                file_path = os.path.join(_downloads_dir, f"{photo.file_id}.jpg")
                try:
                    await bot.download_file(file.file_path, file_path)
                    photo_result = await _ai(ai.analyze_menu_photo, file_path)
                finally:
                    if os.path.exists(file_path):
                        try: os.remove(file_path)
                        except OSError: pass
                if photo_result and photo_result.get("error"):
                    await message.answer("Не получилось посмотреть фото — сбой на моей стороне. Пришли ещё раз или напиши меню текстом. 🐾")
                    return
                menu_desc = photo_result.get("description", "") if photo_result else ""
                if not menu_desc:
                    await message.answer("🐾 Прости, не разобрал фото, пришли ещё раз или напиши что съел — я запишу 💚")
                    return
                text = menu_desc
                text_lower = text.lower().strip()
            else:
                await message.answer("Смотрю меню, ищу, что подойдёт под твои цифры... 🐾")

            summary = database.get_day_summary(user_id, today_str)
            day_cal = int(summary['calories']) if summary else 0
            norms = _calc_norms(user)
            # Остаток от нормы похудения (верхняя граница)
            remaining_loss = max(0, norms['loss_high'] - day_cal)
            # Остаток от нормы поддержания (верхняя граница)
            remaining_support = max(0, norms['support_high'] - day_cal)

            is_first_week = user.get('week', 1) == 1

            if is_first_week:
                menu_res = await _ai(ai.analyze_menu_first_week, text)
            else:
                menu_res = await _ai(ai.analyze_menu_and_build_traffic_light, 
                    text, remaining_loss, remaining_support, day_cal,
                    norms['loss_high'], norms['support_high']
                )

            if not menu_res or not menu_res.get("is_menu"):
                _pending_menu_mode.pop(user_id, None)
                await message.answer("Похоже, это не меню — тогда просто запишу как еду. 🐾")
                await _handle_work(message, user_id, text)
                return

            _pending_menu_mode.pop(user_id, None)

            if is_first_week:
                lighter = menu_res.get("lighter") or []
                denser = menu_res.get("denser") or []
                all_dishes = list(lighter) + list(denser)
                _active_menu[user_id] = {"week": 1, "lighter": lighter, "denser": denser, "all_dishes": all_dishes}
                reply_text = "🐾 Вот что получилось. Тут без цифр — просто покажу, что полегче, а что поплотнее 💚\n\n"
                if lighter:
                    reply_text += "🌱 <b>Полегче:</b>\n" + ", ".join(_esc(x) for x in lighter) + "\n\n"
                if denser:
                    reply_text += "🍃 <b>Поплотнее:</b>\n" + ", ".join(_esc(x) for x in denser) + "\n\n"
                reply_text += "🐾 Если что-то присмотрел — напиши, я запишу. Или напиши \"нет\", если передумал"
                await message.answer(reply_text)
            else:
                green = _fix_menu_variant(menu_res.get("green"))
                yellow = _fix_menu_variant(menu_res.get("yellow"))
                red = _fix_menu_variant(menu_res.get("red"))

                def _fits(zone, limit, zero_cap=200):
                    if not zone:
                        return False
                    cal = int(zone.get("calories") or 0)
                    if limit <= 0:
                        return cal <= zero_cap
                    return cal <= limit * 1.05

                # вариант не должен противоречить обещанию: зелёный влезает в остаток
                # до похудения, жёлтый — в остаток до поддержания, красный — выше него
                if not _fits(green, remaining_loss):
                    green = None
                if not _fits(yellow, remaining_support):
                    yellow = None
                if red and int(red.get("calories") or 0) <= remaining_support:
                    red = None
                if red and (
                    not red.get("dish")
                    or int(red.get("calories") or 0) > 2500
                    or str(red.get("dish")).count(" + ") > 1
                ):
                    red = None
                all_dishes, all_items = [], []
                for d in (green, yellow, red):
                    if d and d.get("dish"):
                        all_dishes.append(d["dish"])
                        for it in (d.get("items") or []):
                            nm = str(it.get("name") or "").strip()
                            if nm:
                                all_items.append({"name": nm, "dish": d})
                _active_menu[user_id] = {"week": 2, "green": green, "yellow": yellow, "red": red,
                                         "all_dishes": all_dishes, "all_items": all_items}

                reply_text = "🐾 Вот что могу предложить:\n\n"
                if green and green.get("dish"):
                    reply_text += f"🐾 {_zone_text(green)}. Спокойно выбираем и всё равно продолжим худеть 💚\n\n"
                if yellow and yellow.get("dish"):
                    reply_text += f"🐾 {_zone_text(yellow)}. Чуть плотнее, но лишнего не наберём 🐾\n\n"
                if red and red.get("dish"):
                    reply_text += f"🐾 {_zone_text(red)}. Если очень хочется праздника. А завтра продолжим как обычно\n\n"
                if not any(bool(d and d.get("dish")) for d in (green, yellow, red)):
                    reply_text += "В этом меню не нашлось ничего подходящего. Напиши блюдо словами — посчитаю сам.\n\n"
                reply_text += ("Напиши, что выбрал, — посчитаю. Или «нет», если передумал.")
                await message.answer(reply_text)
            return

    # Обработка активного меню
    if user_id in _active_menu:
        menu_data = _active_menu[user_id]
        if text in _CONTROL_BUTTONS:
            _active_menu.pop(user_id, None)
        elif text_lower in ("нет", "неа", "хватит", "всё"):
            _active_menu.pop(user_id, None)
            _pending_menu_mode.pop(user_id, None)
            await message.answer("🐾 Хорошо, тогда просто вернёмся к записи еды. Что ты сегодня ел?", reply_markup=_main_menu_keyboard(user))
            return
        elif menu_data.get("week") == 2 and _zone_choice(text_lower):
            color_key = _zone_choice(text_lower)
            dish = menu_data.get(color_key)
            if not dish or not dish.get("dish"):
                await message.answer("В этой зоне сегодня пусто. Выбери другое блюдо или напиши свой вариант.")
                return
            _active_menu.pop(user_id, None)
            food_data = {
                "dish": dish.get("dish"),
                "weight": dish.get("weight", 100),
                "calories": dish.get("calories", 0),
                "protein": dish.get("protein", 0),
                "fat": dish.get("fat", 0),
                "carbs": dish.get("carbs", 0),
                "sugar": 0, "bad_fat": 0, "salt": 0, "is_liquid": False, "ml": None
            }
            await _save_food_and_reply(message, user_id, food_data, fallback_dish=dish.get("dish"), today_str=today_str, is_fix=False)
            await message.answer("Приятного аппетита! 💚")
            return
        else:
            all_dishes = menu_data.get("all_dishes", [])
            all_items = menu_data.get("all_items", [])
            norm_text = _normalize(text)

            # сначала точное совпадение с одной позицией — «записал одно блюдо» значит одно
            single = None
            for it in all_items:
                if _normalize(it.get("name", "")) == norm_text:
                    single = it
                    break
            if not single and norm_text:
                # человек написал коротко («грудка») — понимаем, о какой позиции речь;
                # но «борщ и салат» не схлопываем в одно блюдо
                candidates = [it for it in all_items
                              if norm_text in _normalize(it.get("name", ""))]
                if candidates:
                    single = min(candidates, key=lambda it: len(it.get("name", "")))
            if single:
                _active_menu.pop(user_id, None)
                name = single["name"]
                w = _water_amount(name)
                if w is not None:
                    if isinstance(w, int):
                        database.add_water(user_id, today_str, w)
                        total = database.get_day_liquid(user_id, today_str)
                        await message.answer(f"💧 Воду записал в жидкость: {w} мл. Всего за день: {total} мл.")
                    else:
                        _pending_water.add(user_id)
                        await message.answer("💧 Сколько миллилитров воды? Напиши цифру, например 250.")
                    return
                await message.answer("Секунду, считаю...")
                hint = name
                if single.get("calories"):
                    hint = f"{name}, по меню {int(single['calories'])} ккал"
                food_data = await _ai(ai.calculate_nutrition, name, hint)
                if food_data and food_data.get('calories') is not None:
                    await _save_food_and_reply(message, user_id, food_data, fallback_dish=name,
                                               today_str=today_str, is_fix=False)
                else:
                    await message.answer("Не смог посчитать. Попробуй написать вес (например 200 г).")
                return

            matched = None
            for d in all_dishes:
                nd = _normalize(d)
                if nd and (norm_text in nd or nd in norm_text):
                    matched = d
                    break
            if matched:
                _active_menu.pop(user_id, None)
                await message.answer("Секунду, считаю...")
                food_data = await _ai(ai.calculate_nutrition, matched, matched)
                if food_data and food_data.get('calories') is not None:
                    await _save_food_and_reply(message, user_id, food_data, fallback_dish=matched, today_str=today_str, is_fix=False)
                else:
                    await message.answer("Не смог посчитать. Попробуй написать вес (например 200 г).")
                return
            _active_menu.pop(user_id, None)
            _pending_menu_mode.pop(user_id, None)
            await message.answer("Похоже, этого нет в меню. Давай запишем просто как еду 🐾")
            await _handle_work(message, user_id, text)
            return

    if message.photo:
        await _handle_photo(message, user_id, text if text else None)
        return

    if text == BTN_KOTIK:
        await message.answer(
            "🐾 Я рядом. Могу подсказать по питанию, показать итоги дня или записать вес. Что сделать?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=BTN_HELP, callback_data="kotik_help")],
                [InlineKeyboardButton(text=BTN_SUMMARY, callback_data="kotik_summary")],
                [InlineKeyboardButton(text=BTN_WEIGHT, callback_data="kotik_weight")],
            ]))
        return

    if text == BTN_MENU_SEARCH:
        _pending_menu_mode[user_id] = {"waiting": True}
        await message.answer(
            "🐾 Пришли меню (фото или текстом) — подскажу, что выбрать под твои цифры. "
            "Без запретов, просто чтобы ты видел картину. 💚"
        )
        return

    if text == BTN_EAT_OUT:
        await message.answer(
            "🐾 Пока не умею искать меню по названию заведения — эту кнопку мы ещё делаем. "
            "А если пришлёшь фото меню или напишешь блюда текстом, я помогу сориентироваться прямо сейчас."
        )
        return

    if text == BTN_WEIGHT:
        _pending_weight.add(user_id)
        _pending_clarification.pop(user_id, None)
        _pending_menu_mode.pop(user_id, None)
        await message.answer(
            "⚖️ Напиши текущий вес в кг — например, 92,5. Сравню с прошлым и скажу, что происходит. 💚",
            reply_markup=_main_menu_keyboard(user))
        return

    if text == BTN_WATER:
        _pending_water.add(user_id)
        await message.answer("💧 Сколько миллилитров воды? Напиши цифру, например 250.")
        return

    if user_id in _pending_water:
        match = re.search(r"\d+", text)
        if not match:
            await message.answer("Напиши объём цифрой, например 250.")
            return
        _pending_water.discard(user_id)
        ml = int(match.group())
        database.add_water(user_id, today_str, ml)
        total = database.get_day_liquid(user_id, today_str)
        logger.info("Вода %s: +%s мл, всего %s", user_id, ml, total)
        await message.answer(f"💧 Записал {ml} мл воды. Всего за день: {total} мл.")
        return

    water_only = _water_amount(text)
    if water_only == "ask":
        _pending_water.add(user_id)
        await message.answer("💧 Сколько миллилитров воды? Напиши цифру, например 250.")
        return
    if isinstance(water_only, int):
        database.add_water(user_id, today_str, water_only)
        total = database.get_day_liquid(user_id, today_str)
        await message.answer(f"💧 Записал {water_only} мл воды. Всего за день: {total} мл.")
        return

    water_match = re.match(r"^(?:выпил[аи]?\s+)?(?:вод[аы]|водичк[аи])\s+(\d+(?:[.,]\d+)?)\s*(\u043cл|л|литр\w*)?", text_lower)
    if water_match:
        amount = float(water_match.group(1).replace(",", "."))
        unit = (water_match.group(2) or "").lower()
        ml = int(amount * 1000) if unit.startswith("л") else int(amount)
        if 0 < ml <= 5000:
            database.add_water(user_id, today_str, ml)
            total = database.get_day_liquid(user_id, today_str)
            await message.answer(f"💧 Записал {ml} мл воды. Всего за день: {total} мл.")
            return

    if text == BTN_EAT:
        _help_mode.discard(user_id)
        _help_waiting_answer.discard(user_id)
        _pending_clarification.pop(user_id, None)
        _active_menu.pop(user_id, None)
        _pending_menu_mode.pop(user_id, None)
        await message.answer("Пришли, что съел — текстом или фото.")
        return
    if text == BTN_SUMMARY or text_lower in ["день", "итог", "итоги"]:
        _help_mode.discard(user_id)
        _help_waiting_answer.discard(user_id)
        _pending_clarification.pop(user_id, None)
        _active_menu.pop(user_id, None)
        _pending_menu_mode.pop(user_id, None)

        await _send_day_summary(message, user_id)
        return
    if text == BTN_HELP:
        _help_mode.add(user_id)
        _active_menu.pop(user_id, None)
        _pending_menu_mode.pop(user_id, None)
        await message.answer("Я тут! Спрашивай, что тебя интересует про еду или питание. 💚")
        return
    if text == BTN_MENU:
        _help_mode.discard(user_id)
        _help_waiting_answer.discard(user_id)
        _pending_clarification.pop(user_id, None)
        _active_menu.pop(user_id, None)
        _pending_menu_mode.pop(user_id, None)
        await message.answer(
            "🐾 Хочется зайти красиво и не думать о цифрах?\n\n"
            "Я уже за столиком, меню в лапах: пришли его — разберу по калориям и предложу вариант на вечер. "
            "А если меню пока нет, сориентирую, как выбирать на месте.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=BTN_MENU_SEARCH, callback_data="go_menu_search")],
                [InlineKeyboardButton(text=BTN_EAT_OUT, callback_data="go_eat_out")],
            ]),
        )
        return

    if user_id in _help_waiting_answer:
        if text_lower in ("да", "ага", "угу", "конечно"):
            _help_waiting_answer.discard(user_id)
            await message.answer("🐾 Ушки на макушке, слушаю 💚")
            return
        elif text_lower in ("нет", "неа", "хватит", "всё"):
            _help_waiting_answer.discard(user_id)
            _help_mode.discard(user_id)
            await message.answer("😺 Хорошо, возвращаемся к записи еды. Что ты сегодня ел?", reply_markup=_main_menu_keyboard(user))
            return
        else:
            # человек вместо «да/нет» задал новый вопрос — отвечаем на него,
            # а не заставляем нажимать кнопки
            if user_id in _help_mode and ("?" in text):
                _help_waiting_answer.discard(user_id)
                await message.answer("Секунду, думаю...")
                answer = await _safe_ask_ai(text)
                if answer:
                    await message.answer(f"{_html_safe(answer)}\n\n🐾 Хочешь что-то ещё узнать? 💚", reply_markup=_help_yes_no_keyboard())
                    _help_waiting_answer.add(user_id)
                else:
                    await message.answer("Не смог ответить.")
                return
            await message.answer("Напиши 'да' или 'нет'.")
            return

    if user_id in _help_mode:
        if any(w in text_lower for w in THANKS_WORDS):
            _help_mode.discard(user_id)
            await message.answer("Пожалуйста! Если что — я рядом. 💚")
            return
        await message.answer("Секунду, думаю...")
        answer = await _safe_ask_ai(text)
        if answer:
            await message.answer(f"{_html_safe(answer)}\n\n🐾 Хочешь что-то ещё узнать? 💚", reply_markup=_help_yes_no_keyboard())
            _help_waiting_answer.add(user_id)
        else:
            await message.answer("Не смог ответить.")
        return

    if user_id in _fix_target:
        if await _handle_meal_patch(message, user_id, text, today_str, meal_id=_fix_target[user_id]):
            _fix_target.pop(user_id, None)
            return
        looks_like_fix = bool(re.search(r"\d", text or "")) or any(w in text_lower for w in _PATCH_MARKERS)
        if looks_like_fix:
            await message.answer("Не понял, что поменять. Напиши одной фразой: «это 100 г», «добавь майонез», «убери хлеб». 🐾")
            return
        _fix_target.pop(user_id, None)  # передумал править — обрабатываем как обычное сообщение

    if user_id in _pending_clarification:
        if _word_hit(text_lower, _SMALLTALK_WORDS):
            _pending_clarification.pop(user_id, None)
            service = _service_reply(text_lower)
            if service: await message.answer(service); return
        else:
            await _handle_clarification_answer(message, user_id, text, today_str)
            return

    service = _service_reply(text_lower)
    if service: await message.answer(service); return

    # короткая правка к последнему приёму — не создаём новый приём
    _PORTION_ONLY = ("обычная", "обычный", "тарелка", "большая", "маленькая",
                     "большая порция", "маленькая порция", "небольшая")
    if (text_lower.strip() in _PORTION_ONLY and _active_meal.get(user_id)
            and not _pending_clarification.get(user_id)):
        _m = database.get_meal(_active_meal[user_id])
        _it = database.get_meal_items(_m["id"]) if _m else []
        if _it:
            grams = _portion_answer_to_grams(text, _it[0]["dish"])
            if await _handle_meal_patch(message, user_id, grams, today_str):
                return

    _num_only = re.fullmatch(r"\s*(\d{1,4}(?:[.,]\d+)?)\s*(?:г|гр|грамм[а-я]*|мл|миллилитр[а-я]*)?\s*", text or "", re.IGNORECASE)
    if _num_only and _active_meal.get(user_id):
        if await _handle_meal_patch(message, user_id, text, today_str):
            return
        await message.answer("Понял число, но не понял, что с ним сделать. Напиши: «это 100 г» — поправлю вес последнего блюда. 🐾")
        return

    if text and (any(w in text_lower for w in _PATCH_MARKERS) or text.strip() in ("0", "-", "?")):
        if await _handle_meal_patch(message, user_id, text, today_str):
            return
        if text.strip() in ("0", "-", "?"):
            await message.answer("Не понял, что поправить. Напиши одной фразой: «добавь майонез», «это 400 г», «убери хлеб». 🐾")
            return

    VAGUE = ("обычное", "обычный", "обычная", "стандарт", "да", "нет", "не знаю", "как обычно", "без сахара")
    if text_lower in VAGUE:
        await message.answer(
            "Не понял, к какому блюду это относится — похоже, я потерял предыдущий вопрос. "
            "Напиши, пожалуйста, что съел целиком, например: «капучино 200»."
        )
        return

    if not text:
        await message.answer("Я понимаю только текст и фото.")
        return

    await message.answer("Секунду, смотрю...")

    # кофе с молоком — одно блюдо, не разбиваем на «кофе» и «молоко»
    components = [text] if ai._coffee_with_milk(text) else await _ai(ai.split_components, text)
    low_text = (text or "").lower().replace("ё", "е")
    mixed_drink = (_has_stem(low_text, SWEET_STEMS)
                   and any(w in low_text for w in ALCOHOL_WORDS))
    if mixed_drink:
        components = [text]  # «виски с колой» — один напиток: спрашиваем объём и Zero

    # воду в составном сообщении («салат и вода 300») отправляем в счётчик жидкости,
    # а не в дневник еды отдельным блюдом
    if len(components) > 1:
        water_ml = 0
        kept = []
        for comp in components:
            w = _water_amount(comp)
            if isinstance(w, int):
                water_ml += w
            elif w == "ask":
                water_ml += 250
            else:
                kept.append(comp)
        if water_ml:
            database.add_water(user_id, today_str, water_ml)
            await message.answer(f"💧 Воду записал в жидкость: {water_ml} мл.")
        components = kept
        if not components:
            return

    if len(components) > 1:
        # составное блюдо текстом: сразу оцениваем каждый компонент типичной порцией,
        # без цепочки вопросов — поправить можно одной фразой после записи
        total = {"calories": 0, "protein": 0, "fat": 0, "carbs": 0, "weight": 0, "dish": [],
                 "is_liquid": False, "ml": None, "sugar": 0, "bad_fat": 0, "salt": 0}
        notes = []
        for comp in components:
            comp_res = await _ai(ai.get_questions_for_ai, comp)
            comp_dish = (comp_res or {}).get("dish") or comp
            details = f"{comp_dish}, {ai.standard_portion(comp_dish)}"
            fd = await _ai(ai.calculate_nutrition, comp_dish, details)
            if fd and fd.get("calories") is not None:
                _merge_component(total, fd, comp_dish)
                notes.append(f"{fd.get('dish') or comp_dish} ~{int(fd.get('weight') or 0)} г")
        if not total["dish"]:
            await message.answer("Не смог оценить блюдо. Напиши, пожалуйста, по-другому — например: «гречка с гуляшом 400 г». 🐾")
            return
        total["dish"] = " + ".join(total["dish"])
        total["is_estimated"] = 1
        total["assumptions"] = "; ".join(notes)[:300]
        await _save_food_and_reply(message, user_id, total, fallback_dish=total["dish"],
                                   today_str=today_str, is_fix=False,
                                   extra_note="Оценил примерно, по типичным порциям. Поправить можно одной фразой: «это 400 г», «без масла».")
        return

    if _needs_sugar_question(text):
        # напитки больше не допрашиваем: берём типичный объём и состав, записываем сразу
        kind = _sugar_kind(text)
        dish = text
        vol = 250
        mv = re.search(r"(\d+(?:[.,]\d+)?)\s*(мл|л|литр\w*)?", (text or "").lower().replace("ё", "е"))
        if mv:
            n = float(mv.group(1).replace(",", "."))
            unit = (mv.group(2) or "")
            if unit.startswith("л") or (not unit and n <= 5):
                vol = int(round(n * 1000))
            else:
                vol = int(round(n))
            if not (30 <= vol <= 3000):
                vol = 250
        if ai._coffee_with_milk(text):
            food_data = _coffee_milk_nutrition(text, vol)
            note = "Оценил по типичному объёму и молоку 2,5%. Поправить можно одной фразой: «400 на кокосовом», «без сахара»."
        else:
            hint = f"{dish}, {vol} мл"
            low_d = (dish or "").lower().replace("ё", "е")
            if kind == "sweet" and "zero" not in low_d and "зеро" not in low_d and "без сахар" not in low_d:
                hint += ", обычная, с сахаром"
            food_data = await _ai(ai.calculate_nutrition, dish, hint)
            note = "Оценил по типичному объёму. Поправить можно одной фразой: «это 400 мл», «с сахаром»."
        if not food_data or food_data.get("calories") is None:
            await message.answer("Не смог посчитать напиток. Напиши объём, например: «чай 300 мл». 🐾")
            return
        food_data["is_liquid"] = 1
        food_data["ml"] = int(food_data.get("weight") or vol)
        await _save_food_and_reply(message, user_id, food_data, fallback_dish=dish,
                                   today_str=today_str, is_fix=False, extra_note=note)
        return

    quick = _quick_details(text)
    if quick:
        food_data = await _ai(ai.calculate_nutrition, text, f"{text}, {quick}")
        if food_data and food_data.get('calories') is not None:
            await _save_food_and_reply(message, user_id, food_data, fallback_dish=text,
                                       today_str=today_str, is_fix=False)
            return

    ai_res = await _ai(ai.get_questions_for_ai, text)
    dish = ai_res.get("dish", text)
    questions = ai.ensure_questions(text, ai_res.get("questions", []))

    if not questions:
        food_data = await _ai(ai.calculate_nutrition, dish, text)
        if food_data and food_data.get('calories') is not None:
            await _save_food_and_reply(message, user_id, food_data, fallback_dish=dish, today_str=today_str, is_fix=False)
        else:
            await message.answer("Не смог посчитать. Попробуй написать вес (например 200 г).")
        return

    # штучное блюдо без веса (пирожок, беляш, сырник) — вес известен по справочнику, не спрашиваем
    if any(w in text_lower for w in _PIECE_WORDS) and not re.search(r"\d", text):
        piece_data = await _ai(ai.calculate_nutrition, dish, f"{dish}, {ai.standard_portion(dish)}")
        if piece_data and piece_data.get("calories") is not None:
            await _save_food_and_reply(message, user_id, piece_data, fallback_dish=dish,
                                       today_str=database._get_user_date(
                                           user_id, (database.get_user(user_id).get('utc_offset') or 3)),
                                       is_fix=False,
                                       extra_note="Взял обычный размер. Если он другой — напиши, например: «это 120 г».")
            return

    # размер назван словами («беляш небольшой») — считаем сразу, без вопроса про граммы
    if any(w in text_lower for w in _SIZE_WORDS) and not re.search(r"\d", text):
        portion = ai.standard_portion(dish)
        m_w = re.search(r"(\d+)", portion)
        base_w = int(m_w.group(1)) if m_w else 250
        if any(w in text_lower for w in ("небольш", "маленьк", "мини")):
            size_w = max(30, int(round(base_w * 0.7)))
        elif any(w in text_lower for w in ("больш", "огромн")):
            size_w = int(round(base_w * 1.4))
        else:
            size_w = base_w
        food_data = await _ai(ai.calculate_nutrition, dish, f"{dish}, {size_w} г")
        if food_data and food_data.get('calories') is not None:
            await _save_food_and_reply(message, user_id, food_data, fallback_dish=dish,
                                       today_str=database._get_user_date(
                                           user_id, (database.get_user(user_id).get('utc_offset') or 3)),
                                       is_fix=False,
                                       extra_note="Взял размер по вашему описанию. Поправить можно одной фразой: «это 120 г».")
            return

    _pending_clarification[user_id] = {
        "original_text": text,
        "dish": dish,
        "questions": questions,
        "answers": [],
        "current_index": 0,
        "is_fix": False
    }

    await message.answer(f"Понял: {_esc(dish)}. {_esc(questions[0])}")

_SIZE_WORDS = ("небольш", "маленьк", "мини", "больш", "огромн", "средн")
_PIECE_WORDS = ("беляш", "пирожок", "чебурек", "самса", "манты", "хинкали", "долма",
                "голубец", "сырник", "баурсак", "эчпочмак", "фалафель", "спринг ролл",
                "димсам", "суши", "ролл", "эклер", "конфета", "блин", "пельмень",
                "сосиска", "яйцо", "котлета", "тост", "ломоть", "хлеб", "лаваш", "брускетта")

_ANSWER_HINTS = (
    "процент", "ложк", "кубик", "стакан", "пару", "жарен", "варён", "варен",
    "готов", "грил", "запеч", "тушён", "тушен", "копч", "без ", "с молоком",
    "на воде", "на молоке", "обычн", "полужир", "обезжир", "цельн", "топлён",
    "топлен", "растительн", "сливочн", "оливков", "подсолнечн", "майонез",
    "сметан", "заправк", "соус", "с маслом", "три и два", "два с половиной",
)


_QUANTITY_Q = ("грамм", "вес", "сколько", "порци", "объ", "мл", "жирност")


_DRESSING_WORDS = ("майонез", "сметан", "масл", "соус", "кетчуп", "заправк")


def _replacement_text(text: str) -> str:
    """«Майонез 5» для заправки — это 5 грамм, а не 5 процентов."""
    t = (text or "").strip()
    m = re.fullmatch(r"(.+?)\s+(\d{1,3})", t)
    if m and any(w in m.group(1).lower() for w in _DRESSING_WORDS):
        return f"{m.group(1)} {m.group(2)} г"
    return t


def _looks_like_replacement(text: str, question: str) -> bool:
    """Ответ на вопрос о весе может быть другим продуктом: «Майонез 5», «Салат из редьки»."""
    t = (text or "").strip().lower().replace("ё", "е")
    q = (question or "").lower()
    if not t or not q or not any(w in q for w in _QUANTITY_Q):
        return False
    if re.fullmatch(r"[\d\s.,]+\s*(г|гр|грамм\w*|мл|л|литр\w*|шт\w*|штук\w*|ложк\w*|стакан\w*|кубик\w*)?", t):
        return False
    if any(w in t for w in ("не знаю", "незнаю", "как обычно", "на глаз", "стандарт", "небольш", "маленьк", "больш")):
        return False
    if re.search(r"\d", t) and re.search(r"[а-яё]{3,}", t):
        return True
    return len(t.split()) >= 2 and not any(h in t for h in _ANSWER_HINTS)


def _looks_like_new_dish(text: str, pending: dict) -> bool:
    """Отличает ответ на уточняющий вопрос от новой еды в том же сообщении."""
    t = (text or "").strip().lower().replace("ё", "е")
    if not t:
        return False
    if t in ("да", "нет", "неа", "ага", "угу", "не знаю", "незнаю", "хз",
             "стандарт", "как обычно", "пропустить", "не помню"):
        return False
    qs = pending.get("questions") or []
    q = qs[pending.get("current_index", 0) % max(1, len(qs))].lower() if qs else ""
    if any(w in q for w in ("скольк", "вес", "грамм", "мл", "объем", "объём")):
        if re.fullmatch(r"[0-9\s.,]+(г|гр|грамм\w*|мл|л|литр\w*|шт\w*|штук\w*)?", t):
            return False
    if "процент" in t:
        return False
    if "%" in t and len(t.split()) <= 2:
        return False
    if any(h in t for h in _ANSWER_HINTS):
        return False
    if re.search(r"\d+\s*(г|гр|грамм|мл|л|шт)", t):
        return True
    return len(t.split()) >= 3


async def _continue_components(message, user_id, remaining, acc, today_str):
    """Дочитывает остальные компоненты тарелки: спрашивает или считает сразу."""
    while remaining:
        next_comp = remaining[0]
        next_res = await _ai(ai.get_questions_for_ai, next_comp)
        next_dish = next_res.get("dish", next_comp)
        next_q = _component_questions(next_comp, next_res.get("questions", []))
        if next_q:
            _pending_clarification[user_id] = {
                "original_text": next_comp,
                "dish": next_dish,
                "questions": next_q,
                "answers": [],
                "current_index": 0,
                "is_fix": False,
                "is_component": True,
                "remaining_components": remaining[1:],
                "accumulated": acc,
            }
            await message.answer(f"Вижу: {_esc(next_dish)}. {_esc(next_q[0])}")
            return
        fd = await _ai(ai.calculate_nutrition, next_dish, next_comp)
        if fd and fd.get("calories") is not None:
            _merge_component(acc, fd, next_dish)
        remaining = remaining[1:]
    acc["dish"] = " + ".join(acc.get("dish", []))
    await _save_food_and_reply(message, user_id, acc, fallback_dish=acc["dish"], today_str=today_str, is_fix=False)


def _portion_answer_to_grams(answer: str, dish: str) -> str:
    """«обычная / тарелка / большая» → конкретные граммы, чтобы ИИ не гадал."""
    low = (answer or "").lower().replace("ё", "е")
    if not any(w in low for w in ("порци", "обычн", "тарелк", "больш", "маленьк", "небольш", "стандарт")):
        return answer
    m = re.search(r"(\d+)", ai.standard_portion(dish))
    base = int(m.group(1)) if m else 300
    if "маленьк" in low or "небольш" in low:
        w = base * 0.7
    elif "больш" in low:
        w = base * 1.4
    elif "тарелк" in low:
        w = max(300, base * 1.2)
    else:
        w = base
    return f"{int(round(w))} г"


async def _handle_clarification_answer(message, user_id, text, today_str):
    pending = _pending_clarification.get(user_id)
    if not pending: return

    low = (text or "").lower()
    if text and any(w in low for w in _PATCH_MARKERS):
        _pending_clarification.pop(user_id, None)
        if await _handle_meal_patch(message, user_id, text, today_str):
            return

    # журнал диалога: вопрос, который висел, и ответ пользователя
    try:
        qs = pending.get("questions") or []
        idx = pending.get("current_index", 0)
        if pending.get("photo_confirm"):
            q = f"Вижу: {pending.get('ask_text') or pending.get('original_text') or ''}. Верно?"
        elif qs and 0 <= idx < len(qs):
            q = qs[idx]
        else:
            q = ""
        database.log_dialogue(user_id, pending.get("dish", ""), q, text)
    except Exception:
        logger.debug("Не удалось записать диалог", exc_info=True)

    # Ответ оказался не цифрой, а другим продуктом — меняем блюдо, а не спрашиваем про старое
    if not pending.get("photo_confirm") and not pending.get("precomputed") and not pending.get("drink"):
        _qs = pending.get("questions") or []
        _idx = pending.get("current_index", 0)
        _cur_q = _qs[_idx] if 0 <= _idx < len(_qs) else ""
        if _looks_like_replacement(text, _cur_q):
            new_text = _replacement_text(text)
            res = await _ai(ai.get_questions_for_ai, new_text)
            new_dish = res.get("dish") or new_text
            if pending.get("is_component"):
                new_qs = _component_questions(new_text, res.get("questions", []))
            else:
                new_qs = ai.ensure_questions(new_text, res.get("questions", []))
            pending.update({"original_text": new_text, "dish": new_dish,
                            "questions": new_qs, "answers": [], "current_index": 0})
            if new_qs:
                _pending_clarification[user_id] = pending
                await message.answer(f"Понял: {_esc(new_dish)}. {_esc(new_qs[0])}")
                return
            food_data = await _ai(ai.calculate_nutrition, new_dish, new_text)
            if food_data and food_data.get("calories") is not None:
                if pending.get("is_component"):
                    acc = pending.get("accumulated", {})
                    _merge_component(acc, food_data, new_dish)
                    _pending_clarification.pop(user_id, None)
                    await _continue_components(message, user_id, pending.get("remaining_components", []), acc, today_str)
                else:
                    _pending_clarification.pop(user_id, None)
                    await _save_food_and_reply(message, user_id, food_data, fallback_dish=new_dish, today_str=today_str, is_fix=False)
            else:
                _pending_clarification.pop(user_id, None)
                await message.answer("Не смог посчитать. Напиши вес, например 200 г.")
            return

    # Пока висит вопрос, человек может просто написать следующее блюдо.
    # Не склеиваем его с прошлым: прошлое закрываем средним, новое считаем отдельно.
    if (not any(pending.get(k) for k in ("photo_confirm", "is_menu_confirm", "precomputed",
                                         "is_fix", "is_component", "drink"))
            and _looks_like_new_dish(text, pending)):
        questions = pending.get("questions") or []
        missing = max(0, len(questions) - len(pending.get("answers", [])))
        pending["answers"] = list(pending.get("answers", [])) + ["стандарт"] * missing
        pending["current_index"] = len(pending["answers"])
        await message.answer(
            f"Похоже, это новое блюдо. По «{_esc(pending.get('dish', ''))}» возьму средний показатель."
        )
        await _finalize_simple_pending(message, user_id, pending, today_str)
        await _handle_work(message, user_id, text)
        return

    if pending.get("photo_confirm"):
        low = text.strip().lower().replace("ё", "е")
        desc = pending.get("original_text", "")
        if low in ("да", "ага", "угу", "верно", "все верно", "конечно", "точно", "так"):
            _pending_clarification.pop(user_id, None)
            ask_text = pending.get("ask_text") or desc
            if pending.get("is_compound"):
                # составное блюдо считаем по компонентам: одним запросом модель теряла часть тарелки
                await message.answer("Хорошо, уточню по частям.")
                await _handle_work(message, user_id, ask_text)
                return
            desc_text = desc or ask_text
            label = ai.parse_label(desc_text)
            # вопросы строим по полному описанию: на этикетке уже есть жирность и сахар
            ai_res = await _ai(ai.get_questions_for_ai, desc_text)
            dish = ask_text or ai_res.get("dish", ask_text) or ask_text
            questions = ai.ensure_questions(ask_text, ai_res.get("questions", []))
            if label:
                questions = ai.filter_label_questions(questions, label)
            if not questions:
                # название понятно и вес уже назван — считаем сразу
                await message.answer(f"Понял. Секунду, считаю «{_esc(dish)}»...")
                if label and label.get("weight"):
                    food_data = ai.calculate_from_label(dish, label, label["weight"])
                else:
                    food_data = await _ai(ai.calculate_nutrition, dish, desc_text)
                if food_data and food_data.get("calories") is not None:
                    await _save_food_and_reply(message, user_id, food_data, fallback_dish=dish,
                                               today_str=today_str, is_fix=False,
                                               extra_note="Считал по этикетке." if label and label.get("weight") else "")
                else:
                    await message.answer("Не смог посчитать. Напиши, пожалуйста, что это и сколько — например: борщ 300 г.")
                return
            _pending_clarification[user_id] = {
                "original_text": desc_text, "dish": dish, "questions": questions,
                "answers": [], "current_index": 0, "is_fix": False,
                "label": label,
            }
            await message.answer(f"Понял: {_esc(dish)}. {_esc(questions[0])}")
            return
        if low in ("нет", "не", "неа", "неверно", "не верно", "неточно", "не это"):
            _pending_clarification.pop(user_id, None)
            await message.answer("Ой, извини, ещё учусь. Напиши, пожалуйста, что съел или выпил — например: борщ 300 г. 🐾")
            return
        # человек сразу написал правильное название — обрабатываем как обычный текст
        _pending_clarification.pop(user_id, None)
        await _handle_work(message, user_id, text)
        return

    if pending.get("is_menu_confirm"):
        _pending_clarification.pop(user_id, None)
        if text.lower() in ("да", "ага", "угу", "конечно"):
            await message.answer("Секунду, смотрю...")
            ai_res = await _ai(ai.get_questions_for_ai, pending["original_text"])
            dish = ai_res.get("dish", pending["original_text"])
            questions = ai.ensure_questions(pending["original_text"], ai_res.get("questions", []))

            if not questions:
                food_data = await _ai(ai.calculate_nutrition, dish, pending["original_text"])
                if food_data and food_data.get('calories') is not None:
                    await _save_food_and_reply(message, user_id, food_data, fallback_dish=dish, today_str=today_str, is_fix=False)
                else:
                    await message.answer("Не смог посчитать.")
            else:
                _pending_clarification[user_id] = {
                    "original_text": pending["original_text"],
                    "dish": dish,
                    "questions": questions,
                    "answers": [],
                    "current_index": 0,
                    "is_fix": False
                }
                await message.answer(f"Понял: {_esc(dish)}. {_esc(questions[0])}")
        else:
            await message.answer("Хорошо, тогда напиши, что выбрать из меню.")
        return

    if pending.get("precomputed") and text.strip().lower() in ("да", "ага", "угу", "верно", "всё верно", "все верно", "ок"):
        data = pending["precomputed"]
        _pending_clarification.pop(user_id, None)
        await _save_food_and_reply(message, user_id, data, fallback_dish=pending.get("dish", ""),
                                   today_str=today_str, is_fix=False)
        return

    if pending.get("is_fix"):
        _pending_clarification.pop(user_id, None)
        await message.answer("Секунду, смотрю...")

        ai_res = await _ai(ai.get_questions_for_ai, text)
        dish = ai_res.get("dish", text)
        questions = ai.ensure_questions(text, ai_res.get("questions", []))

        if not questions:
            food_data = await _ai(ai.calculate_nutrition, dish, text)
            if food_data and food_data.get('calories') is not None:
                await _save_food_and_reply(message, user_id, food_data, fallback_dish=dish, today_str=today_str, is_fix=True)
            else:
                await message.answer("Не смог посчитать. Попробуй написать вес (например 200 г).")
            return

        _pending_clarification[user_id] = {
            "original_text": text,
            "dish": dish,
            "questions": questions,
            "answers": [],
            "current_index": 0,
            "is_fix": True
        }
        await message.answer(f"Понял: {_esc(dish)}. {_esc(questions[0])}")
        return

    if pending.get("drink"):
        field = pending["fields"][pending["current_index"]]
        value = _parse_drink_answer(field, text, pending["kind"])
        pending["answers"].append(value)
        pending["current_index"] += 1

        if pending["current_index"] < len(pending["questions"]):
            _pending_clarification[user_id] = pending
            await message.answer(f"Понял. {_esc(pending['questions'][pending['current_index']])}")
            return

        _pending_clarification.pop(user_id, None)
        details = ", ".join([pending["original_text"]] + [a for a in pending["answers"] if a])
        # вес напитка — общий объём, молоко входит внутрь, а не отдельным весом
        vols = []
        for i, src in enumerate([pending.get("original_text", "")] + list(pending.get("answers", []))):
            low_src = (src or "").lower()
            for mvol in re.finditer(r"(\d+(?:[.,]\d+)?)\s*(мл|л)\b", low_src):
                n = float(mvol.group(1).replace(",", "."))
                vols.append(int(round(n * 1000)) if mvol.group(2) == "л" else int(round(n)))
            if i == 0 and not vols:
                bare = re.search(r"(?<!\d)(\d{2,4})(?!\d)", low_src)
                if bare:
                    vols.append(int(bare.group(1)))  # «кофе с молоком 300» — это мл
        vol = max(vols) if vols else None
        if vol:
            details += f"; общий объём {vol} мл, вес порции {vol} г (молоко входит в объём)"
        await message.answer(f"Понял. Секунду, считаю «{_esc(pending['dish'])}»...")
        food_data = _coffee_milk_nutrition(details, vol) or await _ai(ai.calculate_nutrition, pending["dish"], details)
        if not food_data or food_data.get("calories") is None:
            await message.answer("Не смог посчитать. Попробуй написать иначе.")
            return
        await _save_food_and_reply(message, user_id, food_data, fallback_dish=pending["dish"],
                                   today_str=today_str, is_fix=pending.get("is_fix", False))
        return

    answer = text.strip()

    # ответ про жирность приводим к числу: «один» -> «жирность 1%»
    cur_q = ""
    try:
        cur_q = pending["questions"][pending["current_index"]].lower()
    except Exception:
        cur_q = ""
    if "жирност" in cur_q:
        fat = _parse_fat(answer)
        grams_probe = re.search(r"(\d+(?:[.,]\d+)?)\s*(г|гр|грамм\w*|мл)", answer.lower())
        if (fat is not None and not grams_probe
                and not ai.has_portion(pending.get("original_text", ""))
                and not any(("мл" in q.lower() or "объ" in q.lower() or "скольк" in q.lower())
                            for q in pending["questions"][pending["current_index"] + 1:])):
            # человек назвал только жирность — объём спросим отдельным вопросом
            pending["questions"].append(ai.portion_question(pending.get("original_text", "")))
        if fat is not None:
            grams = re.search(r"(\d+(?:[.,]\d+)?)\s*(г|гр|грамм\w*|мл)", answer.lower())
            amount = f"вес {grams.group(1).replace(',', '.')} {grams.group(2)}" if grams else ""
            if grams:
                # «сметана 20» + «20 г, 15%»: убираем двусмысленное число из исходного текста
                num = grams.group(1).replace(",", ".")
                base = pending.get("original_text", "")
                cleaned = re.sub(r"\s*" + re.escape(num) + r"\s*$", "", base)
                if cleaned:
                    pending["original_text"] = cleaned
            fat_text = "обезжиренный (0%)" if fat == 0 else f"жирность {fat:g}%"
            answer = "; ".join(x for x in (amount, fat_text) if x)

    if answer.isdigit() and len(answer) <= 2:
        current_q = pending["questions"][pending["current_index"]].lower()
        if any(w in current_q for w in ("процент", "жирност", "грамм", "мл", "объем", "вес")):
            pass
        elif "штук" in current_q or "сколько" in current_q:
            pass
        else:
            await message.answer(f"Ты имеешь в виду {answer} штуки или {answer} грамма?")
            return

    if pending.get("sugar") and answer.lower().strip() in ("нет", "без", "ничего", "просто", "неа"):
        answer = "без сахара"

    if any(w in answer.lower() for w in _SIZE_WORDS) or answer.lower().strip() in ("обычная", "обычное", "обычный", "тарелка", "порция"):
        answer = _portion_answer_to_grams(answer, pending.get("dish") or "")
    elif any(w in answer.lower() for w in ("не знаю", "незнаю", "как обычно", "на глаз")):
        answer = "стандарт"

    pending["answers"].append(answer)
    pending["current_index"] += 1

    if pending["current_index"] < len(pending["questions"]):
        if not pending.get("drink") and not pending.get("is_component"):
            # режим «оценка сразу»: один ответ — и считаем, остальное берём по умолчанию
            missing = len(pending["questions"]) - len(pending["answers"])
            pending["answers"].extend(["стандарт"] * max(0, missing))
            pending["current_index"] = len(pending["answers"])
        else:
            q = pending["questions"][pending["current_index"]]
            _pending_clarification[user_id] = pending
            await message.answer(f"Понял. {_esc(q)}")
            return

    if pending.get("is_component"):
        dish = pending["dish"]
        parts = [pending.get("original_text", "")]
        if pending.get("portion"):
            parts.append(pending["portion"])
        details = ", ".join(parts + pending["answers"])
        await message.answer(f"Понял. Секунду, считаю «{_esc(dish)}»...")
        food_data = await _ai(ai.calculate_nutrition, dish, details)
        if not food_data or food_data.get('calories') is None:
            await message.answer(f"Не смог распознать КБЖУ для «{_esc(dish)}». Попробуй иначе.")
            _pending_clarification.pop(user_id, None)
            return
        acc = pending.get("accumulated", {})
        _merge_component(acc, food_data, dish)
        remaining = pending.get("remaining_components", [])
        _pending_clarification.pop(user_id, None)
        await _continue_components(message, user_id, remaining, acc, today_str)
        return

    await _finalize_simple_pending(message, user_id, pending, today_str)


async def _finalize_simple_pending(message, user_id, pending, today_str):
    """Досчитывает и сохраняет обычное (не составное) блюдо из отложенных ответов."""
    _pending_clarification.pop(user_id, None)
    dish = pending["dish"]

    label = pending.get("label")
    if label:
        weight = None
        for i, q in enumerate(pending.get("questions") or []):
            if ai.is_weight_question(q) and i < len(pending.get("answers", [])):
                m = re.search(r"(\d+(?:[.,]\d+)?)\s*(кг)?", pending["answers"][i])
                if m:
                    weight = float(m.group(1).replace(",", "."))
                    if m.group(2):
                        weight *= 1000
        if not weight:
            weight = label.get("weight")
        if weight and weight > 0:
            food_data = ai.calculate_from_label(dish, label, weight)
            await message.answer(f"Понял. Секунду, считаю «{_esc(dish)}»...")
            await _save_food_and_reply(
                message, user_id, food_data, fallback_dish=dish, today_str=today_str,
                is_fix=False, extra_note="Считал по этикетке."
            )
            return
    parts = [pending.get("original_text", "")]
    if pending.get("portion"):
        parts.append(pending["portion"])
    details = ", ".join(parts + pending["answers"])
    used_standard = any(a.strip().lower() == "стандарт" for a in pending["answers"])
    if used_standard and not ai.has_portion(details):
        details += ", вес не указан — возьми средний показатель"
    if pending.get("sugar") and not re.search(r"\d+\s*мл|\d+\s*л\b|стакан", details):
        details += ", объём не указан — возьми стандартную порцию"
    is_fix = pending.get("is_fix", False)

    await message.answer(f"Понял. Секунду, считаю «{_esc(dish)}»...")
    food_data = await _ai(ai.calculate_nutrition, dish, details)

    if not food_data or food_data.get('calories') is None:
        await message.answer(f"Не смог распознать КБЖУ для «{_esc(dish)}». Попробуй иначе.")
        return
    await _save_food_and_reply(
        message, user_id, food_data, fallback_dish=dish, today_str=today_str, is_fix=is_fix,
        extra_note="Взял средний показатель." if used_standard else ""
    )

def _replace_cups(desc: str) -> str:
    """«Кружка с супом» → «Миска с супом»: суп и салат не пьют."""
    def rep(m):
        out = "миска" + (m.group(2) or "")
        return out[0].upper() + out[1:] if m.start() == 0 else out
    fixed = re.sub(r"\b(кружк\w*|чашк\w*|стакан\w*|бокал\w*)(\s+с\b)?", rep, desc, flags=re.IGNORECASE)
    return re.sub(r"миска\s+миска", "миска", fixed, flags=re.IGNORECASE)

async def _handle_photo(message, user_id, caption=None):
    await message.answer("Смотрю на фото...")
    photo = message.photo[-1]
    file = await bot.get_file(photo.file_id)
    os.makedirs(_downloads_dir, exist_ok=True)
    file_path = os.path.join(_downloads_dir, f"{photo.file_id}.jpg")

    try:
        await bot.download_file(file.file_path, file_path)
        photo_result = await _ai(ai.analyze_photo, file_path)
    finally:
        if os.path.exists(file_path):
            try: os.remove(file_path)
            except OSError: pass

    if photo_result and photo_result.get("error"):
        await message.answer("Не получилось посмотреть фото — сбой на моей стороне. Пришли его ещё раз или напиши текстом. 🐾")
        return

    if not photo_result or not photo_result.get("is_food"):
        await message.answer("Похоже, это не еда, но я могу ошибаться… Пришли другое фото или напиши текстом, что съел. 🐾")
        return

    desc = (photo_result.get("description") or "").strip()
    is_drink = bool(photo_result.get("is_drink"))
    if not is_drink and not re.search(
            r"чай|кофе|сок|напит|вод[аыу]|вино|пиво|компот|квас|кефир|молок|лимонад|кола",
            desc, re.IGNORECASE):
        # еда в глубокой посуде — всё равно тарелка/миска, а не кружка: иначе расчёт примет суп за напиток
        desc = _replace_cups(desc)
    name = (photo_result.get("name") or "").strip().rstrip(".") or desc
    confident = photo_result.get("confident", True)

    # Видит еду/напиток, но не может уверенно назвать — не угадываем, просим записать словами
    if not confident or not desc:
        if is_drink:
            await message.answer("Вижу напиток, но пока учусь его называть… Запиши, пожалуйста, что ты пил — например: капучино 200 мл. 💚")
        else:
            await message.answer("Вижу еду, но пока учусь её называть… Запиши, пожалуйста, что это — например: борщ 300 г. 💚")
        return

    # Этикетка: КБЖУ уже написано на упаковке — спрашиваем только вес
    label = ai.parse_label(desc)
    if label and label.get("kcal") and label.get("weight"):
        food_data = ai.calculate_from_label(name, label, label["weight"])
        await _save_food_and_reply(message, user_id, food_data, fallback_dish=name,
                                   today_str=database._get_user_date(
                                       user_id, (database.get_user(user_id).get('utc_offset') or 3)),
                                   is_fix=False, extra_note="Считал по этикетке.")
        return
    if label and label.get("kcal"):
        _pending_clarification[user_id] = {
            "original_text": desc,
            "dish": name,
            "ask_text": name,
            "label": label,
            "questions": ["Сколько грамм продукта?"],
            "answers": [],
            "current_index": 0,
            "is_fix": False,
        }
        await message.answer(f"Вижу этикетку: {_esc(name)}. Сколько грамм продукта?")
        return

    # Оцениваем сразу, без допроса: описание, примерный вес, расчёт, возможность правки
    await _estimate_photo_meal(message, user_id, desc, name, is_drink,
                               bool(photo_result.get("is_compound")))

async def _estimate_photo_meal(message, user_id, desc, name, is_drink, is_compound):
    """Фото: сразу считаем по типичным порциям, без вопросов. Правка — одной фразой."""
    user = database.get_user(user_id)
    today_str = database._get_user_date(user_id, (user.get('utc_offset') or 3) if user else 3)
    await message.answer(f"Вижу: {_esc(name)}. Прикидываю порции...")

    try:
        if is_compound:
            comps = await _ai(ai.split_components, desc)
        else:
            comps = [name or desc]
    except Exception:
        logger.debug("Не удалось разбить фото на компоненты", exc_info=True)
        comps = [name or desc]
    comps = [c for c in comps if c] or [desc or name]

    acc = {"dish": [], "calories": 0, "protein": 0, "fat": 0, "carbs": 0,
           "sugar": 0, "bad_fat": 0, "weight": 0, "salt": 0}
    notes = []
    for comp in comps:
        portion = ai.standard_portion(comp)
        details = f"{comp}, {portion}"
        try:
            data = await _ai(ai.calculate_nutrition, comp, details)
        except Exception:
            logger.debug("Не удалось посчитать компонент %s", comp, exc_info=True)
            continue
        if not data or data.get("calories") is None:
            continue
        _merge_component(acc, data, data.get("dish") or comp)
        notes.append(f"{data.get('dish') or comp} ~{int(data.get('weight') or 0)} г")

    if not acc["dish"]:
        await message.answer("Не смог оценить фото. Напиши, пожалуйста, что это — например: «борщ 300 г». 🐾")
        return

    acc["dish"] = " + ".join(acc["dish"])
    acc["is_liquid"] = 1 if is_drink else 0
    acc["ml"] = int(acc.get("weight") or 0) if is_drink else None
    if is_drink:
        acc["weight"] = acc["ml"]
    acc["is_estimated"] = 1
    acc["source_type"] = "photo"
    acc["assumptions"] = "; ".join(notes)[:300]
    await _save_food_and_reply(
        message, user_id, acc, fallback_dish=name or desc, today_str=today_str,
        is_fix=False,
        extra_note="Оценка по фото, вес примерно. Если что-то не так — напиши одной фразой: «добавь майонез», «это картофель бэби», «400 г».",
    )


def _bar(pct: int, width: int = 12) -> str:
    filled = max(0, min(width, int(round(width * min(pct, 100) / 100))))
    return "▓" * filled + "░" * (width - filled)


def _day_food_block(day_cal, day_prot, day_fat, day_carb, liquid_total, norms) -> str:
    """Сводка дня в стиле «съедено / норма, процент, остаток»."""
    target = norms.get('loss_high') or norms.get('support_high') or 2000
    low = norms.get('loss_low') or target
    prot_t = norms.get('protein_high') or 100
    fat_t = max(1, round(target * 0.30 / 9))
    carb_t = max(1, round(target * 0.45 / 4))
    water_t = norms.get('water_high') or 2000
    pct = int(round(day_cal / target * 100)) if target else 0
    left = target - day_cal
    tail = f"осталось {left}" if left >= 0 else f"перебор {abs(left)}"
    return (
        "🗓 <b>Сегодня:</b>\n"
        f"🔥 Калории: {int(day_cal)} из {low}–{target} ккал\n"
        f"{_bar(pct)} {pct}% · {tail}\n"
        f"🥩 Белки: {day_prot:g} / {prot_t} г\n"
        f"🧈 Жиры: {day_fat:g} / {fat_t} г\n"
        f"🍞 Углеводы: {day_carb:g} / {carb_t} г\n"
        f"💧 Жидкость: {liquid_total} / {water_t} мл"
    )


async def _save_food_and_reply(message, user_id, food_data, fallback_dish, today_str, is_fix=False, extra_note=""):
    cal = food_data.get('calories', 0) or 0
    prot = food_data.get('protein', 0) or 0
    fat = food_data.get('fat', 0) or 0
    carb = food_data.get('carbs', 0) or 0
    weight = food_data.get('weight') or 100
    dish_name = food_data.get('dish') or fallback_dish
    if dish_name:
        dish_name = re.sub(r"\s*\([^)]*(?:примерно|порци|стандарт|~)[^)]*\)", "", dish_name, flags=re.IGNORECASE).strip()
    if dish_name and "%" in dish_name:
        # «Кефир 2,5% (жирность не указана)» — убираем противоречие
        dish_name = re.sub(r"\s*\(жирность не указана\)", "", dish_name, flags=re.IGNORECASE)

    if not dish_name:
        await message.answer("Похоже, это не еда.")
        return

    is_liquid = 1 if food_data.get('is_liquid') else 0
    ml = food_data.get('ml')
    salt = food_data.get('salt', 0) or 0

    try:
        if is_fix:
            database.update_last_food(
                user_id, today_str, dish_name, cal, prot, fat, carb,
                food_data.get('sugar', 0), food_data.get('bad_fat', 0), weight,
                is_liquid=is_liquid, ml=ml, salt=salt
            )
        else:
            meal_id = database.create_meal(user_id, today_str, food_data.get("source_type") or "text")
            database.add_food(
                user_id, today_str, dish_name, cal, prot, fat, carb,
                food_data.get('sugar', 0), food_data.get('bad_fat', 0), weight,
                is_liquid=is_liquid, ml=ml, salt=salt,
                meal_id=meal_id,
                is_estimated=1 if food_data.get("is_estimated") else 0,
                assumptions=food_data.get("assumptions") or "",
            )
            _active_meal[user_id] = meal_id
    except Exception:
        logger.exception("Ошибка сохранения еды (is_fix=%s)", is_fix)
        await message.answer("Не смог сохранить. Попробуй ещё раз.")
        return

    user = database.get_user(user_id)
    norms = _calc_norms(user)
    summary = database.get_day_summary(user_id, today_str)
    liquid_total = database.get_day_liquid(user_id, today_str)

    day_cal = int(summary['calories']) if summary else 0
    day_prot = summary['protein'] if summary else 0
    day_fat = summary['fat'] if summary else 0
    day_carb = summary['carbs'] if summary else 0

    action_word = "исправил" if is_fix else "записал"
    unit = "мл" if is_liquid else "г"
    weight_note = "" if (weight and str(int(weight)) in str(dish_name)) else f" · {weight} {unit}"
    reply_text = f"🍽 <b>{_esc(dish_name)}</b>{weight_note}\n"
    reply_text += f"┌ 🔥 {cal} ккал\n"
    reply_text += f"└ 🥩 Б {prot:g} г · 🧈 Ж {fat:g} г · 🍞 У {carb:g} г\n\n"
    reply_text += _day_food_block(day_cal, day_prot, day_fat, day_carb, liquid_total, norms)
    if user.get('week', 1) == 1:
        pass

    if "(среднее)" in dish_name or "(средняя" in dish_name or "стандарт" in dish_name.lower():
         reply_text += "\n\n<i>Взял средний показатель.</i>"
    elif extra_note:
        reply_text += f"\n\n<i>{extra_note}</i>"

    await message.answer(reply_text, reply_markup=_food_inline_keyboard())

async def _safe_ask_ai(question):
    try: return await _ai(ai.ask_ai_question, question)
    except Exception: logger.exception("Ошибка ai.ask_ai_question"); return None

def _parse_weight(text):
    match = re.search(r"\d+(?:[.,]\d+)?", text or "")
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", "."))
    except ValueError:
        return None

async def main():
    database.init_db()
    logger.info("Бот запущен...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
