"""Погода по фото: погода, температура, ветер, сезон и время суток.

Один снимок не измеряет температуру и скорость ветра — это оценки с широкой погрешностью.
Поэтому наружу отдаются диапазоны, вероятности и список визуальных признаков, а не «точные» числа.
Если в EXIF есть координаты и время, температура дополнительно сверяется с архивом Open-Meteo.
"""
import math
import threading
from datetime import datetime, timedelta, timezone

import numpy as np
import requests
from PIL import Image, ImageOps

from . import exif as exif_mod
from . import logbus, sun, weather_heads, weather_temp, weather_wind
from .terrain import clip_feature

log = logbus.get("weather_photo")


def favor_clear(weather, blue_sky):
    """Чистое голубое небо перевешивает «снег на земле»: снег — не облачность."""
    snow = float(weather.get("снег", 0.0)) + float(weather.get("дождь", 0.0))
    if blue_sky >= 0.25 and snow > 0:
        return _blend([(0.5, weather), (0.5, {"ясно": 1.0})])
    return weather


def plausible_options(options, low, high):
    """Убирает физически нелепые варианты: дождь при −15 °C, снег при +10 °C."""
    try:
        mid = (float(low) + float(high)) / 2.0
    except (TypeError, ValueError):
        return list(options or [])
    bad = set()
    if mid <= 0.5:
        bad |= {"дождь", "rain/storm", "rain/strom", "гроза", "ливень"}
    if mid >= 3.0:
        bad |= {"снег", "snow/frosty"}
    return [o for o in (options or []) if str(o.get("label")) not in bad]


def band5(low, high):
    """Температура «с коэффициентом 5»: пятиградусный интервал, в котором лежит середина оценки."""
    try:
        mid = (float(low) + float(high)) / 2.0
    except (TypeError, ValueError):
        return None
    base = int(math.floor(mid / 5.0) * 5)
    # не перескакиваем через ноль, если вся оценка по одну сторону
    if float(high) < 0 and base + 5 >= 0:
        base -= 5
    if float(low) > 0 and base <= 0:
        base = 5
    return base, base + 5


def band5_text(low, high):
    band = band5(low, high)
    if band is None:
        return "не определить"
    a, b = band
    fmt = lambda v: "0" if v == 0 else f"{v:+d}"  # noqa: E731
    return f"{fmt(a)} … {fmt(b)} °C"

WEATHER_REPO = "prithivMLmods/Weather-Image-Classification"

WEATHER_RU = {
    "sun/clear": "ясно",
    "cloudy/overcast": "облачно",
    "rain/storm": "дождь",
    "rain/strom": "дождь",
    "snow/frosty": "снег",
    "foggy/hazy": "туман",
}
WEATHER_PROMPTS = {
    "ясно": ["a photo of a clear blue sky", "a sunny day with sharp shadows", "bright sunlight, no clouds"],
    "облачно": ["a photo of an overcast sky", "a cloudy day without rain", "grey clouds covering the sky"],
    "дождь": ["a photo of rain", "a rainy day with wet ground", "rain streaks and puddles"],
    "снег": ["a photo of falling snow", "a snowy winter landscape", "snow on the ground and trees"],
    "туман": ["a photo of fog", "a hazy misty landscape", "low visibility in fog"],
    "гроза": ["a photo of a thunderstorm", "dark storm clouds with lightning", "heavy stormy sky"],
}
SEASON_RU = {"winter": "зима", "spring": "весна", "summer": "лето", "autumn": "осень"}
SEASON_PROMPTS = {
    "winter": ["a winter landscape with snow and bare trees", "frozen ground, snow and ice", "cold winter scene"],
    "spring": ["a spring landscape with young green leaves and blossoms", "melting snow and fresh buds", "spring flowers"],
    "summer": ["a summer landscape with lush green trees", "dense green foliage in summer", "hot sunny summer day"],
    "autumn": ["an autumn landscape with yellow and red leaves", "fallen leaves on the ground", "autumn trees"],
}
DAY_RU = {"morning": "утро", "day": "день", "evening": "вечер", "night": "ночь", "twilight": "сумерки"}
DAY_PROMPTS = {
    "morning": ["a photo taken at sunrise", "early morning light", "morning golden light"],
    "day": ["a photo taken at midday", "bright daylight", "the sun high in the sky"],
    "evening": ["a photo taken at sunset", "evening golden light", "dusk with warm light"],
    "night": ["a photo taken at night", "dark night scene with artificial lights", "night sky"],
    "twilight": ["a photo taken at twilight", "blue hour", "dim light after sunset"],
}
WIND_SEA_PROMPTS = {
    "0-1": ["glassy calm sea, mirror-like water", "calm ocean without waves"],
    "2-3": ["small ripples on the sea, no whitecaps", "light breeze over the water"],
    "4-5": ["small waves with scattered whitecaps", "choppy sea with some foam"],
    "6-7": ["many whitecaps, rough sea, spray", "strong wind waves with foam"],
    "8+": ["stormy sea, very large waves, heavy foam and spray", "violent storm at sea with huge waves"],
}
WIND_LAND_PROMPTS = {
    "0-1": ["a calm day, still trees, smoke rising straight up", "no wind, leaves motionless"],
    "2-3": ["a light breeze moving leaves", "small flags gently moving"],
    "4-5": ["moderate wind, trees swaying, flags extended", "dust and leaves blown by wind"],
    "6-7": ["strong wind bending trees", "flags flapping hard, branches swaying"],
    "8+": ["storm with broken branches and flying debris", "violent wind damage, trees uprooted"],
}
TEMP_PROMPTS = [
    ("<-10", -40, -10, "сильный мороз", ["deep snow, ice, frost, heavy winter clothes", "freezing winter scene"]),
    ("-10..0", -10, 0, "мороз", ["cold winter day with snow", "people in warm winter coats"]),
    ("0..5", 0, 5, "холодно", ["cold spring day with jackets", "chilly weather, bare trees"]),
    ("5..10", 5, 10, "прохладно", ["cool autumn day with jackets", "mild cold weather"]),
    ("10..15", 10, 15, "умеренно", ["mild spring day with light jackets", "comfortable cool weather"]),
    ("15..20", 15, 20, "тепло", ["warm day with light clothing", "pleasant spring weather"]),
    ("20..25", 20, 25, "тепло", ["warm summer day, short sleeves", "sunny pleasant weather"]),
    ("25..30", 25, 30, "жарко", ["hot summer day, bright sun", "people in summer clothes"]),
    (">30", 30, 50, "очень жарко", ["very hot desert or tropical day", "heat haze and strong sun"]),
]
SEA_PROMPTS = {
    "sea": ["a photo of the open sea or ocean", "ocean waves and horizon", "seashore with open water"],
    "other": ["a photo of land without sea", "a city street or forest", "a lake or river, not the open sea"],
}

