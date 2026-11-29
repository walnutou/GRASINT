"""Инверсионные следы самолётов на фото с земли: поиск следа и перевод пикселей в азимут и угол места.

Почему не junzis/contrail-seg: эта сеть обучена на спутниковых снимках (GOES-16), на фото с земли она не работает.
Здесь классический подход: маска неба (SegFormer из mount_seg; без него — верхняя часть кадра), ярким тонким
линиям на небе ищутся гребни по матрице вторых производных, дальше вероятностное преобразование Хафа и склейка отрезков
на одной прямой. След на фото — почти прямая, светлее неба, длиннее 12 % диагонали.

Геометрия: pix_to_azel / azel_to_pix переводят пиксель в направление на небе по фокусному (эквивалент 35 мм), азимуту
камеры (heading) и наклону (pitch, 0 — камера по горизонту).
"""
import math

import numpy as np

from . import logbus
from .paths import CACHE_DIR

log = logbus.get("contrail")
OUT_DIR = CACHE_DIR / "contrail"


# ----------------------------------------------------------------- геометрия ----
def focal_px(W, H, f35):
    """Фокусное расстояние в пикселях по эквиваленту 35 мм (диагональ кадра 43.27 мм)."""
    return f35 / 43.2666 * math.hypot(W, H)


def pix_to_azel(x, y, W, H, f_px, heading, pitch=0.0, roll=0.0):
    """Пиксели → (азимут°, угол места°). x, y — числа или массивы. Азимут от севера по часовой."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    rx, ry, rz = (x - W / 2.0) / f_px, (H / 2.0 - y) / f_px, np.ones_like(x)
    cr, sr = math.cos(math.radians(roll)), math.sin(math.radians(roll))
    rx, ry = rx * cr - ry * sr, rx * sr + ry * cr
    cp, sp = math.cos(math.radians(pitch)), math.sin(math.radians(pitch))
    ry, rz = ry * cp + rz * sp, rz * cp - ry * sp
    az = (heading + np.degrees(np.arctan2(rx, rz))) % 360.0
    el = np.degrees(np.arctan2(ry, np.hypot(rx, rz)))
    return az, el



# ----------------------------------------------------------------- детектор ----
def _sky_mask(img, say, device, model_dir, use_nn=True):
    """Булева маска неба. Нейросеть, если доступна; иначе верхние 60 % кадра, где не слишком тёмно."""
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    if use_nn:
        try:
            from . import mount_seg
            _m, sky = mount_seg.masks(img, say, device, model_dir)
            if sky.mean() > 0.03:
                return sky, "нейросеть"
        except Exception as e:  # noqa: BLE001
            log.warning("маска неба нейросетью не получилась: %s", e)
    H, W = a.shape[:2]
    lum = a.mean(axis=2)
    m = np.zeros((H, W), bool)
    m[: int(H * 0.6)] = lum[: int(H * 0.6)] > 60
    return m, "верх кадра"


def _ridge(lum, sigma):
    """Сила яркого гребня (тонкая светлая линия) на масштабе sigma: -λmin матрицы Гессе."""
    import cv2
    g = cv2.GaussianBlur(lum, (0, 0), sigma)
    dxx = cv2.Sobel(g, cv2.CV_32F, 2, 0, ksize=3)
    dyy = cv2.Sobel(g, cv2.CV_32F, 0, 2, ksize=3)
    dxy = cv2.Sobel(g, cv2.CV_32F, 1, 1, ksize=3)
    tmp = np.sqrt(((dxx - dyy) * 0.5) ** 2 + dxy ** 2)
    lam_min = (dxx + dyy) * 0.5 - tmp
    return np.maximum(0.0, -lam_min) * sigma ** 2


def _merge(segs, tol_deg=4.0, gap=0.06, diag=1.0):
    """Склеивает отрезки Хафа, лежащие почти на одной прямой. segs: [(x0,y0,x1,y1)]. Возвращает [(x0,y0,x1,y1)]."""
    segs = [list(map(float, s)) for s in segs]
    used = [False] * len(segs)
    out = []
    for i, s in enumerate(segs):
        if used[i]:
            continue
        used[i] = True
        pts = [(s[0], s[1]), (s[2], s[3])]
        ang = math.degrees(math.atan2(s[3] - s[1], s[2] - s[0])) % 180
        changed = True
        while changed:
            changed = False
            P = np.array(pts)
            c = P.mean(axis=0)
            u = np.array([math.cos(math.radians(ang)), math.sin(math.radians(ang))])
            for j, t in enumerate(segs):
                if used[j]:
                    continue
                a2 = math.degrees(math.atan2(t[3] - t[1], t[2] - t[0])) % 180
                da = min(abs(a2 - ang), 180 - abs(a2 - ang))
                if da > tol_deg:
                    continue
                mid = np.array([(t[0] + t[2]) / 2, (t[1] + t[3]) / 2])
                off = abs((mid - c)[0] * u[1] - (mid - c)[1] * u[0])
                if off > 0.012 * diag + 3:
                    continue
                proj = [(np.array(p) - c) @ u for p in pts]
                tp = [(np.array([t[0], t[1]]) - c) @ u, (np.array([t[2], t[3]]) - c) @ u]
                lo, hi = min(proj), max(proj)
                if min(tp) > hi + gap * diag or max(tp) < lo - gap * diag:
                    continue
                pts += [(t[0], t[1]), (t[2], t[3])]
                used[j] = True
                changed = True
                P = np.array(pts)
                # направление уточняется по всем точкам
                c = P.mean(axis=0)
                _, _, vt = np.linalg.svd(P - c)
                ang = math.degrees(math.atan2(vt[0][1], vt[0][0])) % 180
                u = np.array([math.cos(math.radians(ang)), math.sin(math.radians(ang))])
        P = np.array(pts)
        c = P.mean(axis=0)
        _, _, vt = np.linalg.svd(P - c)
        u = vt[0]
        t = (P - c) @ u
        out.append(tuple(c + u * t.min()) + tuple(c + u * t.max()))
    return out


def detect(path, say=None, device="cpu", model_dir=None, max_lines=3, use_nn=True, max_side=1400):
    """Ищет следы. Возвращает {'lines': [{'p0','p1','length','score','contrast'}], 'W','H','sky_frac','sky_by','overlay'}.
    Координаты — в пикселях исходного фото (уменьшение внутри компенсируется). lines отсортированы по score."""
    import cv2
    from PIL import Image, ImageDraw, ImageOps
    say = say or (lambda m, f=None: None)
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    ow, oh = im.size
    k = min(1.0, max_side / max(ow, oh))
    small = im.resize((max(1, int(ow * k)), max(1, int(oh * k)))) if k < 1 else im
    W, H = small.size
    say("Ищу небо на фото…", 0.2)
    sky, by = _sky_mask(small, say, device, model_dir, use_nn)
    lum = np.asarray(small.convert("L"), dtype=np.float32)
    say("Ищу светлые линии на небе…", 0.6)
    ridge = np.maximum(_ridge(lum, 1.5), _ridge(lum, 3.0))
    sky_er = cv2.erode(sky.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0     # края неба (крыши, провода) не считаем
    vals = ridge[sky_er]
    if vals.size < 100:
        return {"lines": [], "W": ow, "H": oh, "sky_frac": 0.0, "sky_by": by, "overlay": None}
    thr = max(float(np.percentile(vals, 99.0)), float(vals.mean() + 4 * vals.std()))
    bw = ((ridge > thr) & sky_er).astype(np.uint8) * 255
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    diag = math.hypot(W, H)
    raw = cv2.HoughLinesP(bw, 1, np.pi / 360, threshold=30, minLineLength=int(0.04 * diag), maxLineGap=int(0.02 * diag))
    segs = [tuple(int(v) for v in r) for r in np.asarray(raw).reshape(-1, 4)] if raw is not None else []
    merged = _merge(segs, diag=diag)
    lines = []
    for x0, y0, x1, y1 in merged:
        length = math.hypot(x1 - x0, y1 - y0)
        if length < 0.12 * diag:
            continue
        n = int(length)
        xs, ys = np.linspace(x0, x1, n).astype(int).clip(0, W - 1), np.linspace(y0, y1, n).astype(int).clip(0, H - 1)
        inside = float(sky[ys, xs].mean())
        if inside < 0.85:                                       # след лежит на небе, а не на земле
            continue
        on = float((ridge[ys, xs] > thr * 0.5).mean())        # доля длины, где действительно есть светлый гребень
        if on < 0.5:
            continue
        # контраст: яркость на линии против яркости по бокам
        nx, ny = -(y1 - y0) / length, (x1 - x0) / length
        side = []
        for off in (-8, 8):
            sx, sy = (xs + nx * off).astype(int).clip(0, W - 1), (ys + ny * off).astype(int).clip(0, H - 1)
            side.append(lum[sy, sx].mean())
        contrast = float(lum[ys, xs].mean() - np.mean(side))
        if contrast < 3:
            continue
        score = (length / diag) * on * min(1.0, contrast / 25.0)
        lines.append({"p0": (x0 / k, y0 / k), "p1": (x1 / k, y1 / k), "length": length / k / math.hypot(ow, oh),
                      "score": round(score, 3), "contrast": round(contrast, 1)})
    lines.sort(key=lambda r: -r["score"])
    lines = lines[:max_lines]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ov = None
    if lines:
        o = im.copy()
        d = ImageDraw.Draw(o)
        for i, ln in enumerate(lines):
            d.line([ln["p0"], ln["p1"]], fill=(255, 60, 60) if i == 0 else (255, 200, 40), width=max(3, ow // 300))
        o.thumbnail((1200, 1200))
        ov = str(OUT_DIR / f"trail_{abs(hash(str(path))) % 10 ** 8}.jpg")
        o.save(ov, quality=88)
    log.info("следы: найдено %d, небо по: %s", len(lines), by)
    return {"lines": lines, "W": ow, "H": oh, "sky_frac": float(sky.mean()), "sky_by": by, "overlay": ov}
