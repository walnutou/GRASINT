"""Распознавание дороги/ЖД по фото.

Дорога:
  models/road_cls.pt          — обученный классификатор типа дороги (если есть);
  models/road_surface_cls.pt  — обученный классификатор покрытия (RSCD);
  иначе — CLIP zero-shot.

Это подсказка для выбора фильтра OSM, а не точное определение координат.
"""
import threading
from pathlib import Path

from . import logbus
from .paths import HEADS_ASSETS, MODELS_DIR

log = logbus.get("infra_vision")
ROOT = Path(__file__).resolve().parent.parent
ROAD_MODEL = MODELS_DIR / "road_cls.pt"
ROAD_MODEL_FALLBACK = HEADS_ASSETS / "road_cls.pt"
SURFACE_MODEL = MODELS_DIR / "road_surface_cls.pt"
SURFACE_MODEL_FALLBACK = HEADS_ASSETS / "road_surface_cls.pt"
SURFACE6_MODEL = MODELS_DIR / "road_surface6_cls.pt"
SURFACE6_MODEL_FALLBACK = HEADS_ASSETS / "road_surface6_cls.pt"

ROAD_PROMPTS = {
    "Шоссе": ["a photo of a motorway or highway", "a wide multi-lane road with fast traffic"],
    "Улицы": ["a photo of a city street with buildings", "an urban residential street"],
    "Грунтовые": ["a photo of an unpaved dirt or gravel road", "a rural dirt track"],
    "Мосты": ["a photo of a road bridge", "a bridge over a river or road"],
    "Кольца": ["a photo of a roundabout intersection", "a circular road junction"],
}
RAIL_PROMPTS = {
    "Все ж/д пути": ["a photo of railway tracks", "railway rails on the ground"],
    "Станции": ["a photo of a railway station platform", "a train station with platforms"],
    "Переезды": ["a photo of a railway level crossing", "rail tracks crossing a road"],
    "Мосты": ["a photo of a railway bridge", "a train bridge over a river"],
    "Электрифицированные": ["a photo of electrified railway with catenary wires", "overhead wires above train tracks"],
}
ROAD_CLASSES = {
    "highway": "Шоссе", "street": "Улицы", "unpaved": "Грунтовые",
    "bridge": "Мосты", "roundabout": "Кольца",
}
SURFACE_CLASSES = {
    # 4-классовая модель (asphalt+concrete → твёрдое, gravel+mud → грунт)
    "hard": "Твёрдое покрытие", "ground": "Грунт",
    # старые 6 классов на случай другой модели
    "asphalt": "Твёрдое покрытие", "concrete": "Твёрдое покрытие",
    "gravel": "Грунт", "mud": "Грунт",
    "snow": "Снег", "ice": "Лёд",
}
_lock = threading.Lock()
_models = {
    "type": {"model": None, "tried": False, "paths": (ROAD_MODEL, ROAD_MODEL_FALLBACK),
             "names": ROAD_CLASSES, "label": "тип дороги"},
    "surface6": {"model": None, "tried": False, "paths": (SURFACE6_MODEL, SURFACE6_MODEL_FALLBACK),
                 "names": SURFACE_CLASSES, "label": "покрытие (6 классов)"},
    "surface": {"model": None, "tried": False, "paths": (SURFACE_MODEL, SURFACE_MODEL_FALLBACK),
                "names": SURFACE_CLASSES, "label": "покрытие"},
}


def _load(state):
    from . import build_flags as features
    if not features.allow_agpl():
        return None
    if state["tried"]:
        return state["model"]
    state["tried"] = True
    for p in state["paths"]:
        if p.is_file():
            try:
                from ultralytics import YOLO
                state["model"] = YOLO(str(p))
                log.info("классификатор (%s): %s", state["label"], p)
                break
            except Exception:  # noqa: BLE001
                log.exception("не удалось загрузить %s", p.name)
    return state["model"]


def _predict(state, path):
    model = _load(state)
    if model is None:
        return None
    try:
        res = model.predict(str(path), imgsz=224, verbose=False)[0]
        probs = res.probs.data.cpu().numpy()
        names = model.names
        out = {}
        for i, p in enumerate(probs):
            raw = names.get(i, str(i)) if isinstance(names, dict) else str(names[i])
            key = str(raw).lower()
            label = state["names"].get(key, str(raw))
            out[label] = out.get(label, 0.0) + float(p)
        log.info("дорога (%s, модель): %s", state["label"], ", ".join(
            f"{k} {v * 100:.0f}%" for k, v in sorted(out.items(), key=lambda x: -x[1])[:3]))
        return out
    except Exception:  # noqa: BLE001
        log.exception("predict %s", state["label"])
        return None


TYPE_KEYS = {"Шоссе": "highway", "Улицы": "street", "Грунтовые": "unpaved",
             "Мосты": "bridge", "Кольца": "roundabout"}


def _clip_probs(path, prompts, model_dir=None):
    from PIL import Image, ImageOps
    import torch

    from .terrain import _clip_model, clip_feature

    names = list(prompts)
    texts = [t for n in names for t in prompts[n]]
    model, proc = _clip_model(model_dir)
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    with _lock, torch.no_grad():
        tf = clip_feature(model.get_text_features(**proc(text=texts, return_tensors="pt", padding=True)))
        tf = tf / tf.norm(dim=-1, keepdim=True)
        f = clip_feature(model.get_image_features(**proc(images=im, return_tensors="pt")))
        f = f / f.norm(dim=-1, keepdim=True)
        scores = (100.0 * f @ tf.T).reshape(-1)
        per = len(prompts[names[0]])
        avg = torch.stack([scores[i * per:(i + 1) * per].mean() for i in range(len(names))])
        probs = avg.softmax(0)
    return {n: float(p) for n, p in zip(names, probs, strict=False)}


def classify(path, kind="road", model_dir=None):
    if kind == "road":
        # 6-классовая модель точнее 4-классовой: на городских сценах она даёт
        # асфальт, а старая 4-классовая часто путает его со снегом.
        for key in ("type", "surface6", "surface"):
            out = _predict(_models[key], path)
            if out:
                return out
    prompts = ROAD_PROMPTS if kind == "road" else RAIL_PROMPTS
    out = _clip_probs(path, prompts, model_dir)
    log.info("инфраструктура по фото (%s): %s", kind, ", ".join(
        f"{k} {v * 100:.0f}%" for k, v in sorted(out.items(), key=lambda x: -x[1])[:3]))
    return out


def classify_type(path, model_dir=None):
    """Тип дороги по CLIP: шоссе / улица / грунтовка / мост / кольцо."""
    out = _clip_probs(path, ROAD_PROMPTS, model_dir)
    log.info("тип дороги: %s", ", ".join(
        f"{k} {v * 100:.0f}%" for k, v in sorted(out.items(), key=lambda x: -x[1])[:3]))
    return out
