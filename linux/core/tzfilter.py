"""Часовой пояс из метаданных → какие города подходят.

Если в EXIF есть пояс камеры (OffsetTime) или время спутников GPS, известно, в каком UTC-смещении снимали.
Город, у которого на эту дату другое смещение, менее вероятен (камера могла не переводить часы, поэтому по умолчанию это
мягкий вес, а не запрет). Для РФ это сразу сужает регионы: UTC+9 — Якутия, Забайкалье, Амурская область и т. д.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import logbus
from .regions import RU_REGIONS

log = logbus.get("tz")
MODES = {"off": "Выкл", "soft": "Мягко (рекомендуется)", "strict": "Строго"}
SOFT_WEIGHT = 0.05
_cache: dict = {}


def _parse_off(s):
    import re

    m = re.fullmatch(r"([+-])(\d{2}):(\d{2})", (s or "").strip())
    if not m:
        return None
    d = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
    return -d if m.group(1) == "-" else d


def photo_offset(exif: dict):
    """(смещение, откуда известно, локальное время съёмки) или (None, '', None)."""
    taken = (exif or {}).get("taken") or {}
    gps = (exif or {}).get("gps") or {}
    local = None
    try:
        local = datetime.fromisoformat(taken["local"]) if taken.get("local") else None
    except ValueError:
        local = None
    off = _parse_off(taken.get("offset", ""))
    if off is not None:
        return off, "пояс камеры (OffsetTime)", local
    ts = str(gps.get("timestamp_utc") or "")
    if local is not None and ts:
        import re

        m = re.match(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{1,2}):(\d{2}):(\d{2})", ts)
        if m:
            try:
                utc = datetime(*(int(x) for x in m.groups()))
            except ValueError:
                utc = None
            if utc is not None:
                q = round((local - utc).total_seconds() / 900) * 900
                if abs(q) <= 14 * 3600:
                    return timedelta(seconds=q), "время спутников GPS", local
    return None, "", local


def fmt(off: timedelta) -> str:
    m = int(off.total_seconds() // 60)
    sign = "+" if m >= 0 else "-"
    m = abs(m)
    return f"UTC{sign}{m // 60}" + (f":{m % 60:02d}" if m % 60 else "")


def city_offset(c: dict, local):
    tz = c.get("tz")
    if not tz:
        return None
    key = (tz, local.date() if local else None)
    if key not in _cache:
        try:
            when = local or datetime(2024, 1, 15, 12)
            _cache[key] = ZoneInfo(tz).utcoffset(when)
        except Exception:  # noqa: BLE001
            _cache[key] = None
    return _cache[key]


def make(exif: dict, mode: str):
    """(вес города 0..1 или None, фильтр города или None, описание {offset, source, regions})."""
    off, src, local = photo_offset(exif)
    if off is None or mode == "off":
        return None, None, None

    def match(c):
        co = city_offset(c, local)
        return co is None or co == off

    info = {"offset": fmt(off), "source": src}
    if mode == "strict":
        return None, match, info
    return (lambda c: 1.0 if match(c) else SOFT_WEIGHT), None, info


def region_codes_for(gaz, exif: dict) -> list:
    """Коды областей РФ, где на дату съёмки действует это смещение: [(код, число городов)], больше городов — раньше."""
    off, _src, local = photo_offset(exif)
    if off is None or gaz is None:
        return []
    codes = {}
    for c in gaz.cities.get("RU", []):
        if city_offset(c, local) == off and c.get("admin1") in RU_REGIONS:
            codes[c["admin1"]] = codes.get(c["admin1"], 0) + 1
    return sorted(codes.items(), key=lambda kv: -kv[1])


def regions_for(gaz, exif: dict, limit=8) -> list:
    """Названия областей РФ для этого смещения (для подписей)."""
    names = [RU_REGIONS[k] for k, _ in region_codes_for(gaz, exif)]
    return names[:limit] + (["…"] if len(names) > limit else [])
