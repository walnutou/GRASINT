"""Поиск места по спутниковым снимкам: GeoRSCLIP оценивает каждую клетку карты и оставляет несколько самых похожих.

Вместо того чтобы вручную листать тысячи снимков, вы задаёте область и что искать (беговая дорожка, ангар, силос…).
Область режется на клетки, у каждой берётся снимок со спутника (Esri World Imagery), GeoRSCLIP считает, насколько он
похож на описание, и по убыванию выдаются лучшие места. Соседние клетки одного и того же объекта сливаются в одно место.

GeoRSCLIP — это CLIP, дообученный на пяти миллионах пар «космический снимок — подпись» (RS5M). Обычный CLIP видит
спутниковый снимок как «текстуру», дообученный — как стадион или завод. Веса RS5M_ViT-B-32.pt (~600 МБ) качаются один раз
с Hugging Face (Zilun/GeoRSCLIP); для запуска нужен пакет open_clip_torch.

Оценка — это порядок «насколько похоже», а не приговор: верхние места надо посмотреть глазами и сверить с фото.
"""
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import logbus
from .paths import CACHE_DIR

log = logbus.get("satscan")

REPO = "Zilun/GeoRSCLIP"
CKPT = "ckpt/RS5M_ViT-B-32.pt"
TILE_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
UA = "GRASINT/1.0 (personal research tool)"
TILE_DIR = CACHE_DIR / "tiles"
OUT_DIR = CACHE_DIR / "terrain"
MAX_CELLS = 4000          # больше — слишком долго качать и считать: уменьшите радиус
MAX_TILES = 9000

NEG_COMMON = ["a satellite image of residential buildings and streets", "a satellite image of a road intersection",
              "a satellite image of farmland", "a satellite image of a river", "a satellite image of a parking lot",
              "a satellite image of forest", "a satellite image of a highway", "a satellite image of bare ground"]

# подпись в интерфейсе -> (что искать, чем не является)
PRESETS = {
    "Беговая дорожка / школьный стадион": (
        ["a satellite image of a school running track", "an aerial view of an athletics track around a football field",
         "an oval red running track seen from above", "a sports ground with a red oval track and green field from above"],
        NEG_COMMON + ["a satellite image of a roundabout", "a satellite image of a swimming pool"]),
    "Стадион с трибунами": (
        ["a satellite image of a large stadium", "an aerial view of a stadium with stands around a field"], NEG_COMMON),
    "Завод / ангары / склады": (
        ["a satellite image of a large factory building with a long roof", "an aerial view of industrial warehouses",
         "an aerial view of an industrial plant with big sheds"], NEG_COMMON + ["a satellite image of apartment blocks"]),
    "Силосы / элеватор / ферма": (
        ["a satellite image of grain silos and a drying tower", "an aerial view of a farm with round silos and long sheds"],
        NEG_COMMON),
    "Плотина / водохранилище": (
        ["a satellite image of a dam with a reservoir", "an aerial view of a hydroelectric dam"], NEG_COMMON),
    "Мост через реку": (
        ["a satellite image of a bridge crossing a river", "an aerial view of a long bridge over water"], NEG_COMMON),
    "Карьер / открытый рудник": (
        ["a satellite image of an open pit mine", "an aerial view of a quarry with terraces"], NEG_COMMON),
    "Солнечная электростанция": (
        ["a satellite image of a solar farm with rows of panels"], NEG_COMMON),
    "Теплицы": (
        ["a satellite image of rows of greenhouses", "an aerial view of plastic greenhouses"], NEG_COMMON),
    "Порт / причалы": (
        ["a satellite image of a port with container cranes", "an aerial view of a harbor with ships and piers"],
        NEG_COMMON),
    "Школа (здание и площадка)": (
        ["a satellite image of a school campus with a running track and classroom buildings"], NEG_COMMON),
    # --- достопримечательности и крупные здания: раньше на таких фото (театр, собор) программа отвечала «нет объекта» ---
    "Театр / опера / дворец культуры": (
        ["a satellite image of a large theatre building with a square and a park in front",
         "an aerial view of an opera house with a round dome roof and a plaza",
         "an aerial view of a big monumental public building with a central square and fountains"],
        NEG_COMMON + ["a satellite image of apartment blocks", "a satellite image of a small house"]),
    "Собор / церковь / храм": (
        ["a satellite image of a large cathedral with domes", "an aerial view of an orthodox church with golden domes and a bell tower",
         "an aerial view of a church in the shape of a cross"],
        NEG_COMMON + ["a satellite image of apartment blocks"]),
    "Мечеть / минарет": (
        ["a satellite image of a mosque with a big dome and minarets", "an aerial view of a mosque with a courtyard"],
        NEG_COMMON),
    "Музей / дворец / замок": (
        ["a satellite image of a palace with a park and a garden", "an aerial view of a castle with walls and towers",
         "an aerial view of a fortress with a moat"], NEG_COMMON),
    "Вокзал / железная дорога": (
        ["a satellite image of a railway station with many tracks", "an aerial view of a train station building and platforms"],
        NEG_COMMON),
    "Аэропорт": (
        ["a satellite image of an airport with runways and a terminal", "an aerial view of an airport with planes"], NEG_COMMON),
    "Торговый центр / рынок": (
        ["a satellite image of a large shopping mall with a big parking lot", "an aerial view of a big market with many stalls"],
        NEG_COMMON),
    "Университет / кампус": (
        ["a satellite image of a university campus with large buildings and a green yard",
         "an aerial view of a big academic building complex"], NEG_COMMON),
    "Площадь / памятник": (
        ["a satellite image of a large city square with a monument", "an aerial view of a big plaza with a fountain and paved ground"],
        NEG_COMMON),
    "Своё описание (по-английски)": ([], NEG_COMMON),
}