_clip = {"model": None, "proc": None}
_clip_lock = threading.Lock()
_wcls = {"model": None, "proc": None, "error": ""}
_wcls_lock = threading.Lock()
_meteo_cache = {}
_meteo_lock = threading.Lock()


class Cancelled(Exception):
    """Пользователь остановил определение погоды."""


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


# ---------------------------------------------------------------- модели ----
def _clip_model(model_dir=None):
    """CLIP ViT-B/32 уже используется в Terrain; здесь тот же экземпляр, без второй копии."""
    with _clip_lock:
        if _clip["model"] is None:
            from transformers import CLIPModel, CLIPProcessor

            kw = {"cache_dir": str(model_dir)} if model_dir else {}
            _clip["model"] = CLIPModel.from_pretrained("openai/clip-vit-base-patch32", **kw).eval()
            _clip["proc"] = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32", **kw)
    return _clip["model"], _clip["proc"]


def _weather_model(progress=None):
    """Отдельный классификатор погоды (SigLIP2, 5 классов). None — если не удалось загрузить."""
    with _wcls_lock:
        if _wcls["model"] is not None:
            return _wcls["model"], _wcls["proc"]
        if _wcls["error"]:
            return None, None
        try:
            if progress:
                progress("Загружаю модель погоды (первый раз ~355 МБ, может занять минуту)…", 0.08)
            from transformers import AutoImageProcessor, SiglipForImageClassification

            _wcls["proc"] = AutoImageProcessor.from_pretrained(WEATHER_REPO)
            _wcls["model"] = SiglipForImageClassification.from_pretrained(WEATHER_REPO).eval()
            log.info("модель погоды загружена")
        except Exception as e:  # noqa: BLE001
            _wcls["error"] = str(e)[:200]
            _wcls["model"] = None
            _wcls["proc"] = None
            log.warning("модель погоды недоступна: %s", e)
        return _wcls["model"], _wcls["proc"]


def _weather_classifier(im, progress=None):
    model, proc = _weather_model(progress)
    if model is None:
        return None
    import torch

    with torch.no_grad():
        logits = model(**proc(images=im, return_tensors="pt")).logits[0]
        probs = logits.softmax(-1)
    labels = {int(k): v for k, v in model.config.id2label.items()}
    out = {}
    for i, label in labels.items():
        ru = WEATHER_RU.get(label, label)
        out[ru] = out.get(ru, 0.0) + float(probs[i])
    total = sum(out.values()) or 1.0
    return {k: v / total for k, v in out.items()}


