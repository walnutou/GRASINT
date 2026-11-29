"""Вторая «нейронка»: какая местность на фото, и какие из городов-кандидатов ей соответствуют.

1. Тот же GeoCLIP, но с другими подписями: рельеф (равнина / холмы / горы), вода (море, река, озеро, суша),
   застройка (высотная, многоэтажки, малоэтажная, село). Это распознавание «по смыслу», а не измерение.
2. Для лучших городов-кандидатов по открытой карте высот (Open-Meteo, DEM) считается реальный рельеф
   вокруг города (сетка 5×5 точек на ±10 км) и есть ли рядом вода (высота ≤ 0).
3. Кандидаты, у которых рельеф и вода не похожи на фото, понижаются; похожие повышаются.
   Исходная вероятность сохраняется в 'p_clip'.
Нет сети — шаг 2 пропускается, а теги местности всё равно показываются.
"""
import math
import threading
import time

import requests

from . import logbus

log = logbus.get("terrain")
ELEVATION_API = "https://api.open-meteo.com/v1/elevation"
CLIP_ID = "openai/clip-vit-base-patch32"


class Cancelled(Exception):
    """Пользователь остановил определение местности."""


# Отдельный блок «Местность по фото»: только рельеф, без координат.
# Подписи описывают именно рельеф, а не город, поэтому работают и на снимках природы.
RELIEF_PROMPTS = {
    "flat": ["a photo of a flat plain", "a photo of flat open countryside", "an aerial view of flat farmland"],
    "hilly": ["a photo of rolling hills", "a photo of a hilly landscape", "an aerial view of forested hills"],
    "mountains": ["a photo of high mountains", "a photo of a mountain range", "an aerial view of mountain peaks"],
}

_clip = {"model": None, "proc": None}
_clip_lock = threading.Lock()


def clip_feature(x):
    """CLIP/SigLIP в новых transformers может вернуть BaseModelOutput, а не тензор."""
    import torch
    if torch.is_tensor(x):
        return x
    for name in ("pooler_output", "image_embeds", "text_embeds"):
        v = getattr(x, name, None)
        if v is not None and torch.is_tensor(v):
            return v
    v = getattr(x, "last_hidden_state", None)
    if v is not None and torch.is_tensor(v):
        return v[:, 0]
    if isinstance(x, (tuple, list)) and x:
        return x[0]
    return x


def _clip_model(model_dir=None):
    with _clip_lock:
        if _clip["model"] is None:
            from transformers import CLIPModel, CLIPProcessor
            kw = {"cache_dir": str(model_dir)} if model_dir else {}
            _clip["model"] = CLIPModel.from_pretrained(CLIP_ID, **kw).eval()
            _clip["proc"] = CLIPProcessor.from_pretrained(CLIP_ID, **kw)
    return _clip["model"], _clip["proc"]


def classify_relief(path, model_dir=None, cancel=None) -> dict:
    """{'flat': p, 'hilly': p, 'mountains': p} — оценка рельефа по смыслу фото.

    Считается на процессоре: CLIP маленький, а видеопамять на 2 ГБ нужна другим моделям."""
    import torch
    from PIL import Image, ImageOps

    if cancel is not None and cancel.is_set():
        raise Cancelled()
    model, proc = _clip_model(model_dir)
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    names = list(RELIEF_PROMPTS)
    per = len(RELIEF_PROMPTS[names[0]])
    texts = [t for n in names for t in RELIEF_PROMPTS[n]]
    with torch.no_grad():
        tf = clip_feature(model.get_text_features(**proc(text=texts, return_tensors="pt", padding=True)))
        tf = tf / tf.norm(dim=-1, keepdim=True)
        f = clip_feature(model.get_image_features(**proc(images=im, return_tensors="pt")))
        f = f / f.norm(dim=-1, keepdim=True)
    scores = (100.0 * f @ tf.T).reshape(-1)
    avg = torch.stack([scores[i * per:(i + 1) * per].mean() for i in range(len(names))])
    probs = avg.softmax(0)
    out = {k: float(v) for k, v in zip(names, probs, strict=False)}
    log.info("рельеф по фото: %s", ", ".join(f"{RU[k]} {v * 100:.0f}%" for k, v in sorted(out.items(), key=lambda x: -x[1])))
    return out