AUTO = "Авто — по фото"
MIN_CONF = 0.4          # ниже — на фото нет цели, которую можно искать по спутнику (обычная улица, двор)
MOUNTAINS = "Горы — по линии горизонта"

# как эти же цели выглядят НА ФОТО (с земли): по ним нейросеть решает, что искать на спутнике
GROUND = {
    "Беговая дорожка / школьный стадион": ["a photo of a running track at a school stadium", "a photo of a red athletics track and a football field"],
    "Стадион с трибунами": ["a photo of a large stadium with stands"],
    "Завод / ангары / склады": ["a photo of a factory building with pipes", "a photo of industrial warehouses and sheds"],
    "Силосы / элеватор / ферма": ["a photo of grain silos and a grain elevator", "a photo of a farm with silos"],
    "Плотина / водохранилище": ["a photo of a dam with a reservoir", "a photo of a hydroelectric power station on a river"],
    "Мост через реку": ["a photo of a bridge over a river", "a photo of a large bridge"],
    "Карьер / открытый рудник": ["a photo of an open pit mine", "a photo of a quarry"],
    "Солнечная электростанция": ["a photo of a solar farm with rows of panels"],
    "Теплицы": ["a photo of greenhouses", "a photo of plastic greenhouse tunnels"],
    "Порт / причалы": ["a photo of a seaport with cranes and ships", "a photo of a pier with boats"],
    "Школа (здание и площадка)": ["a photo of a school building with a schoolyard"],
    "Театр / опера / дворец культуры": ["a photo of an opera house theatre building with columns and a portico",
                                        "a photo of a grand theatre with a square in front", "a photo of a large neoclassical building with columns and a dome",
                                        "a photo of a monumental building with a flowerbed in front"],
    "Собор / церковь / храм": ["a photo of a cathedral with domes", "a photo of an orthodox church with a bell tower",
                               "a photo of a gothic cathedral"],
    "Мечеть / минарет": ["a photo of a mosque with minarets and a dome"],
    "Музей / дворец / замок": ["a photo of a palace", "a photo of a castle or fortress with towers", "a photo of a museum building"],
    "Вокзал / железная дорога": ["a photo of a railway station building", "a photo of a train platform with a train"],
    "Аэропорт": ["a photo of an airport terminal", "a photo of an airplane on a runway"],
    "Торговый центр / рынок": ["a photo of a big shopping mall building", "a photo of an open market with stalls"],
    "Университет / кампус": ["a photo of a university building with columns", "a photo of a university campus"],
    "Площадь / памятник": ["a photo of a large city square with a monument", "a photo of a monument on a plaza"],
}
GROUND[MOUNTAINS] = ["a photo of mountains with a ridge line against the sky", "a photo of distant mountain peaks and a valley",
                     "a landscape photo with mountains on the horizon"]