# ---------------------------------------------------------------- CLIP ----
def _clip_embedding(im, model, proc):
    import torch

    with torch.no_grad():
        f = clip_feature(model.get_image_features(**proc(images=im, return_tensors="pt")))
        return f / f.norm(dim=-1, keepdim=True)


def _clip_groups(f, groups, model, proc):
    """Вероятности по группам подписей: среднее по группе, затем softmax между группами."""
    names = list(groups)
    texts = [t for n in names for t in groups[n]]
    import torch

    with torch.no_grad():
        tf = clip_feature(model.get_text_features(**proc(text=texts, return_tensors="pt", padding=True)))
        tf = tf / tf.norm(dim=-1, keepdim=True)
        scores = (100.0 * f @ tf.T).reshape(-1)
        avg, start = [], 0
        for n in names:
            count = len(groups[n])
            avg.append(scores[start:start + count].mean())
            start += count
        probs = torch.stack(avg).softmax(0)
    return {n: float(p) for n, p in zip(names, probs, strict=False)}


# ---------------------------------------------------------------- снимок ----
def _load_image(path):
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    im.thumbnail((1280, 1280))
    return im


def _metrics(im):
    """Простые визуальные признаки: снег, зелень, жёлтая листва, белые барашки, текстура воды."""
    a = np.asarray(im.resize((256, 256)), dtype=np.float32) / 255.0
    r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    mx, mn = a.max(2), a.min(2)
    sat = (mx - mn) / np.maximum(mx, 1e-6)
    gray = a.mean(2)
    lower = gray[128:, :]
    snow = float(((mx[85:, :] > 0.72) & (sat[85:, :] < 0.20)).mean())
    green = float(((g > r * 1.05) & (g > b * 1.05) & (g > 0.18)).mean())
    yellow = float(((r > 0.42) & (g > 0.30) & (b < 0.30) & (r > g * 0.85)).mean())
    whitecap = float((lower > 0.80).mean())
    texture = float(np.abs(np.diff(lower, axis=1)).mean() + np.abs(np.diff(lower, axis=0)).mean())
    # голубое небо ловим и ночью: важен перевес синего, а не абсолютная яркость
    top_r, top_g, top_b = r[:128, :], g[:128, :], b[:128, :]
    blue_sky = float(((top_b > top_r * 1.12) & (top_b > top_g * 1.02) & (top_b > 0.03)).mean())
    return {
        "snow": min(1.0, snow * 1.8), "green": min(1.0, green * 1.5),
        "yellow": min(1.0, yellow * 1.8), "whitecap": min(1.0, whitecap * 2.0),
        "texture": texture, "blue_sky": blue_sky, "sky_bright": float(gray[:128, :].mean()),
        "sea_seg": 0.0, "water_seg": 0.0, "whitecap_seg": None,
    }


def _seg_water(im, say, model_dir, device="cpu"):
    """SegFormer: доля воды и моря в кадре. Возвращает (water_frac, sea_frac, whitecap) или None."""
    try:
        from . import mount_seg

        water, _sky, classes = mount_seg.water_masks(im, say, device=device, model_dir=model_dir)
        water_frac = float(water.mean())
        sea_frac = water_frac * float(classes.get("sea", 0.0))
        whitecap = None
        if water.any():
            gray = np.asarray(im.convert("L"), dtype=np.float32) / 255.0
            whitecap = float(((gray > 0.80) & water).sum() / water.sum())
        log.info("сегментация воды: вода %.0f%%, море %.0f%%", water_frac * 100, sea_frac * 100)
        return water_frac, sea_frac, whitecap
    except Exception as e:  # noqa: BLE001
        log.info("SegFormer для воды недоступен: %s", e)
        return None



def _blend(weights):
    """Нормализовать смесь нескольких словарей вероятностей."""
    out = {}
    for w, d in weights:
        for k, v in (d or {}).items():
            out[k] = out.get(k, 0.0) + w * float(v)
    total = sum(out.values()) or 1.0
    return {k: v / total for k, v in out.items()}


# ------------------------------------------------------------- EXIF/время ----
def _gps(exif):
    g = (exif or {}).get("gps") or {}
    try:
        lat, lon = float(g["lat"]), float(g["lon"])
    except (KeyError, TypeError, ValueError):
        return None, None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, None
    return lat, lon


