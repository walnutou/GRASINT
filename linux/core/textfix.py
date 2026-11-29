"""Мягкая правка OCR: частые ошибки и похожие названия городов.

Не «угадывает» произвольно: меняет слово только если оно близко к известному
городу/частому слову. Оригинал сохраняется в raw.
"""
from __future__ import annotations

import difflib

COMMON = {
    "маназин": "магазин", "магаэин": "магазин", "мaгазин": "магазин",
    "кафэ": "кафе", "кафe": "кафе", "кофейня": "кофейня",
    "улмца": "улица", "улицa": "улица", "ул.": "улица",
    "харбин": "Харбин", "харбнн": "Харбин",
}


def _norm(s: str) -> str:
    return " ".join(str(s or "").lower().replace("ё", "е").split())


def _latin_lookalike(s: str) -> str:
    table = str.maketrans({
        "a": "а", "b": "ь", "c": "с", "e": "е", "h": "н", "k": "к",
        "m": "м", "o": "о", "p": "р", "t": "т", "x": "х", "y": "у",
        "A": "А", "B": "В", "C": "С", "E": "Е", "H": "Н", "K": "К",
        "M": "М", "O": "О", "P": "Р", "T": "Т", "X": "Х", "Y": "У",
    })
    return s.translate(table)


_CITIES = None


def _cities():
    global _CITIES
    if _CITIES is not None:
        return _CITIES
    try:
        import geonamescache
        gc = geonamescache.GeonamesCache()
        names = set()
        for c in gc.get_cities().values():
            n = str(c.get("name") or "").strip()
            if len(n) >= 4:
                names.add(n)
        _CITIES = sorted(names | {"Харбин", "Москва", "Санкт-Петербург", "Владивосток",
                                  "Хабаровск", "Иркутск", "Сочи", "Казань", "Новосибирск"})
    except Exception:  # noqa: BLE001
        _CITIES = []
    return _CITIES


def fix_text(text: str) -> tuple[str, str | None]:
    """Вернуть (исправленный текст, исходный вариант или None)."""
    raw = str(text or "").strip()
    n = _norm(raw)
    if n in COMMON:
        return COMMON[n], raw
    # латинские двойники → кириллица, затем ищем близкий город
    cand = _latin_lookalike(raw)
    nc = _norm(cand)
    best, score = None, 0.0
    for city in _cities():
        r = difflib.SequenceMatcher(None, nc, _norm(city)).ratio()
        if r > score:
            best, score = city, r
    if best and score >= 0.58 and len(nc) >= 4:
        return best, raw
    return raw, None


def fix_items(items, min_conf: float = 0.95):
    """Поправить элементы OCR; вернуть список с полями raw/corrected."""
    out = []
    for it in items or []:
        text = str(it.get("text") or "")
        fixed, raw = fix_text(text)
        if fixed != text:
            it = dict(it)
            it["raw"] = raw or text
            it["text"] = fixed
            it["corrected"] = True
        out.append(it)
    return out
