"""Погода на конкретную дату для каждого города-кандидата.

Из переписки обычно известны условия («-25», «снег идёт») и дата разговора.
Для каждого города скачиваем фактическую погоду Open-Meteo на эту дату и сверяем:
не сходится — город отбрасывается до того, как StreetCLIP его увидит.

Кэш: cache/weather/<YYYY-MM-DD>.json — {«lat,lon»: {t_min, t_max, t_avg, precip, snow, codes}}.
Один файл на дату: повторный анализ в тот же день не бьёт по сети.
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

import requests

from . import logbus
from .paths import CACHE_DIR

log = logbus.get("weather")

FORECAST = "https://api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
WEATHER_DIR = CACHE_DIR / "weather"
WEATHER_DIR.mkdir(exist_ok=True)
UA = {"User-Agent": "GRASINT/1.0 (personal research tool)"}
DAILY = "temperature_2m_max,temperature_2m_min,precipitation_sum,snowfall_sum,weather_code"

# Диапазоны температур (совпадают со шкалой в UI) и погодные коды WMO из Open-Meteo.
TEMPS = [
    "Не знаю", "Ниже -30°C", "-30..-20°C", "-20..-10°C", "-10..0°C",
    "0..+10°C", "+10..+20°C", "+20..+30°C", "Выше +30°C",
]
TEMP_RANGES = {
    "Ниже -30°C": (-60, -30), "-30..-20°C": (-30, -20), "-20..-10°C": (-20, -10),
    "-10..0°C": (-10, 0), "0..+10°C": (0, 10), "+10..+20°C": (10, 20),
    "+20..+30°C": (20, 30), "Выше +30°C": (30, 60),
}
WEATHER = ["Не знаю", "Ясно", "Облачно", "Дождь", "Снег", "Туман", "Гроза"]

_CACHE = {"date": None, "data": {}}  # одна дата в памяти: больше обычно и не надо


def _key(lat, lon):
    return f"{round(lat, 3):.3f},{round(lon, 3):.3f}"


def _endpoint(date_str):
    """Сегодня и до 16 дней назад — forecast, старше — archive. Возвращает (url, ok)."""
    try:
        d = date.fromisoformat(date_str)
    except (ValueError, TypeError):
        return None
    delta = (date.today() - d).days
    if delta < 0:
        return None  # будущее — Open-Meteo прогноз даёт до 16 дней, но зачем
    return FORECAST if delta <= 16 else ARCHIVE


def _file_for(date_str):
    return WEATHER_DIR / f"{date_str}.json"


def _load_date(date_str):
    """Загружает кэш для даты. Возвращает dict {key: {...}}."""
    if _CACHE["date"] == date_str:
        return _CACHE["data"]
    f = _file_for(date_str)
    if f.exists():
        try:
            _CACHE["date"] = date_str
            _CACHE["data"] = json.loads(f.read_text(encoding="utf-8"))
            return _CACHE["data"]
        except (OSError, ValueError):
            pass
    _CACHE["date"] = date_str
    _CACHE["data"] = {}
    return _CACHE["data"]


def _save_date(date_str):
    if _CACHE["date"] != date_str:
        return
    try:
        _file_for(date_str).write_text(json.dumps(_CACHE["data"], ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        log.warning("кэш погоды не сохранился: %s", e)


def _fetch_one(lat, lon, date_str, url):
    import time as _t

    try:
        r = None
        for attempt in range(4):             # Open-Meteo отвечает 429/503 при частых запросах — ждём и повторяем
            r = requests.get(url, params={
                "latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}",
                "start_date": date_str, "end_date": date_str,
                "daily": DAILY, "timezone": "auto",
            }, headers=UA, timeout=30)
            if r.status_code not in (429, 502, 503, 504):
                break
            _t.sleep(1.5 * (attempt + 1))
        r.raise_for_status()
        d = r.json().get("daily") or {}
        if not d.get("time"):
            return None
        t_max = (d.get("temperature_2m_max") or [None])[0]
        t_min = (d.get("temperature_2m_min") or [None])[0]
        precip = (d.get("precipitation_sum") or [0])[0] or 0
        snow = (d.get("snowfall_sum") or [0])[0] or 0
        code = (d.get("weather_code") or [None])[0]
        avg = None
        if t_max is not None and t_min is not None:
            avg = round((float(t_max) + float(t_min)) / 2, 1)
        return {"t_max": t_max, "t_min": t_min, "t_avg": avg,
                "precip": float(precip), "snow": float(snow),
                "codes": [int(code)] if code is not None else []}
    except (requests.RequestException, ValueError, IndexError) as e:
        log.debug("погода %s,%s на %s: %s", lat, lon, date_str, e)
        return None


def prefetch(cities, date_str, on_progress=None, cancel=None, workers=3):
    """Скачивает погоду на дату для списка городов. Уже в кэше — пропускает.

    on_progress(текст, доля). Возвращает {'new', 'skipped', 'errors'}.
    """
    say = on_progress or (lambda m, f=None: None)
    url = _endpoint(date_str)
    if url is None:
        return {"new": 0, "skipped": 0, "errors": 0}
    data = _load_date(date_str)
    todo = []
    for c in cities:
        lat, lon = c.get("lat"), c.get("lon")
        if lat is None or lon is None:
            continue
        k = _key(lat, lon)
        if k in data:
            continue
        todo.append((k, lat, lon))
    if not todo:
        return {"new": 0, "skipped": len(cities), "errors": 0}
    log.info("погода %s: скачиваю для %d городов (было в кэше %d)", date_str, len(todo), len(cities) - len(todo))
    t0 = time.time()
    new, errors, done = 0, 0, 0

    def one(item):
        k, lat, lon = item
        return k, _fetch_one(lat, lon, date_str, url)

    with ThreadPoolExecutor(workers) as ex:
        futs = [ex.submit(one, t) for t in todo]
        for f in as_completed(futs):
            if cancel is not None and cancel.is_set():
                break
            k, res = f.result()
            done += 1
            if res:
                data[k] = res
                new += 1
            else:
                errors += 1
            if done % 25 == 0:
                say(f"Погода: {done} из {len(todo)}  ·  скачано {new}, ошибок {errors}", done / len(todo))
                _save_date(date_str)
    _save_date(date_str)
    log.info("погода %s: +%d, ошибок %d, за %.1f с", date_str, new, errors, time.time() - t0)
    return {"new": new, "skipped": len(cities) - len(todo), "errors": errors}


def get(lat, lon, date_str):
    """Погода для точки или None. Сеть не трогает: предполагается предварительный prefetch."""
    if lat is None or lon is None or not date_str:
        return None
    return _load_date(date_str).get(_key(lat, lon))


# ---------- фильтры ----------
def temp_filter(label, date_str):
    """Оставляет города, где средняя температура дня попадает в указанный диапазон ±5°C."""
    rng = TEMP_RANGES.get(label)
    if rng is None:
        return None
    lo, hi = rng

    def ok(city):
        w = get(city.get("lat"), city.get("lon"), date_str)
        if not w or w.get("t_avg") is None:
            return True
        t = w["t_avg"]
        return (lo - 5) <= t <= (hi + 5)
    return ok


def weather_filter(label, date_str):
    """Оставляет города, где фактическая погода совпадает с описанной."""
    if not label or label == "Не знаю":
        return None

    def ok(city):
        w = get(city.get("lat"), city.get("lon"), date_str)
        if not w:
            return True
        codes = w.get("codes") or []
        snow = w.get("snow") or 0
        precip = w.get("precip") or 0
        if label == "Снег":
            return snow > 0 or any(c in (71, 73, 75, 77, 85, 86) for c in codes)
        if label == "Дождь":
            return precip >= 0.5 or any(51 <= c <= 67 or 80 <= c <= 82 for c in codes)
        if label == "Ясно":
            return any(c in (0, 1) for c in codes) and not any(c >= 51 for c in codes)
        if label == "Облачно":
            return any(c in (2, 3) for c in codes) and not any(c >= 51 for c in codes)
        if label == "Туман":
            return any(c in (45, 48) for c in codes)
        if label == "Гроза":
            return any(c in (95, 96, 99) for c in codes)
        return True
    return ok