def _taken(exif):
    """Локальное время съёмки как aware-datetime: смещение из EXIF или из времени GPS."""
    t = (exif or {}).get("taken") or {}
    local = t.get("local")
    if not local:
        return None
    try:
        naive = datetime.fromisoformat(local)
    except ValueError:
        return None
    tz = None
    off = str(t.get("offset") or "").strip()
    if off:
        try:
            tz = sun.parse_tz(off)
        except ValueError:
            tz = None
    if tz is None:
        ts = str(((exif or {}).get("gps") or {}).get("timestamp_utc") or "").strip()
        if ts:
            try:
                utc = datetime.strptime(ts[:19], "%Y:%m:%d %H:%M:%S")
            except ValueError:
                utc = None
            if utc is not None:
                q = round((naive - utc).total_seconds() / 900) * 900
                if abs(q) <= 14 * 3600:
                    tz = timezone(timedelta(seconds=q))
    return naive.replace(tzinfo=tz or timezone.utc)


def _season_prior(when, lat):
    if when is None or lat is None or abs(lat) < 23.5:
        return None
    month = when.month
    if lat < 0:
        month = ((month + 5) % 12) + 1
    if month in (12, 1, 2):
        return "winter"
    if month in (3, 4, 5):
        return "spring"
    if month in (6, 7, 8):
        return "summer"
    return "autumn"


def _sun_daytime(when, lat, lon):
    if when is None or lat is None or lon is None:
        return None
    az, alt = sun.position(when, lat, lon)
    if alt > 6:
        label = "day"
    elif alt > 0:
        label = "morning" if when.hour < 12 else "evening"
    elif alt > -6:
        label = "twilight"
    else:
        label = "night"
    return label, alt, az


# ------------------------------------------------------------- Open-Meteo ----
def _meteo(lat, lon, when, timeout=8):
    """Температура в точке и часе из EXIF (архив/прогноз Open-Meteo). None — если сети нет."""
    if when is None or lat is None or lon is None:
        return None
    day = when.date()
    key = (round(lat, 3), round(lon, 3), day.isoformat(), when.hour)
    with _meteo_lock:
        if key in _meteo_cache:
            return _meteo_cache[key]
    today = datetime.now(timezone.utc).date()
    url = ("https://archive-api.open-meteo.com/v1/archive" if day < today - timedelta(days=5)
           else "https://api.open-meteo.com/v1/forecast")
    params = {
        "latitude": round(lat, 4), "longitude": round(lon, 4),
        "start_date": day.isoformat(), "end_date": day.isoformat(),
        "hourly": "temperature_2m", "daily": "temperature_2m_max,temperature_2m_min",
        "timezone": "UTC",
    }
    try:
        r = requests.get(url, params=params, timeout=timeout,
                         headers={"User-Agent": "GRASINT/1.0 (personal research tool)"})
        r.raise_for_status()
        j = r.json()
    except Exception as e:  # noqa: BLE001
        log.info("Open-Meteo недоступен: %s", e)
        return None
    hourly = j.get("hourly") or {}
    times, temps = hourly.get("time") or [], hourly.get("temperature_2m") or []
    temp = None
    if times and temps:
        target = when.astimezone(timezone.utc).replace(tzinfo=None)
        best = None
        for ts, t in zip(times, temps, strict=False):
            if t is None:
                continue
            try:
                dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                continue
            d = abs((dt - target).total_seconds())
            if best is None or d < best[0]:
                best = (d, float(t))
        if best is not None:
            temp = best[1]
    daily = j.get("daily") or {}
    lows, highs = daily.get("temperature_2m_min") or [], daily.get("temperature_2m_max") or []
    low = float(lows[0]) if lows and lows[0] is not None else None
    high = float(highs[0]) if highs and highs[0] is not None else None
    if temp is None and low is None:
        return None
    if temp is not None and low is None:
        low, high = temp - 1.5, temp + 1.5
    out = {"temp": temp, "low": low, "high": high,
           "source": "архив Open-Meteo" if "archive" in url else "Open-Meteo"}
    with _meteo_lock:
        _meteo_cache[key] = out
    log.info("температура по метео %.1f…%.1f °C (%s)", out["low"], out["high"], out["source"])
    return out


# ------------------------------------------------------------- оценки ----
def _temp_label(mid):
    if mid < -10:
        return "сильный мороз"
    if mid < 0:
        return "мороз"
    if mid < 5:
        return "холодно"
    if mid < 10:
        return "прохладно"
    if mid < 15:
        return "умеренно"
    if mid < 25:
        return "тепло"
    if mid < 30:
        return "жарко"
    return "очень жарко"


def _temp_base(m, season, lat):
    """Диапазон по сезону и снегу: без метео абсолютное число всё равно не определить."""
    if m["snow"] > 0.12:
        return (-15, 0) if season == "winter" else (-5, 5)
    if season == "winter":
        return (-10, 5)
    if season == "spring":
        return (0, 15)
    if season == "summer":
        return (14, 30)
    if season == "autumn":
        return (0, 15)
    if lat is not None and abs(lat) < 23.5:
        return (20, 35)
    return (5, 20)