GROUND_OTHER = ["a photo of a residential street with houses", "a photo of a courtyard between apartment buildings",
                "a photo of a city street with a shop and parked cars", "a photo of a panel apartment building in winter",
                "a photo of a road with buildings and a sunset sky", "a photo of a street corner with pedestrians", "a photo of apartment blocks", "a photo of a forest",
                "a photo of a field", "a photo of a river bank", "a photo of a city center", "a photo of mountains",
                "a photo of a village", "a photo of a road", "a photo of an interior of a room"]

_state = {"ground": None, "model": None, "tok": None, "prep": None, "dev": "cpu", "error": "", "lock": threading.Lock()}


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- модель ----
def available() -> bool:
    try:
        import huggingface_hub  # noqa: F401
        import open_clip  # noqa: F401
        import torch  # noqa: F401
        return True
    except ImportError:
        return False


_dep_lock = threading.Lock()


def ensure_deps(say=None):
    """Нужен пакет open_clip_torch: если его нет, ставится сам (один раз). Возвращает (True, "") или (False, причина)."""
    import importlib
    import subprocess
    import sys

    if available():
        return True, ""
    say = say or (lambda m, f=None: None)
    with _dep_lock:
        if available():
            return True, ""
        say("Устанавливаю пакет open_clip_torch (один раз, несколько минут)…", 0.01)
        base = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "open_clip_torch"]
        err = ""
        for extra in ([], ["--break-system-packages"]):
            try:
                r = subprocess.run(base + extra, capture_output=True, text=True, timeout=1500)
            except Exception as e:  # noqa: BLE001
                err = str(e)[:200]
                break
            if r.returncode == 0:
                break
            err = ((r.stderr or r.stdout or "").strip().splitlines() or ["pip завершился с ошибкой"])[-1][:200]
            if "externally-managed" not in (r.stderr or "").lower():
                break
        importlib.invalidate_caches()
        if available():
            log.info("open_clip_torch установлен")
            return True, ""
        return False, f"не удалось установить open_clip_torch ({err}). Вручную: pip install open_clip_torch"


def last_error() -> str:
    return _state["error"]


def reset():
    _state["error"] = ""


def load(device="cpu", threads=0, model_dir=None, say=None):
    """Грузит GeoRSCLIP один раз. True/False; причина неудачи — в last_error()."""
    from . import build_flags as features
    if not features.allow_noncommercial():
        _state["error"] = "GeoRSCLIP отключён в коммерческой сборке: лицензия не уточнена"
        return False
    with _state["lock"]:
        if _state["model"] is not None:
            return True
        say = say or (lambda m, f=None: None)
        t0 = time.time()
        ok, why = ensure_deps(say)
        if not ok:
            _state["error"] = why
            return False
        import torch
        import open_clip
        from huggingface_hub import hf_hub_download
        try:
            if threads and threads > 0:
                torch.set_num_threads(threads)
            dev = device if (device != "cuda" or torch.cuda.is_available()) else "cpu"
            if dev == "cuda":
                try:
                    torch.cuda.empty_cache()
                    free, _total = torch.cuda.mem_get_info()
                    if free < 800 * 2 ** 20:      # рядом уже может быть SegFormer: на 2 ГБ двум моделям тесно
                        log.info("видеопамяти свободно %.0f МБ: GeoRSCLIP считаю на CPU", free / 2 ** 20)
                        dev = "cpu"
                except Exception:  # noqa: BLE001
                    pass
            say("GeoRSCLIP: скачиваю веса (первый раз ~600 МБ)…", 0.05)
            kw = {"cache_dir": str(model_dir)} if model_dir else {}
            path = hf_hub_download(repo_id=REPO, filename=CKPT, **kw)
            say("GeoRSCLIP: собираю модель (нужна базовая CLIP ViT-B/32, первый раз скачивается)…", 0.6)
            model, _, prep = open_clip.create_model_and_transforms("ViT-B-32", pretrained="openai")
            try:
                ck = torch.load(path, map_location="cpu")
            except Exception:  # noqa: BLE001  (старый формат чекпойнта — не только веса)
                ck = torch.load(path, map_location="cpu", weights_only=False)
            if isinstance(ck, dict) and "state_dict" in ck:
                ck = ck["state_dict"]
            ck = {(k[7:] if k.startswith("module.") else k): v for k, v in ck.items()}
            res = model.load_state_dict(ck, strict=False)
            missing = len(getattr(res, "missing_keys", []) or [])
            total = len(model.state_dict())
            if missing > total // 2:
                raise RuntimeError(f"чекпойнт не подошёл к модели (не хватает {missing} из {total} ключей)")
            model.eval()
            try:
                model.to(dev)
            except RuntimeError as e:              # 2 ГБ видеопамяти могут не хватить
                if dev == "cpu" or "out of memory" not in str(e).lower():
                    raise
                log.warning("GeoRSCLIP не поместился в видеопамять — считаю на CPU")
                torch.cuda.empty_cache()
                dev = "cpu"
                model.to(dev)
            _state.update(model=model, tok=open_clip.get_tokenizer("ViT-B-32"), prep=prep, dev=dev, error="")
            log.info("GeoRSCLIP готов за %.1f с (устройство %s), пропущено ключей: %d", time.time() - t0, dev, missing)
            say("GeoRSCLIP готов", 1.0)
            return True
        except Exception as e:  # noqa: BLE001
            _state["error"] = (str(e).splitlines() or [e.__class__.__name__])[0][:200]
            log.warning("GeoRSCLIP не загружен: %s", _state["error"])
            return False


