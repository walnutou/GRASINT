"""Геометрия дороги по фото: маска дороги, осевая линия, изгиб и точки.

Использует SegFormer (Cityscapes), затем ищет главную компоненту дороги,
строит осевую по расстоянию до краёв и считает поворот.
Это приблизительная подсказка, а не точная геодезия.
"""
from __future__ import annotations

import math
import threading

import numpy as np
from PIL import Image, ImageDraw, ImageOps

MODEL_ID = "nvidia/segformer-b0-finetuned-cityscapes-512-1024"
ROAD_CLASS = 0
_lock = threading.Lock()
_state = {"model": None, "proc": None, "tried": False}

RU = {
    "straight": "прямая",
    "gentle_left": "плавный поворот налево",
    "gentle_right": "плавный поворот направо",
    "sharp_left": "резкий поворот налево",
    "sharp_right": "резкий поворот направо",
    "hairpin": "серпантин / разворот",
    "s_curve": "S-образный изгиб",
    "winding": "извилистая",
    "unknown": "не определено",
}


def _load():
    with _lock:
        if _state["tried"]:
            return _state["model"], _state["proc"]
        _state["tried"] = True
        try:
            from transformers import AutoImageProcessor, SegformerForSemanticSegmentation
            _state["proc"] = AutoImageProcessor.from_pretrained(MODEL_ID)
            _state["model"] = SegformerForSemanticSegmentation.from_pretrained(MODEL_ID).eval()
        except Exception:  # noqa: BLE001
            _state["model"], _state["proc"] = None, None
        return _state["model"], _state["proc"]


def available():
    try:
        import transformers  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _road_mask(im):
    model, proc = _load()
    if model is None:
        raise RuntimeError("модель сегментации дороги недоступна")
    import torch
    with _lock, torch.no_grad():
        inp = proc(images=im, return_tensors="pt")
        logits = model(**inp).logits
        pred = torch.nn.functional.interpolate(
            logits, size=(im.height, im.width), mode="bilinear", align_corners=False
        ).argmax(1)[0].cpu().numpy()
    return (pred == ROAD_CLASS).astype(np.uint8)


def _main_component(mask):
    import cv2
    n, lab, _stats, _cent = cv2.connectedComponentsWithStats(mask, 8)
    if n <= 1:
        return mask > 0
    h = mask.shape[0]
    band = lab[int(h * 0.72):, :]
    scores = []
    for i in range(1, n):
        area = int((lab == i).sum())
        bottom = int((band == i).sum())
        if area > 0:
            scores.append((bottom * 3 + area, i))
    if not scores:
        return mask > 0
    scores.sort(reverse=True)
    return lab == scores[0][1]