def _temperature_visual(probs, m, season, lat):
    order = sorted(TEMP_PROMPTS, key=lambda x: x[1])
    top = max(order, key=lambda b: probs.get(b[0], 0.0))
    p = probs.get(top[0], 0.0)
    base_low, base_high = _temp_base(m, season, lat)
    # CLIP-диапазон уточняет сезонный, но не раздувает его до «−40…+25».
    low, high = base_low, base_high
    if p >= 0.18 and top[2] > base_low and top[1] < base_high:
        low = max(base_low, top[1] - 2)
        high = min(base_high, top[2] + 2)
    mid = (low + high) / 2
    return {"low": low, "high": high, "label": _temp_label(mid), "p": p,
            "visual_low": top[1], "visual_high": top[2]}



def _beaufort_sea(probs, whitecap):
    p = dict(probs)
    if whitecap > 0.18:
        p["6-7"] = p.get("6-7", 0.0) + 0.22
        p["4-5"] = p.get("4-5", 0.0) + 0.10
    elif whitecap > 0.08:
        p["4-5"] = p.get("4-5", 0.0) + 0.16
    total = sum(p.values()) or 1.0
    p = {k: v / total for k, v in p.items()}
    top = max(p, key=p.get)
    ranges = {
        "0-1": (0, 1, 0.0, 1.5, "штиль / тихий"),
        "2-3": (2, 3, 1.6, 5.4, "лёгкий / слабый"),
        "4-5": (4, 5, 5.5, 10.7, "умеренный / свежий"),
        "6-7": (6, 7, 10.8, 17.1, "сильный / крепкий"),
        "8+": (8, 9, 17.2, 24.4, "штормовой"),
    }
    lo, hi, ms1, ms2, label = ranges[top]
    defined = p[top] >= 0.40
    return {"beaufort_low": lo, "beaufort_high": hi, "ms_low": ms1, "ms_high": ms2,
            "label": label if defined else "не определить", "p": p[top], "source": "море",
            "defined": defined}


def _beaufort_land(probs):
    top = max(probs, key=probs.get)
    ranges = {
        "0-1": (0, 1, 0.0, 1.5, "штиль / тихий"),
        "2-3": (2, 3, 1.6, 5.4, "лёгкий / слабый"),
        "4-5": (4, 5, 5.5, 10.7, "умеренный / свежий"),
        "6-7": (6, 7, 10.8, 17.1, "сильный / крепкий"),
        "8+": (8, 9, 17.2, 24.4, "штормовой"),
    }
    lo, hi, ms1, ms2, label = ranges[top]
    defined = probs[top] >= 0.55
    return {"beaufort_low": lo, "beaufort_high": hi, "ms_low": ms1, "ms_high": ms2,
            "label": label if defined else "не определить", "p": probs[top], "source": "суша",
            "defined": defined}


def _fallback_weather(m):
    if m["snow"] > 0.12:
        return {"снег": 0.55, "облачно": 0.25, "ясно": 0.10, "туман": 0.10}
    if m["blue_sky"] > 0.25:
        return {"ясно": 0.60, "облачно": 0.25, "дождь": 0.10, "туман": 0.05}
    if m["sky_bright"] > 0.65:
        return {"облачно": 0.55, "ясно": 0.25, "дождь": 0.15, "туман": 0.05}
    return {"облачно": 0.40, "дождь": 0.25, "туман": 0.20, "ясно": 0.15}


def _fallback_season(m):
    if m["snow"] > 0.12:
        return {"winter": 0.70, "autumn": 0.15, "spring": 0.10, "summer": 0.05}
    if m["yellow"] > 0.16:
        return {"autumn": 0.55, "summer": 0.20, "spring": 0.15, "winter": 0.10}
    if m["green"] > 0.22:
        return {"summer": 0.50, "spring": 0.30, "autumn": 0.15, "winter": 0.05}
    return {"spring": 0.30, "summer": 0.30, "autumn": 0.25, "winter": 0.15}


def _fallback_temp(m):
    if m["snow"] > 0.12:
        return {"<-10": 0.10, "-10..0": 0.45, "0..5": 0.25, "5..10": 0.10, "10..15": 0.10}
    if m["green"] > 0.25:
        return {"10..15": 0.15, "15..20": 0.30, "20..25": 0.35, "25..30": 0.15, "5..10": 0.05}
    return {"5..10": 0.20, "10..15": 0.30, "15..20": 0.30, "20..25": 0.15, "0..5": 0.05}


