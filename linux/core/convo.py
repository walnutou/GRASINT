"""Подсказки из переписки: часовой пояс, температура, погода на конкретную дату.

Порядок: часовой пояс (мгновенно, из zoneinfo) → погода на дату (сеть, параллельно по городам).
Фильтр получает метод prefetch(pool): pipeline вызывает его до predict, чтобы погода скачалась
одним залпом, а не по одному городу.
"""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import logbus, weather

log = logbus.get("convo")


def utc_offsets():
    out = ["Не знаю"]
    for h in range(-12, 15):
        out.append(f"UTC{'+' if h >= 0 else ''}{h}")
    return out


def fmt_offset(h: float) -> str:
    return f"UTC{'+' if h >= 0 else '-'}{abs(h):g}"


def area_offsets(gaz, pre: dict, day=None):
    """Смещения UTC (в часах), которые бывают в выбранной области поиска на дату разговора.
    None — область не выбрана (или нет справочника): тогда пояс выбирает человек. Одно значение — пояс определён однозначно."""
    if gaz is None:
        return None
    regs = set(pre.get("regions") or [])
    iso = pre.get("country")
    area = pre.get("area")
    city = (pre.get("city") or "").strip()
    if not (regs or iso or area or city):
        return None
    import math
    from datetime import datetime
    from zoneinfo import ZoneInfo

    day = day or date.today()
    cities = gaz._all
    if regs:
        riso = iso or "RU"
        sel = [c for c in cities if c["iso"] == riso and c.get("admin1") in regs]
    elif iso:
        sel = [c for c in cities if c["iso"] == iso]
    else:
        sel = list(cities)
    if area:
        def km(c):
            p1, p2 = math.radians(c["lat"]), math.radians(area["lat"])
            a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(area["lon"] - c["lon"]) / 2) ** 2
            return 6371 * 2 * math.asin(math.sqrt(a))
        sel = [c for c in sel if km(c) <= area["km"]]
    elif city and not regs:
        from . import geocode

        hit = geocode._offline(f"{city}, {gaz.countries.get(iso, '')}" if iso else city, gaz)
        if hit:
            sel = [gaz.nearest(hit["lat"], hit["lon"])]
    out = set()
    for tz in {c.get("tz") for c in sel if c.get("tz")}:
        try:
            off = datetime(day.year, day.month, day.day, 12, tzinfo=ZoneInfo(tz)).utcoffset()
        except Exception:  # noqa: BLE001
            continue
        if off is not None:
            out.add(off.total_seconds() / 3600)
    return out or None


def parse_offset(label):
    if not label or label == "Не знаю":
        return None
    try:
        return float(label.replace("UTC", "").replace(" ", ""))
    except ValueError:
        return None


def _tz_ok(city, offset_h):
    tz = city.get("tz")
    if not tz:
        return True
    try:
        off = ZoneInfo(tz).utcoffset(datetime.now())
        return off is not None and abs(off.total_seconds() / 3600 - offset_h) < 1.0
    except Exception:  # noqa: BLE001
        return True


class ConvFilter:
    """Фильтр по подсказкам из переписки. Вызывается как функция от города, но сначала требует prefetch."""

    def __init__(self, tz_offset, temp_label, weather_label, date_str):
        self.tz_offset = tz_offset
        self.temp_label = temp_label
        self.weather_label = weather_label
        self.date_str = date_str
        self._prefetched = False
        self._temp_fn = weather.temp_filter(temp_label, date_str) if date_str else None
        self._weather_fn = weather.weather_filter(weather_label, date_str) if date_str else None

    def prefetch(self, cities):
        """Скачивает погоду на дату для всего пула городов сразу. Идемпотентно."""
        if self._prefetched or not self.date_str:
            return
        self._prefetched = True
        if self._temp_fn is None and self._weather_fn is None:
            return
        weather.prefetch(cities, self.date_str)

    def __call__(self, city):
        if self.tz_offset is not None and not _tz_ok(city, self.tz_offset):
            return False
        if self._temp_fn is not None and not self._temp_fn(city):
            return False
        if self._weather_fn is not None and not self._weather_fn(city):
            return False
        return True


def build(pre: dict):
    """Собирает фильтр из полей UI. None — если подсказок нет."""
    tz = parse_offset(pre.get("conv_tz"))
    temp = pre.get("conv_temp", "Не знаю")
    wthr = pre.get("conv_weather", "Не знаю")
    date_str = (pre.get("conv_date") or "").strip()
    if not date_str:
        date_str = date.today().isoformat()
    try:
        d = date.fromisoformat(date_str)
        if d > date.today():
            date_str = date.today().isoformat()
    except ValueError:
        date_str = date.today().isoformat()
    if tz is None and temp == "Не знаю" and wthr == "Не знаю":
        return None
    return ConvFilter(tz, temp, wthr, date_str)


def summary(pre: dict) -> str:
    parts = []
    if parse_offset(pre.get("conv_tz")):
        parts.append(f"пояс {pre['conv_tz']}")
    if pre.get("conv_temp", "Не знаю") != "Не знаю":
        parts.append(f"темп. {pre['conv_temp']}")
    if pre.get("conv_weather", "Не знаю") != "Не знаю":
        parts.append(pre["conv_weather"].lower())
    if parts and pre.get("conv_date"):
        parts.append(f"на {pre['conv_date']}")
    return "  ·  ".join(parts) if parts else "не задано"