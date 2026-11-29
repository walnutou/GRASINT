"""Детектор объектов ЖД на фото: обученный YOLO11n (RailSem19, мелкие объекты).

Веса: models/rail_yolo.pt (запасные — assets/rail_yolo.pt).
Работает на GPU, при нехватке памяти/отсутствии CUDA — на CPU.
"""
from __future__ import annotations

import threading
from pathlib import Path

from . import logbus
from .paths import HEADS_ASSETS, MODELS_DIR

log = logbus.get("rail_detect")

ROOT = Path(__file__).resolve().parent.parent
MODEL_PATH = MODELS_DIR / "rail_yolo.pt"
FALLBACK_PATH = HEADS_ASSETS / "rail_yolo.pt"

RU = {
    "rail": "рельсы",
    "rail-occluder": "перекрытие рельсов",
    "pole": "опора / столб",
    "crossing": "переезд",
    "switch": "стрелка",
    "switch-indicator": "указатель стрелки",
    "track-sign": "путевой знак",
    "track-signal": "ЖД-светофор",
    "platform": "платформа",
    "train-car": "вагон",
    "buffer-stop": "тупиковый упор",
    "fence": "забор",
    "person": "человек",
    "person-group": "люди",
    "car": "машина",
    "truck": "грузовик",
}

_lock = threading.Lock()
_state = {"model": None, "error": ""}


def weights():
    for p in (MODEL_PATH, FALLBACK_PATH):
        if p.is_file():
            return p
    return None


def available():
    try:
        import ultralytics  # noqa: F401
        return True
    except ImportError:
        return False


def load(device="auto"):
    from . import build_flags as features
    if not features.allow_agpl():
        _state["error"] = "детектор ЖД отключён в коммерческой сборке"
        return None
    with _lock:
        if _state["model"] is not None:
            return _state["model"]
        path = weights()
        if path is None:
            _state["error"] = "нет файла весов models/rail_yolo.pt"
            return None
        try:
            from ultralytics import YOLO

            model = YOLO(str(path))
            _state["model"] = model
            _state["error"] = ""
            return model
        except Exception as e:  # noqa: BLE001
            _state["error"] = str(e)[:200]
            log.exception("не удалось загрузить детектор ЖД")
            return None


def last_error():
    return _state["error"]


def parse(result, limit=60):
    """Разбор результата Ultralytics в простой список."""
    names = getattr(result, "names", {}) or {}
    boxes = getattr(result, "boxes", None)
    out = []
    if boxes is None:
        return out
    for b in boxes:
        try:
            cls = int(b.cls.item())
            conf = float(b.conf.item())
            xyxy = [float(x) for x in b.xyxy[0].tolist()]
        except Exception:  # noqa: BLE001
            continue
        label = names.get(cls, str(cls)) if isinstance(names, dict) else names[cls]
        out.append({"class_id": cls, "label": str(label), "ru": RU.get(str(label), str(label)),
                    "conf": conf, "box": xyxy})
    out.sort(key=lambda x: -x["conf"])
    return out[:limit]


def detect(path, conf=0.25, imgsz=640, device=None, limit=60):
    """Детекция на одном фото. Возвращает {'detections': [...], 'error': str}."""
    model = load()
    if model is None:
        return {"detections": [], "error": last_error() or "детектор недоступен"}
    if device is None:
        try:
            import torch
            device = "0" if torch.cuda.is_available() else "cpu"
        except Exception:  # noqa: BLE001
            device = "cpu"
    try:
        res = model.predict(str(path), conf=conf, imgsz=imgsz, device=device, verbose=False)[0]
    except Exception as e:  # noqa: BLE001
        if str(device) != "cpu":
            try:
                res = model.predict(str(path), conf=conf, imgsz=imgsz, device="cpu", verbose=False)[0]
            except Exception as e2:  # noqa: BLE001
                log.exception("детектор ЖД: ошибка")
                return {"detections": [], "error": str(e2)[:200]}
        else:
            log.exception("детектор ЖД: ошибка")
            return {"detections": [], "error": str(e)[:200]}
    return {"detections": parse(res, limit), "error": ""}
