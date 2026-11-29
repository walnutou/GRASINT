"""Сравнение «фото ↔ фото» нейросетью для узнавания МЕСТА — MegaLoc (DINOv2 + агрегация, CVPR 2025).

GeoCLIP учили угадывать координаты по виду местности, а не отличать один дом от соседнего: у него «похоже» всё,
что выглядит как панельная девятиэтажка. MegaLoc создан именно для того, чтобы узнавать то же самое место с другого
ракурса и в другую погоду. Код модели лежит в megaloc_model.py (лицензия MIT, gmberton/MegaLoc), веса (~400 МБ)
скачиваются один раз с Hugging Face (gberton/MegaLoc) в папку моделей.

Если модель недоступна (нет интернета, нет safetensors) — вызывающий код остаётся на GeoCLIP и пишет об этом.
"""
import threading
import time

import numpy as np

from . import logbus

log = logbus.get("matcher")

SIZE = 322
_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
_state = {"model": None, "dev": "cpu", "error": "", "lock": threading.Lock()}


def available() -> bool:
    try:
        import huggingface_hub  # noqa: F401,F811
        import safetensors  # noqa: F401,F811
        import torch  # noqa: F401,F811
        return True
    except ImportError:
        return False


def load(device="cpu", threads=0, model_dir=None, say=None):
    """Загружает модель один раз. Возвращает True/False; причина неудачи — в last_error()."""
    with _state["lock"]:
        if _state["model"] is not None:
            return True
        if _state["error"]:
            return False
        say = say or (lambda m, f=None: None)
        t0 = time.time()
        try:
            import torch
            from huggingface_hub import hf_hub_download
            from safetensors.torch import load_file

            from .megaloc_model import MegaLoc

            if threads and threads > 0:
                torch.set_num_threads(threads)
            dev = device if (device != "cuda" or torch.cuda.is_available()) else "cpu"
            say("Загружаю нейросеть сравнения MegaLoc (первый раз скачивается ~400 МБ)…", 0.02)
            kw = {"cache_dir": str(model_dir)} if model_dir else {}
            path = hf_hub_download(repo_id="gberton/MegaLoc", filename="model.safetensors", **kw)
            m = MegaLoc()
            m.load_state_dict(load_file(path))
            m.eval().to(dev)
            _state.update(model=m, dev=dev)
            log.info("MegaLoc готов за %.1f с (устройство: %s)", time.time() - t0, dev)
            return True
        except Exception as e:  # noqa: BLE001
            _state["error"] = (str(e).splitlines() or [e.__class__.__name__])[0][:200]
            log.warning("MegaLoc не загружен: %s", _state["error"])
            return False


def last_error() -> str:
    return _state["error"]


def reset():
    """Позволяет повторить загрузку после сбоя (например, появился интернет)."""
    _state["error"] = ""


def encode(path):
    """L2-нормированный дескриптор фото (8448) или None."""
    import torch
    from PIL import Image, ImageOps

    m = _state["model"]
    if m is None:
        return None
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB").resize((SIZE, SIZE), Image.Resampling.BICUBIC)
    a = (np.asarray(im, dtype=np.float32) / 255.0 - _MEAN) / _STD
    x = torch.from_numpy(a.transpose(2, 0, 1).copy()).unsqueeze(0).to(_state["dev"])
    with torch.inference_mode():
        d = m(x)
    return d[0].float().cpu().numpy()


def similarity(a, b) -> float:
    return float(np.dot(a, b))