def _ground_model():
    """Обычная CLIP ViT-B/32 для фото с земли (GeoRSCLIP дообучен на снимках сверху, на обычных фото он хуже)."""
    if _state["ground"] is None:
        import open_clip
        m, _, prep = open_clip.create_model_and_transforms("ViT-B-32", pretrained="openai")
        m.eval().to(_state["dev"])
        _state["ground"] = (m, open_clip.get_tokenizer("ViT-B-32"), prep)
    return _state["ground"]


def describe_photo(path, device="cpu", threads=0, model_dir=None, say=None):
    """Что на фото из нашего списка целей: [(название, вероятность)…] по убыванию. Нужна только open_clip_torch."""
    ok, why = ensure_deps(say)
    if not ok:
        raise RuntimeError(why)
    import torch
    from PIL import Image, ImageOps

    if _state["ground"] is None and say:
        say("Загружаю нейросеть для разбора фото (первый раз скачивается)…", 0.03)
    with _state["lock"]:
        if _state["model"] is None:
            _state["dev"] = device if (device != "cuda" or torch.cuda.is_available()) else "cpu"
        m, tok, prep = _ground_model()
    names = list(GROUND)
    prompts, owner = [], []
    for n in names:
        for t in GROUND[n]:
            prompts.append(t)
            owner.append(n)
    prompts += GROUND_OTHER
    owner += [None] * len(GROUND_OTHER)
    dev = _state["dev"]
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    with torch.no_grad():
        tf = m.encode_text(tok(prompts).to(dev))
        tf = tf / tf.norm(dim=-1, keepdim=True)
        f = m.encode_image(prep(im).unsqueeze(0).to(dev))
        f = f / f.norm(dim=-1, keepdim=True)
        p = (100.0 * f @ tf.T).softmax(dim=1)[0].cpu().tolist()
    agg = {n: 0.0 for n in names}
    for pr, o in zip(p, owner, strict=False):
        if o:
            agg[o] += pr
    out = sorted(agg.items(), key=lambda kv: -kv[1])
    log.info("на фото: %s", ", ".join(f"{n} {v:.0%}" for n, v in out[:3]))
    return out


def device() -> str:
    return _state["dev"]


# --------------------------------------------------------------- карта ----
def ll2px(z, lat, lon):
    """Координаты → пиксель в мировой сетке Web Mercator (256 px на плитку)."""
    n = 256 * (2 ** z)
    lat = max(-85.0511, min(85.0511, lat))
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def px2ll(z, x, y):
    n = 256 * (2 ** z)
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


def mpp(z, lat):
    return 156543.03392 * math.cos(math.radians(lat)) / (2 ** z)


def grid_cells(lat, lon, radius_km, zoom, size):
    """Клетки size×size пикселей вокруг точки (квадрат со стороной 2·radius). Шаг — 90% клетки, чтобы объект не разрезало."""
    step_px = size * 0.9
    cx, cy = ll2px(zoom, lat, lon)
    half_px = radius_km * 1000 / mpp(zoom, lat)
    n = max(1, int(math.ceil(half_px / step_px)))
    cells = []
    for r in range(-n, n + 1):
        for c in range(-n, n + 1):
            la, lo = px2ll(zoom, cx + c * step_px, cy + r * step_px)
            cells.append((f"r{r + n:02d}c{c + n:02d}", la, lo))
    return cells, step_px * mpp(zoom, lat)


