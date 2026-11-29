"""Ограничители ввода: в числовые поля нельзя напечатать буквы и мусор."""
from __future__ import annotations


def restrict(entry, chars, max_len=16):
    """Разрешает только символы из chars и не длиннее max_len."""
    w = getattr(entry, "_entry", entry)
    try:
        w.configure(validate="key", validatecommand=(
            w.register(lambda s: len(s) <= max_len and all(ch in chars for ch in s)), "%P"))
    except Exception:  # noqa: BLE001
        pass


def number(entry, max_len=12, minus=True, dot=True):
    chars = set("0123456789")
    if dot:
        chars |= {",", "."}
    if minus:
        chars.add("-")
    restrict(entry, chars, max_len)


def date(entry):
    restrict(entry, set("0123456789-."), 10)


def clock(entry):
    restrict(entry, set("0123456789:"), 8)


def datetime(entry):
    restrict(entry, set("0123456789-.: "), 16)


def tz(entry):
    chars = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/_-+:")
    restrict(entry, chars, 32)


def latlon(entry):
    restrict(entry, set("0123456789.,- ;"), 40)


def levels(entry):
    restrict(entry, set("0123456789-,+ "), 12)


def integer(entry, lo, hi, max_len=6):
    """Целое в диапазоне; буквы, лишние цифры и значения вне диапазона не вводятся."""
    def check(s):
        if len(s) > max_len:
            return False
        if s in ("", "-"):
            return lo < 0
        if not s.lstrip("-").isdigit() or s.count("-") > 1 or "-" in s[1:]:
            return False
        return lo <= int(s) <= hi

    w = getattr(entry, "_entry", entry)
    try:
        w.configure(validate="key", validatecommand=(w.register(check), "%P"))
    except Exception:  # noqa: BLE001
        pass


def float_range(entry, lo, hi, decimals=2, max_len=8):
    """Число с ограничением диапазона и числа знаков после запятой."""
    def check(s):
        if len(s) > max_len:
            return False
        if any(ch not in "0123456789.,-" for ch in s):
            return False
        t = s.replace(",", ".")
        if t in ("", "-", ".", "-."):
            return True
        try:
            v = float(t)
        except ValueError:
            return False
        frac = t.split(".")[1] if "." in t else ""
        return lo <= v <= hi and len(frac) <= decimals

    w = getattr(entry, "_entry", entry)
    try:
        w.configure(validate="key", validatecommand=(w.register(check), "%P"))
    except Exception:  # noqa: BLE001
        pass


def address(entry):
    """Адрес/улица: буквы, цифры, пробел, дефис, точка; без «просто набора цифр»."""
    def check(s):
        if len(s) > 40:
            return False
        if any(ch not in "0123456789 abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                     "абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ-.,'"
                for ch in s):
            return False
        if len(s) > 2 and not any(ch.isalpha() for ch in s):
            return False
        return True

    w = getattr(entry, "_entry", entry)
    try:
        w.configure(validate="key", validatecommand=(w.register(check), "%P"))
    except Exception:  # noqa: BLE001
        pass


def floors(entry):
    """Этажность: числа 1–100, диапазоны и «+», без мусорных длинных чисел."""
    def ok(part):
        part = part.strip()
        if not part:
            return True
        if part.endswith("+"):
            part = part[:-1]
        if "-" in part:
            a, b = part.split("-", 1)
            return a.isdigit() and b.isdigit() and 1 <= int(a) <= 100 and 1 <= int(b) <= 100
        return part.isdigit() and 1 <= int(part) <= 100

    def check(s):
        if len(s) > 12 or any(ch not in "0123456789-,+ " for ch in s):
            return False
        return all(ok(p) for p in s.split(","))

    w = getattr(entry, "_entry", entry)
    try:
        w.configure(validate="key", validatecommand=(w.register(check), "%P"))
    except Exception:  # noqa: BLE001
        pass


def date_mask(var):
    """Дата вводится только цифрами: 20260124 → 2026-01-24.

    Дефисы ставит программа, удалить или напечатать их вручную нельзя.
    Год 1900…текущий, месяц 1–12 (не позже текущего), день по месяцу и не в будущем.
    """
    import datetime

    today = datetime.date.today()
    state = {"raw": ""}

    def digits(s):
        return "".join(ch for ch in str(s) if ch.isdigit())[:8]

    def days_in(y, m):
        if m == 2:
            return 29 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 28
        return 30 if m in (4, 6, 9, 11) else 31

    def valid(raw):
        if len(raw) >= 4:
            y = int(raw[:4])
            if not 1900 <= y <= today.year:
                return False
        if len(raw) >= 5:
            if int(raw[4]) > 1:
                return False
        if len(raw) >= 6:
            y, m = int(raw[:4]), int(raw[4:6])
            if not 1 <= m <= 12:
                return False
            if y == today.year and m > today.month:
                return False
        if len(raw) >= 7:
            if int(raw[6]) > 3:
                return False
        if len(raw) == 8:
            y, m, d = int(raw[:4]), int(raw[4:6]), int(raw[6:8])
            if not 1 <= d <= days_in(y, m):
                return False
            if y == today.year and m == today.month and d > today.day:
                return False
        return True

    def fmt(raw):
        if len(raw) <= 4:
            return raw
        if len(raw) == 5:
            return raw[:4] + "-" + raw[4]
        if len(raw) == 6:
            return raw[:4] + "-" + raw[4:6] + "-"
        return raw[:4] + "-" + raw[4:6] + "-" + raw[6:8]

    state["raw"] = digits(var.get())
    var.set(fmt(state["raw"]))

    def on(*_):
        raw = digits(var.get())
        if valid(raw):
            state["raw"] = raw
        else:
            raw = state["raw"]
        text = fmt(raw)
        if var.get() != text:
            var.set(text)

    var.trace_add("write", on)



def coordinate(entry, limit=90.0, max_len=9):
    def check(s):
        if len(s) > max_len or any(ch not in "0123456789.,-" for ch in s):
            return False
        t = s.replace(",", ".")
        if t in ("", "-", ".", "-."):
            return True
        try:
            v = float(t)
        except ValueError:
            return False
        return -limit <= v <= limit

    w = getattr(entry, "_entry", entry)
    try:
        w.configure(validate="key", validatecommand=(w.register(check), "%P"))
    except Exception:  # noqa: BLE001
        pass


def latlon_pair(entry):
    def check(s):
        if len(s) > 24 or any(ch not in "0123456789.,- ;" for ch in s):
            return False
        parts = [p.strip() for p in s.replace(";", ",").split(",") if p.strip()]
        if len(parts) > 2:
            return False
        for i, p in enumerate(parts):
            try:
                v = float(p.replace(",", "."))
            except ValueError:
                return False
            if i == 0 and not -90 <= v <= 90:
                return False
            if i == 1 and not -180 <= v <= 180:
                return False
        return True

    w = getattr(entry, "_entry", entry)
    try:
        w.configure(validate="key", validatecommand=(w.register(check), "%P"))
    except Exception:  # noqa: BLE001
        pass


def name(entry, max_len=40, digits=False):
    chars = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                "абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ -'.")
    if digits:
        chars |= set("0123456789")
    restrict(entry, chars, max_len)


def tz_values():
    from core import convo
    zones = ["Europe/Moscow", "Europe/Madrid", "Europe/London", "Europe/Berlin",
             "Asia/Yakutsk", "Asia/Novosibirsk", "Asia/Vladivostok", "UTC"]
    out = list(convo.utc_offsets()) + zones   # «Не знаю» + UTC−12…UTC+14, как в «Анализе»
    return list(dict.fromkeys(out))