# ---------------------------------------------------------------- главное ----
def analyze(path, exif=None, cfg=None, progress=None, cancel=None):
    """Вернуть оценку погоды по фото. Без сети и без моделей работает на эвристиках."""
    say = progress or (lambda m, f=None: None)
    _check(cancel)
    say("Читаю метаданные…", 0.02)
    if exif is None:
        try:
            from dataclasses import asdict
            exif = asdict(exif_mod.read(str(path)))
        except Exception as e:  # noqa: BLE001
            log.info("EXIF не прочитан: %s", e)
            exif = {}
    lat, lon = _gps(exif)
    when = _taken(exif)
    im = _load_image(path)
    m = _metrics(im)
    _check(cancel)
    say("Смотрю сцену…", 0.15)

    # CLIP: один эмбеддинг на все вопросы
    model_dir = None
    if cfg:
        try:
            from . import netcfg
            model_dir = netcfg.model_dir(cfg)
        except Exception:  # noqa: BLE001
            model_dir = None
    clip_probs = {}
    clip_ok = False
    emb = None
    try:
        model, proc = _clip_model(model_dir)
        f = _clip_embedding(im, model, proc)
        emb = f.detach().cpu().numpy().reshape(-1) if hasattr(f, "detach") else None
        clip_probs = {
            "weather": _clip_groups(f, WEATHER_PROMPTS, model, proc),
            "season": _clip_groups(f, SEASON_PROMPTS, model, proc),
            "day": _clip_groups(f, DAY_PROMPTS, model, proc),
            "sea": _clip_groups(f, SEA_PROMPTS, model, proc),
            "wind_sea": _clip_groups(f, WIND_SEA_PROMPTS, model, proc),
            "wind_land": _clip_groups(f, WIND_LAND_PROMPTS, model, proc),
            "temp": _clip_groups(f, {b[0]: b[4] for b in TEMP_PROMPTS}, model, proc),
        }
        clip_ok = True
    except Exception as e:  # noqa: BLE001
        log.warning("CLIP для погоды недоступен: %s", e)
    _check(cancel)

    # Погода: отдельный классификатор + CLIP
    say("Определяю погоду…", 0.35)
    wcls = _weather_classifier(im, progress)
    heads = weather_heads.load()
    hp = heads.predict(emb) if (heads is not None and emb is not None) else None
    temp_head = weather_temp.load()
    tp = temp_head.predict(emb) if (temp_head is not None and emb is not None) else None
    wind_head = weather_wind.load()
    wp = wind_head.predict(emb) if (wind_head is not None and emb is not None) else None
    parts = []
    if hp:
        hw_raw = heads.group_probs(hp, "weather")
        hw = {ru: hw_raw.get(a, 0.0) for a, ru in (("sunny", "ясно"), ("clouds", "облачно"), ("fog", "туман"),
                                                   ("storm", "гроза"), ("snow", "снег"), ("rain", "дождь"))}
        parts.append((0.5, _blend([(1.0, hw)])))
    if wcls:
        parts.append((0.3 if hp else 0.7, wcls))
    if clip_ok:
        parts.append((0.2 if hp else 0.3, clip_probs["weather"]))
    weather = _blend(parts) if parts else _fallback_weather(m)
    weather = favor_clear(weather, m["blue_sky"])
    weather = dict(sorted(weather.items(), key=lambda kv: -kv[1]))
    weather_top = next(iter(weather))
    _check(cancel)

    # Вода: SegFormer точнее, чем «похоже на море» у CLIP, но его запускаем только если CLIP
    # действительно видит море — иначе на сухопутных фото зря тратим несколько секунд.
    sea_clip = clip_probs.get("sea", {}).get("sea", 0.0) if clip_ok else 0.0
    seg = None
    if not clip_ok or sea_clip >= 0.12:
        say("Смотрю воду и небо…", 0.42)
        seg = _seg_water(im, say, model_dir, device="cpu")
    water_frac = sea_frac = 0.0
    if seg:
        water_frac, sea_frac, whitecap_seg = seg
        if whitecap_seg is not None:
            m["whitecap"] = max(m["whitecap"], whitecap_seg)
    sea_p = min(1.0, sea_frac * 4.0) if seg else sea_clip
    m["water_seg"] = water_frac
    m["sea_seg"] = sea_frac
    _check(cancel)

    # Сезон: CLIP + дата/полушарие (нужен и для температуры)
    season_probs = (clip_probs.get("season") if clip_ok else None) or _fallback_season(m)
    if hp:
        hs = heads.group_probs(hp, "season")
        season_probs = _blend([(0.5, _blend([(1.0, hs)])), (0.5, season_probs)])
    if m["snow"] > 0.12:
        season_probs = dict(season_probs)
        season_probs["winter"] = season_probs.get("winter", 0.0) + 0.35
        season_probs = _blend([(1.0, season_probs)])
    prior = _season_prior(when, lat)
    if prior:
        season_probs = _blend([(0.7, season_probs), (0.3, {prior: 1.0})])
    season_top = max(season_probs, key=season_probs.get)
    season = {"label": SEASON_RU[season_top], "p": season_probs[season_top],
              "source": "фото + дата" if prior else "по фото"}
    if lat is not None and abs(lat) < 23.5:
        season["note"] = "В тропиках сезоны по фото почти неразличимы."

    # Ветер: море или суша
    say("Оцениваю ветер…", 0.55)
    if sea_p >= 0.30:
        wind_probs = (clip_probs.get("wind_sea") if clip_ok else None) or {
            "0-1": 0.15, "2-3": 0.25, "4-5": 0.30, "6-7": 0.20, "8+": 0.10}
        wind = _beaufort_sea(_blend([(0.75, wind_probs), (0.25, _wind_from_texture(m))]), m["whitecap"])
    else:
        wind_probs = (clip_probs.get("wind_land") if clip_ok else None) or {
            "0-1": 0.35, "2-3": 0.35, "4-5": 0.20, "6-7": 0.08, "8+": 0.02}
        if hp:
            windy = hp.get("windy", 0.0)
            if windy > 0.65:
                wind_probs = _blend([(1.0, wind_probs), (0.25, {"4-5": 0.5, "6-7": 0.5})])
            elif windy < 0.30:
                wind_probs = _blend([(1.0, wind_probs), (0.2, {"0-1": 0.5, "2-3": 0.5})])
        wind = _beaufort_land(_blend([(0.8, wind_probs), (0.2, _wind_from_texture(m))]))
    _check(cancel)

    # Температура: EXIF/метео, иначе сезонный диапазон + CLIP
    say("Оцениваю температуру…", 0.7)
    temp_probs = (clip_probs.get("temp") if clip_ok else None) or _fallback_temp(m)
    visual_temp = _temperature_visual(temp_probs, m, season_top, lat)
    meteo = _meteo(lat, lon, when) if (lat is not None and lon is not None and when is not None) else None
    temperature = dict(visual_temp)
    if meteo:
        temperature["source"] = meteo["source"]
        temperature["visual_p"] = visual_temp["p"]
        temperature["p"] = 0.9
        if meteo.get("temp") is not None:
            temperature["temp"] = meteo["temp"]
            temperature["low"] = meteo["temp"] - 1.5
            temperature["high"] = meteo["temp"] + 1.5
        else:
            temperature["low"] = meteo["low"]
            temperature["high"] = meteo["high"]
            temperature["temp"] = (meteo["low"] + meteo["high"]) / 2
        temperature["label"] = _temp_label(temperature["temp"])
        if visual_temp["high"] < temperature["low"] or visual_temp["low"] > temperature["high"]:
            temperature["note"] = "Визуальная оценка расходится с метео — доверяем метео, но проверьте дату/место."
    elif tp:
        # Модель SkyFinder на пяти камерах даёт MAE ~7.6 °C, поэтому она пока подсказка,
        # а не замена сезонному диапазону.
        temperature["model"] = {"temp": tp["temp"], "low": tp["low"], "high": tp["high"], "q80": tp["q80"]}
        temperature["source"] = "по фото (модель — подсказка)"
    else:
        temperature["source"] = "по фото"

    # Время суток: солнце (если есть EXIF) + CLIP
    day_probs = (clip_probs.get("day") if clip_ok else None) or {}
    if hp:
        ht_raw = heads.group_probs(hp, "time")
        ht = {
            "morning": ht_raw.get("sunrisesunset", 0.0) * 0.5,
            "evening": ht_raw.get("sunrisesunset", 0.0) * 0.5,
            "day": ht_raw.get("daylight", 0.0) + ht_raw.get("midday", 0.0),
            "night": ht_raw.get("night", 0.0),
            "twilight": ht_raw.get("dawndusk", 0.0),
        }
        day_probs = _blend([(0.5, _blend([(1.0, ht)])), (0.5, day_probs)]) if day_probs else _blend([(1.0, ht)])
    sd = _sun_daytime(when, lat, lon)
    if sd:
        sday, alt, _az = sd
        day = {"label": DAY_RU.get(sday, sday), "p": 0.9, "source": f"по солнцу ({alt:.0f}°)"}
        if day_probs:
            mix = _blend([(0.5, {sday: 1.0}), (0.5, day_probs)])
            top = max(mix, key=mix.get)
            day = {"label": DAY_RU.get(top, top), "p": mix[top], "source": "солнце + фото"}
    elif day_probs:
        top = max(day_probs, key=day_probs.get)
        day = {"label": DAY_RU.get(top, top), "p": day_probs[top], "source": "по фото"}
    else:
        day = {"label": "не определить", "p": 0.0, "source": "мало данных"}

    # Признаки
    cues = [
        ("Снег на земле", f"{m['snow'] * 100:.0f}%"),
        ("Зелёная листва", f"{m['green'] * 100:.0f}%"),
        ("Жёлтая / красная листва", f"{m['yellow'] * 100:.0f}%"),
        ("Море / океан", f"{sea_p * 100:.0f}%"),
        ("Вода в кадре", f"{m['water_seg'] * 100:.0f}%"),
        ("Белые барашки", f"{m['whitecap'] * 100:.0f}%"),
        ("Текстура воды", f"{m['texture']:.3f}"),
        ("Синее небо", f"{m['blue_sky'] * 100:.0f}%"),
        ("Яркость неба", f"{m['sky_bright']:.2f}"),
    ]
    if hp:
        cues += [("Голова: тепло", f"{hp.get('warm', 0) * 100:.0f}%"),
                 ("Голова: холод", f"{hp.get('cold', 0) * 100:.0f}%"),
                 ("Голова: ветер", f"{hp.get('windy', 0) * 100:.0f}%")]
    if tp:
        cues.append(("Модель: температура", f"{tp['temp']:+.1f} ±{tp['q80']:.1f} °C"))
    notes = ["Температура и ветер — оценка по фото, поэтому показан диапазон, а не точное число."]
    if lat is None or when is None:
        notes.append("В EXIF нет координат или времени — использованы только пиксели.")
    if meteo:
        notes.append("Температура уточнена по метео-архиву для координат и времени из EXIF.")
    if sea_p >= 0.30:
        notes.append("Ветер оценён по состоянию моря: по одной фотографии возможна ошибка ±1–2 балла Бофорта.")
    elif not wind.get("defined"):
        notes.append("Для ветра не хватило признаков (флаг, дым, волны, наклон деревьев).")
    if not clip_ok and not wcls:
        notes.append("Нейросети не загрузились — ответ собран по простым визуальным признакам.")
    if not wcls:
        notes.append("Модель погоды недоступна — погода оценена по CLIP/эвристикам.")
    if hp:
        notes.append("Использованы обученные головы Transient Attributes (погода, сезон, время, ветер).")
    if tp:
        notes.append("Модель температуры SkyFinder (MAE 7.6 °C) используется как подсказка; в карточке — сезонный диапазон.")
    if wp:
        notes.append("Модель ветра SkyFinder обучена, но пока не выводится: MAE 5.9 м/с на новых камерах слишком велика.")
    if season.get("note"):
        notes.append(season["note"])
    if temperature.get("note"):
        notes.append(temperature["note"])
    say("Готово", 1.0)
    return {
        "weather": {"label": weather_top, "p": weather[weather_top],
                    "options": [{"label": k, "p": v} for k, v in weather.items()]},
        "temperature": temperature,
        "wind": wind,
        "season": season,
        "daytime": day,
        "cues": cues,
        "notes": notes,
        "sea_p": sea_p,
    }


