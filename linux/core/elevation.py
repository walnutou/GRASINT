"""Высоты и уклон по DEM (OpenTopoData, SRTM 90 м). Бесплатно, без ключа.

Публичный сервер ограничивает частоту: не чаще одного запроса в секунду.
Поэтому профиль считается только для нескольких лучших кандидатов.
"""
from __future__ import annotations

import math
import time

import requests

API = "https://api.opentopodata.org/v1/srtm90m"
UA = {"User-Agent": "GRASINT/1.0"}
_cache = {}
_last_call = [0.0]


def _hav_m(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 6371000.0 * 2 * math.asin(math.sqrt(h))


def _sample(coords, limit=24):
    if len(coords) <= limit:
        return list(coords)
    step = (len(coords) - 1) / (limit - 1)
    return [coords[int(round(i * step))] for i in range(limit)]


def profile(coords, samples=20):
    """Уклон по цепочке (lat, lon). Возвращает метры, проценты и направление."""
    pts = _sample([(float(a), float(b)) for a, b in coords if a is not None and b is not None], samples)
    if len(pts) < 2:
        return {"error": "мало точек"}
    key = tuple((round(a, 6), round(b, 6)) for a, b in pts)
    if key in _cache:
        return _cache[key]
    wait = 1.05 - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.time()
    try:
        r = requests.get(API, params={"locations": "|".join(f"{a:.6f},{b:.6f}" for a, b in pts)},
                         headers=UA, timeout=30)
        if r.status_code != 200:
            return {"error": f"DEM {r.status_code}"}
        results = r.json().get("results") or []
    except requests.RequestException as e:
        return {"error": str(e)[:120]}
    elev = [x.get("elevation") for x in results]
    pairs = [(p, e) for p, e in zip(pts, elev, strict=False) if e is not None]
    if len(pairs) < 2:
        return {"error": "нет высот"}
    length = sum(_hav_m(pairs[i][0], pairs[i + 1][0]) for i in range(len(pairs) - 1))
    if length < 5:
        return {"error": "слишком короткий участок"}
    gains, losses, max_grade = 0.0, 0.0, 0.0
    for (a, ea), (b, eb) in zip(pairs, pairs[1:], strict=False):
        d = _hav_m(a, b)
        if d < 1:
            continue
        dz = eb - ea
        if dz > 0:
            gains += dz
        else:
            losses -= dz
        max_grade = max(max_grade, abs(dz) / d * 100.0)
    net = pairs[-1][1] - pairs[0][1]
    grade = net / length * 100.0
    if grade > 0.7:
        slope, slope_ru = "up", "в гору"
    elif grade < -0.7:
        slope, slope_ru = "down", "под гору"
    else:
        slope, slope_ru = "flat", "ровно"
    out = {
        "start_m": round(pairs[0][1], 1),
        "end_m": round(pairs[-1][1], 1),
        "ascent_m": round(gains, 1),
        "descent_m": round(losses, 1),
        "grade_pct": round(grade, 1),
        "max_grade_pct": round(max_grade, 1),
        "slope": slope,
        "slope_ru": slope_ru,
        "length_km": round(length / 1000.0, 3),
    }
    _cache[key] = out
    return out