SURE_P, SURE_GAP = 0.5, 0.15      # «уверен»: лучший вариант ≥ 50% и отрыв от второго ≥ 15 п.п.


def verdict(relief: dict) -> dict:
    """Уверена ли нейросеть: {'class', 'p', 'second', 'p2', 'sure'}. Неуверенный ответ дальше не используется как фильтр."""
    rel = sorted((relief or {}).items(), key=lambda x: -x[1])
    if len(rel) < 2:
        return {"class": None, "p": 0.0, "second": None, "p2": 0.0, "sure": False, "probs": {}}
    (k, p), (k2, p2) = rel[0], rel[1]
    return {"class": k, "p": float(p), "second": k2, "p2": float(p2),
            "sure": p >= SURE_P and p - p2 >= SURE_GAP,
            "probs": {str(a): float(b) for a, b in rel}}


GROUPS = {
    "relief": {
        "flat": "a photo of a flat city on a plain",
        "hilly": "a photo of a city among hills",
        "mountains": "a photo of a city surrounded by high mountains",
    },
    "water": {
        "coast": "a photo of a city on the sea coast with a bay",
        "river": "a photo of a city on a wide river",
        "lake": "a photo of a city next to a lake",
        "inland": "a photo of an inland city without any water",
    },
    "density": {
        "highrise": "a photo of a dense skyline of high-rise buildings",
        "midrise": "a photo of mid-rise apartment blocks",
        "lowrise": "a photo of low-rise houses and small buildings",
        "rural": "a photo of a village in the countryside",
    },
}
RU = {"flat": "равнина", "hilly": "холмистая местность", "mountains": "горы", "coast": "море / побережье",
      "river": "большая река", "lake": "озеро", "inland": "вдали от воды", "highrise": "высотная застройка",
      "midrise": "многоэтажки", "lowrise": "малоэтажная застройка", "rural": "село / природа"}

_M = {("flat", "flat"): 1.0, ("flat", "hilly"): 0.5, ("flat", "mountains"): 0.15,
      ("hilly", "hilly"): 1.0, ("hilly", "flat"): 0.45, ("hilly", "mountains"): 0.6,
      ("mountains", "mountains"): 1.0, ("mountains", "hilly"): 0.6, ("mountains", "flat"): 0.1}


def classify(locator, path) -> dict:
    """{'relief': {'flat': 0.1, 'hilly': 0.7, ...}, 'water': {...}, 'density': {...}}"""
    out = {}
    for g, prompts in GROUPS.items():
        names = list(prompts)
        probs = locator.score_prompts(path, f"terrain_{g}", [prompts[n] for n in names])
        out[g] = {n: float(p) for n, p in zip(names, probs, strict=False)}
    log.info("местность: %s", "; ".join(f"{g}: " + ", ".join(f"{RU[k]} {v * 100:.0f}%" for k, v in
                                                                 sorted(d.items(), key=lambda x: -x[1])[:2])
                                        for g, d in out.items()))
    return out


def describe(tags: dict) -> str:
    """Короткая строка для интерфейса: самое вероятное в каждой группе."""
    bits = []
    for g in ("relief", "water", "density"):
        d = (tags or {}).get(g)
        if d:
            k, v = max(d.items(), key=lambda x: x[1])
            bits.append(f"{RU[k]} {v * 100:.0f}%")
    return "  ·  ".join(bits)


def _grid(lat, lon, step_km=5.0, n=2):
    dlat = step_km / 111.32
    dlon = step_km / (111.32 * max(math.cos(math.radians(lat)), 0.05))
    return [(lat + i * dlat, lon + j * dlon) for i in range(-n, n + 1) for j in range(-n, n + 1)]


def elevations(points, timeout=20):
    out = []
    for i in range(0, len(points), 100):
        b = points[i:i + 100]
        r = requests.get(ELEVATION_API, params={"latitude": ",".join(f"{p[0]:.4f}" for p in b),
                                                "longitude": ",".join(f"{p[1]:.4f}" for p in b)}, timeout=(5, timeout))
        r.raise_for_status()
        out += r.json()["elevation"]
        time.sleep(0.4)
    return out


