"""Широта по длине тени.

Длина тени даёт высоту солнца: h = atan(1 / (тень / высота)). Дальше ищем
широты, где в это время суток солнце стоит на такой высоте. Долгота
неизвестна, поэтому берём меридиан часового пояса — это даёт полосу
широт ±3°, которой достаточно, чтобы отсечь чужие регионы.

Это подсказка, а не приговор: при облачной погоде и съёмке не в полдень
полоса расширяется.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from . import sun

STEP = 0.5
LAT_MIN, LAT_MAX = -60.0, 78.0


def elevation(ratio: float | None) -> float | None:
    """Высота солнца по отношению тень/высота."""
    try:
        r = float(ratio)
    except (TypeError, ValueError):
        return None
    if r <= 0:
        return None
    return math.degrees(math.atan(1.0 / r))


def band(ratio: float | None, date_s: str, time_s: str, tz_off: float | None,
         tol: float = 3.0, step: float = STEP) -> dict | None:
    """Полосы широт, где солнце стоит на нужной высоте.

    Возвращает {"observed": °, "bands": [{"lat_min","lat_max","center"}],
    "tz": часовой пояс, "lon": меридиан пояса} или None.
    """
    alt = elevation(ratio)
    if alt is None or not date_s or not time_s:
        return None
    try:
        tz = timezone(timedelta(hours=float(tz_off or 0.0)))
        dt = datetime.fromisoformat(f"{date_s}T{time_s}:00").replace(tzinfo=tz)
    except (TypeError, ValueError):
        return None
    lon = float(tz_off or 0.0) * 15.0
    hits, lat = [], LAT_MIN
    while lat <= LAT_MAX:
        try:
            _, a = sun.position(dt, lat, lon)
        except (ValueError, OverflowError):
            lat += step
            continue
        if abs(a - alt) <= tol:
            hits.append(lat)
        lat += step
    if not hits:
        return None
    bands = []
    start = prev = hits[0]
    for x in hits[1:]:
        if x - prev > step * 1.5:
            bands.append({"lat_min": round(start, 2), "lat_max": round(prev, 2),
                          "center": round((start + prev) / 2, 2)})
            start = x
        prev = x
    bands.append({"lat_min": round(start, 2), "lat_max": round(prev, 2),
                  "center": round((start + prev) / 2, 2)})
    return {"observed": round(alt, 2), "bands": bands, "tz": float(tz_off or 0.0),
            "lon": round(lon, 2), "tolerance": tol}


def match(lat: float | None, info: dict | None) -> str:
    """ok — в полосе, near — рядом (≤3°), far — далеко, none — нет данных."""
    if lat is None or not info:
        return "none"
    try:
        lat = float(lat)
    except (TypeError, ValueError):
        return "none"
    best = min((min(abs(lat - b["lat_min"]), abs(lat - b["lat_max"]))
                if not (b["lat_min"] <= lat <= b["lat_max"]) else 0.0
                for b in info["bands"]), default=999.0)
    if best == 0.0:
        return "ok"
    return "near" if best <= 3.0 else "far"


def text(info: dict | None, limit: int = 3) -> str:
    if not info or not info.get("bands"):
        return ""
    parts = []
    for b in info["bands"][:limit]:
        parts.append(f"{b['lat_min']:.1f}…{b['lat_max']:.1f}°")
    return f"солнце {info['observed']:.1f}° над горизонтом → широта " + ", ".join(parts)
