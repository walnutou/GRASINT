"""Автоматический поиск одинаковых элементов на фото (опоры моста, столбы, колонны, фонари).

Нейросеть OWL-ViT (поиск объектов по текстовому описанию, пакет transformers). Пакет и веса (~600 МБ) ставятся сами
при первом запуске. Из найденного берётся тот тип предметов, которого на фото больше всего и который стоит рядом
в одном ряду; результат — центры предметов слева направо. Отметки можно поправить вручную."""
import subprocess
import sys
import threading

from . import logbus

log = logbus.get("struct_detect")
MODEL = "google/owlvit-base-patch32"
QUERIES = ["a bridge pier", "a bridge support column", "a pole", "a lamp post", "a column", "a pillar",
           "a mast", "a tower pylon", "a tree trunk", "a fence post"]
_lock = threading.Lock()
_cache = {}


class Cancelled(Exception):
    pass


def _have():
    try:
        import transformers  # noqa: F401
        import torch  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def ensure_deps(say):
    if _have():
        return
    with _lock:
        if _have():
            return
        say("Устанавливаю пакет transformers (один раз)…", 0.02)
        err = ""
        for extra in ([], ["--break-system-packages"]):
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "transformers"] + extra,
                               capture_output=True, text=True, timeout=1500)
            if r.returncode == 0:
                break
            err = ((r.stderr or r.stdout or "").strip().splitlines() or ["ошибка pip"])[-1][:200]
            if "externally-managed" not in (r.stderr or "").lower():
                break
        import importlib
        importlib.invalidate_caches()
        if not _have():
            raise RuntimeError(f"не удалось установить transformers ({err}). Вручную: pip install transformers torch")


def _iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    i = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i
    return i / u if u > 0 else 0.0


def pick_row(dets, W, H):
    """dets: [(запрос, оценка, (x0, y0, x1, y1))]. Выбирает самый многочисленный тип в одном ряду.
    Возвращает [(cx, cy)] слева направо."""
    best = []
    for q in {d[0] for d in dets}:
        bx = sorted((d[2] for d in dets if d[0] == q), key=lambda b: (b[0] + b[2]) / 2)
        keep = []
        for b in bx:
            if all(_iou(b, k) < 0.4 for k in keep):
                keep.append(b)
        if len(keep) < 3:
            continue
        ys = sorted((b[1] + b[3]) / 2 for b in keep)
        med = ys[len(ys) // 2]
        hs = sorted(b[3] - b[1] for b in keep)
        mh = hs[len(hs) // 2]
        row = [b for b in keep if abs((b[1] + b[3]) / 2 - med) <= max(0.6 * mh, 0.03 * H)
               and 0.25 * mh <= (b[3] - b[1]) <= 4 * mh]
        if len(row) > len(best):
            best = row
    return [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in best]


def detect(path, say, device="cpu", model_dir=None, thr=0.12, cancel=None):
    """Возвращает {'marks': [(x, y)...], 'W', 'H', 'n_raw'}."""
    from PIL import Image, ImageOps
    ensure_deps(say)
    import torch
    from transformers import OwlViTForObjectDetection, OwlViTProcessor
    if MODEL not in _cache:
        say("Загружаю нейросеть OWL-ViT (один раз, ~600 МБ)…", 0.15)
        kw = {"cache_dir": str(model_dir)} if model_dir else {}
        _cache[MODEL] = (OwlViTProcessor.from_pretrained(MODEL, **kw),
                         OwlViTForObjectDetection.from_pretrained(MODEL, **kw).eval())
    proc, model = _cache[MODEL]
    im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    W, H = im.size
    if cancel and cancel.is_set():
        raise Cancelled()
    say("Ищу на фото опоры, столбы и колонны…", 0.6)
    dev = device if device in ("cuda", "mps") and getattr(torch, device).is_available() else "cpu"
    model.to(dev)
    inp = proc(text=[QUERIES], images=im, return_tensors="pt").to(dev)
    with torch.no_grad():
        out = model(**inp)
    side = max(W, H)     # OWL-ViT отдаёт рамки в координатах квадрата по большей стороне
    sizes = torch.tensor([[side, side]]).to(dev)
    post = getattr(proc, "post_process_grounded_object_detection", None)
    res = (post(out, threshold=thr, target_sizes=sizes, text_labels=[QUERIES]) if post
           else proc.post_process_object_detection(out, threshold=thr, target_sizes=sizes))[0]
    labels = res.get("text_labels") or res.get("labels") or []
    dets = []
    for sc, lb, bx in zip(res["scores"].tolist(), labels, res["boxes"].tolist(), strict=False):
        name = lb if isinstance(lb, str) else QUERIES[int(lb)]
        dets.append((name, sc, tuple(bx)))
    dets = [d for d in dets if (d[2][0] + d[2][2]) / 2 < W and (d[2][1] + d[2][3]) / 2 < H]
    marks = pick_row(dets, W, H)
    log.info("OWL-ViT: рамок %d, в ряду %d", len(dets), len(marks))
    return {"marks": marks, "W": W, "H": H, "n_raw": len(dets)}

def preload(device="cpu", model_dir=None, say=None):
    """Скачать OWL-ViT (кнопка в Настройках)."""
    say = say or (lambda m, f=None: None)
    ensure_deps(say)
    from transformers import OwlViTForObjectDetection, OwlViTProcessor
    kw = {"cache_dir": str(model_dir)} if model_dir else {}
    if MODEL not in _cache:
        say("Загружаю OWL-ViT (~600 МБ)…", 0.1)
        _cache[MODEL] = (OwlViTProcessor.from_pretrained(MODEL, **kw),
                         OwlViTForObjectDetection.from_pretrained(MODEL, **kw).eval())
    return True, "OWL-ViT готов"