def relief_class(rng_m: float) -> str:
    return "flat" if rng_m < 60 else "hilly" if rng_m < 300 else "mountains"


def profile_cities(places, step_km=5.0, n=2) -> list:
    """Для каждого города: перепад высот в окне ±10 км, класс рельефа и есть ли рядом вода/море.

    По умолчанию сетка 5×5 с шагом 5 км. Атлас рельефа берёт 3×3 с шагом 10 км (step_km=10, n=1): окно то же,
    а точек втрое меньше — меньше нагрузка на бесплатный сервер высот."""
    pts, owners = [], []
    for k, pl in enumerate(places):
        g = _grid(pl["lat"], pl["lon"], step_km, n)
        pts += g
        owners += [k] * len(g)
    el = elevations(pts)
    res = [[] for _ in places]
    for k, e in zip(owners, el, strict=False):
        if e is not None and not (isinstance(e, float) and math.isnan(e)):
            res[k].append(float(e))
    out = []
    for vals in res:
        if len(vals) < 5:
            out.append(None)
            continue
        rng = max(vals) - min(vals)
        out.append({"rng": round(rng), "class": relief_class(rng), "water": sum(1 for v in vals if v <= 0.5) >= 1,
                    "min": round(min(vals)), "max": round(max(vals))})
    return out


def fit(tags: dict, prof: dict) -> float:
    """0..1: насколько город с таким рельефом и водой подходит под то, что нейросеть увидела на фото."""
    if not prof or not tags:
        return 1.0
    relief = sum(p * _M[(c, prof["class"])] for c, p in tags["relief"].items())
    w = tags["water"]
    p_water = w["coast"] + w["river"] + w["lake"]
    water = p_water if prof["water"] else w["inland"] + 0.35 * p_water
    return relief * (0.4 + 0.6 * min(1.0, water))


def regions(places, top=5) -> list:
    """Области: города-кандидаты группируются по admin1."""
    g = {}
    for pl in places:
        if not pl.get("admin1"):
            continue
        k = (pl["iso"], pl["admin1"])
        d = g.setdefault(k, {"iso": pl["iso"], "admin1": pl["admin1"], "country": pl["country"], "p": 0.0, "cities": []})
        d["p"] += pl["p"]
        d["cities"].append(pl["city"])
    res = sorted(g.values(), key=lambda d: -d["p"])[:top]
    for d in res:
        d["label"] = f"область {d['cities'][0]}" + (f" и {d['cities'][1]}" if len(d["cities"]) > 1 else "")
    return res


def apply(locator, path, out: dict, cfg: dict) -> dict:
    """Дописывает в результат GeoCLIP теги местности и (если есть сеть) пересортировывает кандидатов."""
    tags = classify(locator, path)
    out["terrain"] = tags
    out["terrain_note"] = ""
    cands = list(out.get("candidates") or out.get("places") or [])
    if cfg.get("terrain_check", True) and len(cands) > 1:
        head = cands[:int(cfg.get("terrain_n", 15))]
        try:
            profs = profile_cities(head)
        except Exception as e:  # noqa: BLE001
            log.warning("рельеф городов не проверен: %s", e)
            out["terrain_note"] = f"Рельеф городов по карте высот не проверен ({e.__class__.__name__}) — нужна сеть."
        else:
            total = sum(pl["p"] for pl in head)
            for pl, pr in zip(head, profs, strict=False):
                pl["p_clip"] = pl["p"]
                f = fit(tags, pr)
                pl["terrain_fit"] = round(f, 3)
                pl["relief"] = pr
                pl["p"] = pl["p"] * (0.2 + 0.8 * f)
            new_total = sum(pl["p"] for pl in head) or 1.0
            for pl in head:
                pl["p"] = pl["p"] * total / new_total
            head.sort(key=lambda x: -x["p"])
            cands = head + cands[len(head):]
            log.info("после проверки рельефа: %s", ", ".join(f"{p['city']} {p['p'] * 100:.0f}% (было {p['p_clip'] * 100:.0f}%)"
                                                            for p in head[:5]))
    out["candidates"] = cands
    out["places"] = cands[:max(5, len(out.get("places") or []))]
    out["regions"] = regions(cands)
    return out