def _wind_from_texture(m):
    """Грубая шкала по текстуре/барашкам: используется только как добавка к CLIP."""
    t = m["texture"]
    if m["whitecap"] > 0.18 or t > 0.12:
        return {"0-1": 0.05, "2-3": 0.10, "4-5": 0.25, "6-7": 0.40, "8+": 0.20}
    if m["whitecap"] > 0.08 or t > 0.07:
        return {"0-1": 0.10, "2-3": 0.20, "4-5": 0.40, "6-7": 0.20, "8+": 0.10}
    return {"0-1": 0.35, "2-3": 0.35, "4-5": 0.20, "6-7": 0.08, "8+": 0.02}

def preload(say=None, cfg=None):
    """Скачать CLIP и SigLIP2 для вкладки «Погода» (кнопка в Настройках)."""
    say = say or (lambda m, f=None: None)
    try:
        from . import netcfg
        model_dir = netcfg.model_dir(cfg) if cfg else None
        say("Загружаю CLIP ViT-B/32…", 0.1)
        _clip_model(model_dir)
        say("Загружаю модель погоды SigLIP2…", 0.4)
        model, _proc = _weather_model(say)
        if model is None:
            return False, "SigLIP2 не загрузился: " + (_wcls.get("error") or "см. логи")
        return True, "CLIP + SigLIP2 для погоды готовы"
    except Exception as e:  # noqa: BLE001
        return False, f"Погода: {(str(e).splitlines() or [''])[0][:180]}"

