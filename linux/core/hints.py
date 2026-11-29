"""Подсказки по стране: сторона движения и письменность надписей.

Работают как «мягкий фильтр»: вероятности стран от нейросети умножаются на вес.
Страна, не подходящая под подсказку, практически обнуляется (в миллион раз), но не исключается совсем — на случай,
если подсказка введена или распознана с ошибкой.
Номерные знаки, разметка и столбики сюда не входят: надёжной базы для них у программы нет.
"""
import unicodedata
from collections import Counter

SIDES = {"any": "Не знаю", "left": "Левостороннее", "right": "Правостороннее"}

SCRIPTS = {
    "auto": "Авто (по тексту на фото)", "none": "Не использовать", "latin": "Латиница", "cyrillic": "Кириллица",
    "greek": "Греческий", "arabic": "Арабский / персидский", "hebrew": "Иврит", "devanagari": "Деванагари",
    "bengali": "Бенгальский", "other_indic": "Тамильский, телугу и др. индийские", "thai": "Тайский",
    "khmer": "Кхмерский", "lao": "Лаосский", "myanmar": "Бирманский", "georgian": "Грузинский",
    "armenian": "Армянский", "ethiopic": "Эфиопский", "han": "Иероглифы (китайские)", "kana": "Хирагана / катакана",
    "hangul": "Хангыль (корейский)",
}

_RANGES = [
    ("latin", 0x0041, 0x024F), ("cyrillic", 0x0400, 0x052F), ("greek", 0x0370, 0x03FF), ("greek", 0x1F00, 0x1FFF),
    ("arabic", 0x0600, 0x06FF), ("arabic", 0x0750, 0x077F), ("arabic", 0xFB50, 0xFDFF), ("arabic", 0xFE70, 0xFEFF),
    ("hebrew", 0x0590, 0x05FF), ("armenian", 0x0530, 0x058F), ("devanagari", 0x0900, 0x097F),
    ("bengali", 0x0980, 0x09FF), ("other_indic", 0x0A00, 0x0DFF), ("thai", 0x0E00, 0x0E7F),
    ("lao", 0x0E80, 0x0EFF), ("myanmar", 0x1000, 0x109F), ("georgian", 0x10A0, 0x10FF),
    ("ethiopic", 0x1200, 0x137F), ("khmer", 0x1780, 0x17FF), ("hangul", 0x1100, 0x11FF),
    ("hangul", 0x3130, 0x318F), ("hangul", 0xAC00, 0xD7AF), ("kana", 0x3040, 0x30FF), ("han", 0x3400, 0x4DBF),
    ("han", 0x4E00, 0x9FFF),
]

_LANG_SCRIPT = {
    "cyrillic": "ru uk be bg sr mk kk ky tg mn tt ba cv os ce ab kv udm myv mdf chm sah bua xal tyv ady kbd krc av "
                "inh nog cau tut mns uz",
    "greek": "el", "arabic": "ar fa ur ps ku sd ug ckb prs", "hebrew": "he iw yi", "devanagari": "hi ne mr sa kok mai bho doi",
    "bengali": "bn as", "other_indic": "ta te kn ml gu pa si or", "thai": "th", "lao": "lo", "khmer": "km",
    "myanmar": "my", "georgian": "ka", "armenian": "hy", "ethiopic": "am ti",
    "han": "zh ja", "kana": "ja", "hangul": "ko",
}
LANG_TO_SCRIPTS: dict = {}
for _s, _langs in _LANG_SCRIPT.items():
    for _l in _langs.split():
        LANG_TO_SCRIPTS.setdefault(_l, set()).add(_s)
LANG_TO_SCRIPTS.setdefault("ko", set()).add("han")  # ханча встречается на вывесках


def script_of_char(ch: str):
    cp = ord(ch)
    for name, lo, hi in _RANGES:
        if lo <= cp <= hi:
            return name
    return None


def count_scripts(text: str) -> Counter:
    c = Counter()
    for ch in text:
        if ch.isalpha() or unicodedata.category(ch).startswith("Lo"):
            s = script_of_char(ch)
            if s:
                c[s] += 1
    return c


def dominant_script(text: str):
    """Основная письменность текста: «не латиница» побеждает, если её заметная доля; иначе latin; иначе None."""
    c = count_scripts(text)
    total = sum(c.values())
    if total < 3:
        return None
    non_latin = {k: v for k, v in c.items() if k != "latin"}
    if non_latin:
        k, v = max(non_latin.items(), key=lambda kv: kv[1])
        if v >= 3 and v / total >= 0.25:
            return k
    return "latin" if c.get("latin", 0) >= 3 else None