def _row_points(comp):
    """Точки осевой построчно: от нижнего края вверх, по интервалу дороги."""
    h, w = comp.shape
    pts, prev, miss = [], w / 2.0, 0

    def intervals(xs):
        if xs.size == 0:
            return []
        splits = np.where(np.diff(xs) > 1)[0]
        starts = np.r_[0, splits + 1]
        ends = np.r_[splits, len(xs) - 1]
        return [(xs[a], xs[b]) for a, b in zip(starts, ends, strict=False) if xs[b] - xs[a] >= w * 0.02]

    for y in range(h - 1, 0, -max(2, h // 160)):
        row = comp[max(0, y - 1):min(h, y + 2)].any(axis=0)
        xs = np.where(row)[0]
        iv = intervals(xs)
        if not iv:
            miss += 1
            if miss > 8:
                break
            continue
        best = min(iv, key=lambda ab: 0 if ab[0] - w * 0.08 <= prev <= ab[1] + w * 0.08
                   else min(abs(ab[0] - prev), abs(ab[1] - prev)))
        if not (best[0] - w * 0.08 <= prev <= best[1] + w * 0.08) and \
                min(abs(best[0] - prev), abs(best[1] - prev)) > w * 0.25:
            miss += 1
            if miss > 4:
                break
            continue
        prev = (best[0] + best[1]) / 2.0
        pts.append((float(prev), float(y)))
        miss = 0
    return pts


def _fit_vertical(points, width, height):
    """Робастная парабола x(y) для дороги, уходящей вдаль; точки снизу вверх."""
    from scipy.optimize import least_squares

    arr = np.array(points, float)
    y0 = float(arr[:, 1].max())
    t = (y0 - arr[:, 1]) / max(1.0, height)
    x = arr[:, 0]
    tmax = float(t.max())

    def fit(par):
        a, b, c = par
        return a * t ** 2 + b * t + c - x

    try:
        res = least_squares(fit, np.polyfit(t, x, 2), loss="soft_l1",
                            f_scale=max(2.0, width * 0.02))
        a, b, c = res.x
    except Exception:  # noqa: BLE001
        a, b, c = np.polyfit(t, x, 2)
    out = []
    for k in range(24):
        tk = tmax * k / 23.0
        out.append((float(a * tk ** 2 + b * tk + c), float(y0 - tk * height)))
    return out


def _pca_centerline(comp):
    """Запасной вариант для дороги, идущей поперёк кадра: PCA + расстояние до края."""
    import cv2
    from scipy.optimize import least_squares

    ys, xs = np.nonzero(comp)
    if len(xs) < 100:
        return []
    pts = np.stack([xs, ys], 1).astype(float)
    mean = pts.mean(0)
    cov = np.cov((pts - mean).T)
    vals, vecs = np.linalg.eigh(cov)
    axis = vecs[:, int(np.argmax(vals))]
    if abs(axis[1]) >= abs(axis[0]):
        if axis[1] > 0:
            axis = -axis
    else:
        if axis[0] < 0:
            axis = -axis
    perp = np.array([-axis[1], axis[0]])

    t = (pts - mean) @ axis
    u = (pts - mean) @ perp
    dist = cv2.distanceTransform(comp.astype(np.uint8), cv2.DIST_L2, 5)
    d = dist[ys, xs]

    bins = np.linspace(t.min(), t.max(), 64)
    idx = np.digitize(t, bins) - 1
    centers = []
    for i in range(len(bins) - 1):
        m = idx == i
        if m.sum() < 8:
            continue
        uu = u[m]
        width = float(uu.max() - uu.min())
        thr = np.percentile(d[m], 80)
        top = m & (d >= thr)
        if top.sum() == 0:
            continue
        centers.append((float(t[m].mean()), float(np.median(u[top])), width))
    if len(centers) < 8:
        return []
    arr = np.array(centers)
    med_w = float(np.median(arr[:, 2]))
    keep = arr[:, 2] >= max(4.0, med_w * 0.35)
    if keep.sum() >= 8:
        arr = arr[keep]
    tt, uu = arr[:, 0], arr[:, 1]

    def fit(par):
        a, b, c = par
        return a * tt ** 2 + b * tt + c - uu

    try:
        res = least_squares(fit, np.polyfit(tt, uu, 2), loss="soft_l1", f_scale=max(2.0, med_w * 0.15))
        a, b, c = res.x
    except Exception:  # noqa: BLE001
        a, b, c = np.polyfit(tt, uu, 2)
    out = []
    for k in range(24):
        tk = tt.min() + (tt.max() - tt.min()) * k / 23
        uk = a * tk ** 2 + b * tk + c
        out.append((float(mean[0] + tk * axis[0] + uk * perp[0]),
                    float(mean[1] + tk * axis[1] + uk * perp[1])))
    return out


def _centerline(comp):
    """Сначала построчное слежение (дорога вдаль), иначе PCA (дорога поперёк кадра)."""
    h, w = comp.shape
    row = _row_points(comp)
    if len(row) >= 12:
        span_x = max(p[0] for p in row) - min(p[0] for p in row)
        span_y = max(p[1] for p in row) - min(p[1] for p in row)
        if span_y > span_x * 1.2:
            return _fit_vertical(row, w, h)
    return _pca_centerline(comp)


def curve_from_points(points):
    """Изгиб по упорядоченной ломаной (x, y)."""
    pts = [(float(x), float(y)) for x, y in points]
    cleaned = []
    for p in pts:
        if not cleaned or math.hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) >= 2.0:
            cleaned.append(p)
    if len(cleaned) < 2:
        return {"curve": "unknown", "label": RU["unknown"], "turn_deg": 0.0,
                "max_turn": 0.0, "points": cleaned, "confidence": 0.0}
    ang = []
    for (x0, y0), (x1, y1) in zip(cleaned, cleaned[1:], strict=False):
        dx, dy = x1 - x0, y1 - y0
        if math.hypot(dx, dy) < 1.0:
            continue
        ang.append(math.degrees(math.atan2(dx, -dy)))
    if len(ang) < 2:
        return {"curve": "straight", "label": RU["straight"], "turn_deg": 0.0,
                "max_turn": 0.0, "points": cleaned, "confidence": 0.3}
    turns = []
    for a, b in zip(ang, ang[1:], strict=False):
        d = (b - a + 180.0) % 360.0 - 180.0
        turns.append(d)
    total = sum(turns)
    endpoint = (ang[-1] - ang[0] + 180.0) % 360.0 - 180.0
    max_turn = max(abs(t) for t in turns) if turns else 0.0
    sign_changes = sum(1 for a, b in zip(turns, turns[1:], strict=False) if a * b < 0 and abs(a) > 4 and abs(b) > 4)
    turn = endpoint if abs(endpoint) >= abs(total) * 0.5 else total
    if max_turn < 7 and abs(turn) < 7:
        key = "straight"
    elif sign_changes >= 2 and max_turn >= 12:
        key = "s_curve"
    elif abs(turn) < 12 and max_turn >= 20:
        key = "winding"
    else:
        side = "left" if turn < 0 else "right"
        mag = abs(turn)
        if mag < 25:
            key = "gentle_" + side
        elif mag < 70:
            key = "sharp_" + side
        else:
            key = "hairpin"
    conf = min(1.0, len(cleaned) / 14.0)
    return {"curve": key, "label": RU.get(key, key), "turn_deg": round(turn, 1),
            "max_turn": round(max_turn, 1), "points": cleaned, "confidence": round(conf, 2)}


def _overlay(im, points, road_mask=None):
    base = im.convert("RGBA")
    if road_mask is not None:
        tint = Image.new("RGBA", im.size, (0, 0, 0, 0))
        arr = np.array(tint)
        arr[road_mask > 0] = (70, 140, 255, 70)
        tint = Image.fromarray(arr, "RGBA")
        base = Image.alpha_composite(base, tint)
    draw = ImageDraw.Draw(base)
    if len(points) >= 2:
        draw.line(points, fill=(255, 60, 60, 255), width=max(2, im.width // 320))
        step = max(1, len(points) // 12)
        for i in range(0, len(points), step):
            x, y = points[i]
            r = max(3, im.width // 220)
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(60, 230, 120, 255))
    return base.convert("RGB")


def overlay_points(path, points):
    """Нарисовать точки/линию поверх фото (для ручной разметки)."""
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    return _overlay(im, list(points), None)


def analyze_photo(path):
    """Вернуть маску, осевую, изгиб, точки и картинку с разметкой."""
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    mask = _road_mask(im)
    comp = _main_component(mask)
    points = _centerline(comp)
    if len(points) < 4:
        return {"ok": False, "error": "дорога на фото не найдена", "points": [], "mask": mask}
    res = curve_from_points(points)
    res.update({"ok": True, "overlay": _overlay(im, points, comp), "mask": mask, "size": im.size})
    return res