def _tile(z, tx, ty, cancel):
    import requests
    p = TILE_DIR / f"esri_{z}_{tx}_{ty}.jpg"
    if p.exists() and p.stat().st_size > 200:
        return p
    for attempt in range(3):
        if cancel and cancel.is_set():
            raise Cancelled()
        try:
            r = requests.get(TILE_URL.format(z=z, x=tx, y=ty), headers={"User-Agent": UA}, timeout=15)
            if r.status_code == 200 and r.content:
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(".part")
                tmp.write_bytes(r.content)
                tmp.replace(p)
                return p
            if r.status_code in (400, 404):
                return None
        except Exception as e:  # noqa: BLE001
            if e.__class__.__name__ == "OfflineError":
                raise
        time.sleep(0.5 * (attempt + 1))
    return None


def _needed(cells, zoom, size):
    need = set()
    for _, la, lo in cells:
        gx, gy = ll2px(zoom, la, lo)
        x0, y0 = gx - size / 2, gy - size / 2
        for tx in range(int(x0 // 256), int((x0 + size) // 256) + 1):
            for ty in range(int(y0 // 256), int((y0 + size) // 256) + 1):
                need.add((tx, ty))
    return need


def _stitch(la, lo, zoom, size):
    from PIL import Image
    gx, gy = ll2px(zoom, la, lo)
    x0, y0 = gx - size / 2, gy - size / 2
    im = Image.new("RGB", (size, size), (128, 128, 128))
    for tx in range(int(x0 // 256), int((x0 + size) // 256) + 1):
        for ty in range(int(y0 // 256), int((y0 + size) // 256) + 1):
            p = TILE_DIR / f"esri_{zoom}_{tx}_{ty}.jpg"
            if p.exists():
                try:
                    with Image.open(p) as t:
                        im.paste(t.convert("RGB"), (int(tx * 256 - x0), int(ty * 256 - y0)))
                except Exception:  # noqa: BLE001
                    pass
    return im


def _blank(im) -> bool:
    import numpy as np
    a = np.asarray(im.convert("L").resize((64, 64)), dtype=np.float32)
    return float(a.std()) < 6.0


# ------------------------------------------------------------- оценка ----
def _score(ims, pos, neg, multi_scale, cancel, progress, batch=32):
    import numpy as np
    import torch
    from PIL import Image

    model, tok, prep, dev = _state["model"], _state["tok"], _state["prep"], _state["dev"]
    with torch.no_grad():
        tf = model.encode_text(tok(pos + neg).to(dev))
        tf = (tf / tf.norm(dim=-1, keepdim=True)).float()
    npos = len(pos)
    views = []
    per = 5 if multi_scale else 1
    out = []
    for i in range(len(ims)):
        if cancel and cancel.is_set():
            raise Cancelled()
        im = ims[i].convert("RGB")
        views.append(prep(im.resize((224, 224), Image.BICUBIC)))
        if multi_scale:
            w, h = im.size
            for a, b in ((0, 0), (w // 2, 0), (0, h // 2), (w // 2, h // 2)):
                views.append(prep(im.crop((a, b, a + w // 2, b + h // 2)).resize((224, 224), Image.BICUBIC)))
        if len(views) >= batch * per or i == len(ims) - 1:
            with torch.no_grad():
                x = torch.stack(views).to(dev)
                f = model.encode_image(x)
                f = (f / f.norm(dim=-1, keepdim=True)).float()
                p = (100.0 * f @ tf.T).softmax(dim=1)[:, :npos].sum(dim=1)
            out.append(p.cpu().numpy())
            views = []
            progress(i + 1, len(ims))
    arr = np.concatenate(out).reshape(len(ims), per)
    return arr.max(axis=1)


def _pick_top(rows, top, min_sep_m):
    """Лучшие места, не ближе min_sep_m друг к другу: иначе весь список — один и тот же стадион в соседних клетках."""
    chosen = []
    for r in rows:
        if r["blank"]:
            continue
        ok = True
        for c in chosen:
            dy = (r["lat"] - c["lat"]) * 110574
            dx = (r["lon"] - c["lon"]) * 111320 * math.cos(math.radians(r["lat"]))
            if math.hypot(dx, dy) < min_sep_m:
                ok = False
                break
        if ok:
            chosen.append(r)
        if len(chosen) >= top:
            break
    return chosen


def scan(lat, lon, radius_km, preset, query="", neg="", zoom=17, size=320, top=5, multi_scale=False,
         progress=None, cancel=None, device="cpu", threads=0, model_dir=None):
    """Возвращает {"results": [...top], "cells": N, "blank": M, "step_m": ..., "secs": ...}.
    progress(stage_text, fraction 0..1); cancel — threading.Event."""
    progress = progress or (lambda m, f=None: None)
    pos, negs = PRESETS.get(preset, ([], NEG_COMMON))
    pos = list(pos) + [q.strip() for q in (query or "").split(";") if q.strip()]
    negs = list(negs) + [q.strip() for q in (neg or "").split(";") if q.strip()]
    if not pos:
        raise ValueError("Опишите, что искать (по-английски), или выберите готовый вариант.")
    cells, step_m = grid_cells(lat, lon, radius_km, zoom, size)
    while len(cells) > MAX_CELLS and zoom > 15:          # большая область — снимки покрупнее, не мельче 15-го масштаба
        zoom -= 1
        cells, step_m = grid_cells(lat, lon, radius_km, zoom, size)
    if len(cells) > MAX_CELLS:
        raise ValueError(f"Слишком большая область: {len(cells)} клеток (максимум {MAX_CELLS}). Уменьшите радиус.")
    need = _needed(cells, zoom, size)
    if len(need) > MAX_TILES:
        raise ValueError(f"Слишком много снимков ({len(need)}). Уменьшите радиус или возьмите масштаб поменьше.")
    t0 = time.time()
    progress("Загружаю нейросеть GeoRSCLIP…", 0.02)
    if not load(device, threads, model_dir, lambda m, f=None: progress(m, 0.02 + 0.08 * (f or 0))):
        raise RuntimeError("GeoRSCLIP не загрузился: " + (last_error() or "см. логи"))
    if cancel and cancel.is_set():
        raise Cancelled()

    done = [0]
    todo = [t for t in need if not (TILE_DIR / f"esri_{zoom}_{t[0]}_{t[1]}.jpg").exists()]
    log.info("клеток %d, снимков %d (скачать %d), масштаб %d, шаг %.0f м", len(cells), len(need), len(todo), zoom, step_m)

    def get(t):
        _tile(zoom, t[0], t[1], cancel)
        done[0] += 1
        if done[0] % 20 == 0:
            progress(f"Скачиваю снимки со спутника: {done[0]} из {len(todo)}", 0.1 + 0.4 * done[0] / max(1, len(todo)))

    if todo:
        with ThreadPoolExecutor(12) as ex:
            list(ex.map(get, todo))
    if cancel and cancel.is_set():
        raise Cancelled()
    progress("Склеиваю клетки…", 0.5)
    ims = [_stitch(la, lo, zoom, size) for _, la, lo in cells]
    blank = [_blank(im) for im in ims]
    if all(blank):
        raise RuntimeError("Для этой области нет снимков (пустые плитки). Попробуйте масштаб поменьше (16).")

    def prog(i, n):
        progress(f"GeoRSCLIP оценивает клетки: {i} из {n}", 0.55 + 0.4 * i / n)

    try:
        scores = _score(ims, pos, negs, multi_scale, cancel, prog)
    except Exception as e:  # noqa: BLE001
        if _state["dev"] != "cuda" or "out of memory" not in str(e).lower():
            raise
        log.warning("GeoRSCLIP не поместился в видеопамять при оценке — перехожу на процессор")
        import torch
        with _state["lock"]:
            _state["model"].to("cpu")
            _state["dev"] = "cpu"
        torch.cuda.empty_cache()
        scores = _score(ims, pos, negs, multi_scale, cancel, prog)
    rows = []
    for i, (name, la, lo) in enumerate(cells):
        rows.append({"cell": name, "lat": la, "lon": lo, "score": 0.0 if blank[i] else float(scores[i]),
                     "blank": blank[i], "_i": i})
    rows.sort(key=lambda r: -r["score"])
    best = _pick_top(rows, top, step_m * 1.6)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    for k, r in enumerate(best, 1):
        r["rank"] = k
        p = OUT_DIR / f"{stamp}_{k}.jpg"
        # для просмотра берём клетку покрупнее, чтобы было видно окрестность
        _stitch(r["lat"], r["lon"], zoom, size * 2).save(p, quality=90)
        r["image"] = str(p)
        r["score"] = round(r["score"], 4)
        r.pop("_i", None)
    progress("Готово", 1.0)
    return {"results": best, "cells": len(cells), "blank": sum(blank), "step_m": step_m,
            "secs": time.time() - t0, "zoom": zoom}
