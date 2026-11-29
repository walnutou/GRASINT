"""Вода на фото → место съёмки: берег, река, озеро, острова.

Как это работает, автоматически:
  1. Нейросеть SegFormer (ADE20K) находит на фото воду, небо и доли классов sea/river/lake. По геометрии маски
     определяется тип: море/берег, река, озеро; отдельно считаются острова (дырки в воде).
  2. Из OpenStreetMap берутся вода, реки и береговая линия вокруг выбранного центра. Они раскладываются в растр.
  3. Ставится сетка точек съёмки на суше недалеко от воды. Для каждой точки по расту считаются: где вода, как далеко
     заканчивается, какой высоты дальний берег (рельеф AWS Terrain Tiles).
  4. Линия воды на фото (верхняя граница воды в каждом столбце) сравнивается с тем, как она выглядела бы из каждой точки —
     перебираются направление взгляда и фокусное. Ошибка считается в пикселях, как в блоке «Горы».
  5. Тип воды и число островов добавляют штраф: море не может оказаться на маленьком озере, а фото с двумя островами —
     в заливе без островов.

Ограничения честно: OSM неполон, а линия воды, как и линия гор, задаёт направление и дальность до берега, но не
доказывает точку. Результат — гипотезы для проверки по спутнику и Street View.
"""
import math
import time

import numpy as np

from . import logbus, mount_seg, overpass, skyline
from .paths import CACHE_DIR
from .satscan import ll2px

log = logbus.get("water")

OSM_URL = "https://overpass-api.de/api/interpreter"
OUT_DIR = CACHE_DIR / "water"
WATER_LABELS = mount_seg.WATER_LABELS
TYPE_NAMES = {"sea": "море / берег", "river": "река", "lake": "озеро", "unknown": "вода"}
F35_LADDER = [13, 17, 22, 29, 38, 50, 65, 85, 110, 135]
MAX_RANGE = 7000.0            # дальше берег всё равно почти на горизонте; 7 км хватает и экономит загрузку
AZ_STEP = 2.0
EYE = 2.0


class Cancelled(Exception):
    """Поиск остановлен человеком."""


def _ll2px(z, lat, lon):
    """Векторный аналог satscan.ll2px: массивы широт/долгот → пиксели мировой сетки."""
    n = 256 * (2 ** z)
    la = np.clip(np.asarray(lat, dtype=float), -85.0511, 85.0511)
    lo = np.asarray(lon, dtype=float)
    x = (lo + 180.0) / 360.0 * n
    s = np.sin(np.radians(la))
    y = (0.5 - np.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


# ------------------------------------------------------------------ фото ----
def _clean(mask, min_share=0.0006):
    """Убирает мелкий шум и дырки, оставляет компоненты не меньше min_share площади."""
    from scipy import ndimage
    if not mask.any():
        return mask
    mask = ndimage.binary_closing(mask, structure=np.ones((3, 3)))
    lab, n = ndimage.label(mask)
    if n <= 1:
        return mask
    sizes = ndimage.sum(mask, lab, range(1, n + 1))
    keep = np.zeros(n + 1, bool)
    keep[1:] = sizes >= max(12, mask.size * min_share)
    return keep[lab]


def _shore_points(water):
    """Верхняя граница воды в каждом столбце: [[x, y], ...]. Только столбцы, где воды достаточно."""
    H, W = water.shape
    pts = []
    for x in range(W):
        col = water[:, x]
        ys = np.flatnonzero(col)
        if not len(ys):
            continue
        y = int(ys[0])
        if y >= H - 3:
            continue
        run = col[y:min(H, y + max(4, H // 80))]
        if run.mean() < 0.7:
            continue
        pts.append([x, y])
    if len(pts) < 8:
        return pts
    # выбросы: кусты/лодки/блики у самой кромки
    ys = np.array([p[1] for p in pts], float)
    med = np.array([np.median(ys[max(0, i - 2):i + 3]) for i in range(len(ys))])
    pts = [p for p, m in zip(pts, med, strict=False) if abs(p[1] - m) <= H * 0.1]
    if len(pts) < 8:
        return pts
    # Дерево или лодка у левого/правого края дают длинный участок «ближней» кромки: линия воды там ниже
    # (y больше), чем дальний берег. Такие участки шире 30 % кадра считаем настоящим изгибом берега и
    # оставляем, а узкие (обычно крона/причал) убираем, чтобы они не тянули совпадение к неверной точке.
    xs = np.array([p[0] for p in pts], float)
    ys = np.array([p[1] for p in pts], float)
    win = max(14, int(W * 0.1))
    base = np.empty(len(xs))
    for i in range(len(xs)):
        lo, hi = np.searchsorted(xs, xs[i] - win), np.searchsorted(xs, xs[i] + win)
        base[i] = np.percentile(ys[lo:hi], 25)     # дальний берег — верхняя огибающая, а не середина
    bad = (ys - base) > max(4.0, H * 0.015)
    if bad.any():
        keep = np.ones(len(xs), bool)
        i = 0
        while i < len(xs):
            if not bad[i]:
                i += 1
                continue
            j = i
            while j + 1 < len(xs) and bad[j + 1]:
                j += 1
            if xs[j] - xs[i] <= W * 0.30:
                keep[i:j + 1] = False
            i = j + 1
        if keep.sum() >= 8:
            pts = [p for p, k in zip(pts, keep, strict=False) if k]
    return pts


def _islands(water):
    """Число и площадь островов: дырки внутри воды, а не всё подряд."""
    from scipy import ndimage
    filled = ndimage.binary_fill_holes(water)
    holes = filled & ~water
    if not holes.any():
        return 0, 0.0
    lab, n = ndimage.label(holes)
    sizes = ndimage.sum(holes, lab, range(1, n + 1))
    keep = sizes >= max(20, water.size * 0.0008)
    return int(keep.sum()), float(sizes[keep].sum() / max(1, water.size))


def _type_from_geometry(water, sky, classes):
    """Тип воды по классам ADE20K и форме маски. Возвращает (тип, вероятности)."""
    H, W = water.shape
    sea = float(classes.get("sea", 0.0))
    river = float(classes.get("river", 0.0))
    lake = float(classes.get("lake", 0.0))
    # геометрия: вода, которая тянется по всему низу кадра и уходит за оба края — море или большое озеро
    cols = np.flatnonzero(water.any(axis=0))
    rows = np.flatnonzero(water.any(axis=1))
    span = (cols.max() - cols.min()) / W if len(cols) > 1 else 0.0
    height = (rows.max() - rows.min()) / H if len(rows) > 1 else 0.0
    touches_lr = bool(water[:, :max(2, W // 50)].any() and water[:, -max(2, W // 50):].any())
    sky_above = False
    if sky.any():
        sy = np.flatnonzero(sky.any(axis=1))
        wy = np.flatnonzero(water.any(axis=1))
        sky_above = bool(len(sy) and len(wy) and sy.min() < wy.min())
    probs = {"sea": sea, "river": river, "lake": lake}
    # классы модели сильнее геометрии, если их заметная доля
    best = max(probs, key=probs.get)
    if probs[best] >= 0.12:
        probs = {k: 0.55 * v / max(1e-6, sum(probs.values())) for k, v in probs.items()}
        probs[best] += 0.45
        return best, probs
    if span > 0.85 and touches_lr and height > 0.18 and sky_above:
        return "sea", {"sea": 0.7, "lake": 0.2, "river": 0.1}
    if height > 0.12 and span > 0.6 and not touches_lr:
        return "lake", {"lake": 0.6, "river": 0.2, "sea": 0.2}
    if span > 0.5:
        return "river", {"river": 0.55, "lake": 0.3, "sea": 0.15}
    return best if probs[best] > 0 else "unknown", probs


def analyze_photo(path, say, device="cpu", model_dir=None, max_w=1000, cancel=None):
    """Вода на фото. Возвращает словарь с маской, типом, линией воды и картинкой-подсказкой."""
    from PIL import Image, ImageDraw, ImageOps
    say = say or (lambda m, f=None: None)
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    say("Ищу воду на фото (нейросеть)…", 0.03)
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    f35 = None
    try:
        from .structure_fit import exif_f35
        f35 = exif_f35(path)
    except Exception:  # noqa: BLE001
        pass
    if im.width > max_w:
        im = im.resize((max_w, int(im.height * max_w / im.width)))
    W, H = im.size
    water, sky, classes = mount_seg.water_masks(im, say, device, model_dir)
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    water = _clean(water)
    share = float(water.mean())
    if share < 0.004:
        raise RuntimeError("На фото не нашлось воды. Блок ищет места по морю, реке или озеру — на этом снимке их не видно.")
    typ, probs = _type_from_geometry(water, sky, classes)
    n_isl, isl_share = _islands(water)
    pts = _shore_points(water)
    if len(pts) < 10:
        raise RuntimeError("Вода на фото есть, но линия берега не читается (слишком далеко или закрыта). "
                           "Нужен снимок, где видна граница воды и суши.")
    # картинка-подсказка: вода синяя, линия воды зелёная
    ov = im.convert("RGBA")
    blue = np.zeros((H, W, 4), np.uint8)
    blue[..., 2] = 255
    blue[..., 3] = (water * 95).astype(np.uint8)
    ov = Image.alpha_composite(ov, Image.fromarray(blue, "RGBA"))
    d = ImageDraw.Draw(ov)
    d.line([(x, y) for x, y in pts], fill=(60, 230, 90, 255), width=max(2, W // 350))
    ov = ov.convert("RGB")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    outp = OUT_DIR / f"photo_{int(time.time())}.jpg"
    ov.thumbnail((1000, 1000))
    ov.save(outp, quality=88)
    log.info("вода: %s, доля %.2f, островов %d, точек берега %d", typ, share, n_isl, len(pts))
    return {"W": W, "H": H, "f35": f35, "type": typ, "type_probs": probs, "share": share,
            "islands": n_isl, "island_share": isl_share, "shore_pts": pts, "image": str(outp),
            "classes": classes}


# --------------------------------------------------------------- OSM/растр ----
class Geom:
    """Полигон/линия OSM с типом: water (озеро/пруд), river (река), sea (берег), island (остров)."""

    def __init__(self, kind, coords, width_m=0.0, holes=None):
        self.kind, self.coords, self.width_m, self.holes = kind, coords, width_m, holes or []


def _width_m(tags):
    for key in ("width", "est_width"):
        v = str(tags.get(key, "")).replace(",", ".").strip()
        m = __import__("re").search(r"\d+(?:\.\d+)?", v)
        if m:
            try:
                w = float(m.group())
                return w if 1 <= w <= 5000 else 30.0
            except ValueError:
                pass
    return 30.0


def _coords(geom):
    out = []
    for g in geom or []:
        if g and g.get("lat") is not None and g.get("lon") is not None:
            out.append((float(g["lat"]), float(g["lon"])))
    return out


def fetch_features(lat, lon, radius_m, cancel=None, say=None):
    """Вода, реки, берег и острова из OSM вокруг точки."""
    say = say or (lambda m, f=None: None)

    def make_query(area, timeout):
        if area:
            scope = area
        else:
            scope = f"(around:{int(radius_m)},{lat:.6f},{lon:.6f})"
        return f"""[out:json][timeout:{timeout}];
(
  way["natural"="water"]{scope};
  relation["natural"="water"]{scope};
  way["waterway"~"^(river|canal)$"]{scope};
  way["natural"="coastline"]{scope};
  way["place"="island"]{scope};
  relation["place"="island"]{scope};
  way["natural"="bay"]{scope};
);
out geom;"""

    say("Беру воду и берег из OpenStreetMap…", 0.08)
    # fetch_area сам делит большую область на плитки и переживает 429/502/504, которые часто отдаёт Overpass.
    # На большом радиусе плитки крупнее, иначе запросов становятся сотни и поиск вязнет в таймаутах.
    tile_m = 4000 if radius_m <= 15000 else 5000 if radius_m <= 25000 else 6000 if radius_m <= 35000 else 8000
    els, _capped, skipped = overpass.fetch_area(make_query, lat, lon, radius_m, OSM_URL, say=say, cell_m=tile_m,
                                               delay=0.6, min_cell_m=1000, cancel=cancel, budget_s=240,
                                               whole=radius_m <= 15000)
    if skipped:
        say(f"Часть области OpenStreetMap не отдал — беру то, что есть (пропущено участков: {skipped}).")
    feats = []
    for el in els:
        tags = el.get("tags") or {}
        if el.get("type") == "way":
            c = _coords(el.get("geometry"))
            if len(c) < 2:
                continue
            if tags.get("natural") == "coastline":
                feats.append(Geom("sea", c))
            elif tags.get("place") == "island":
                feats.append(Geom("island", c))
            elif tags.get("waterway"):
                feats.append(Geom("river", c, _width_m(tags)))
            else:
                feats.append(Geom("water", c))
        elif el.get("type") == "relation":
            outer, inner = [], []
            for m in el.get("members") or []:
                c = _coords(m.get("geometry"))
                if len(c) < 3:
                    continue
                if m.get("role") == "inner":
                    inner.append(c)
                elif m.get("role") in ("outer", "", None):
                    outer.append(c)
            if not outer:
                continue
            kind = "island" if tags.get("place") == "island" else "water"
            for c in outer:
                feats.append(Geom(kind, c, holes=inner if kind == "water" else []))
    log.info("OSM: объектов воды/берега %d", len(feats))
    return feats


class Grid:
    """Растр OSM вокруг центра: 1 — озеро/пруд, 2 — река, 4 — море, 8 — остров."""

    def __init__(self, lat, lon, radius_m, cell_m):
        self.lat0, self.lon0, self.cell = lat, lon, float(cell_m)
        self.kx = 111320.0 * max(math.cos(math.radians(lat)), 0.05)
        self.rad = radius_m
        self.half = int(math.ceil(radius_m / self.cell)) + 3
        self.W = self.H = 2 * self.half + 1
        self.mask = np.zeros((self.H, self.W), np.uint8)

    def xy(self, la, lo):
        return (lo - self.lon0) * self.kx / self.cell + self.W / 2.0, \
               (self.lat0 - la) * 110574.0 / self.cell + self.H / 2.0

    def ll(self, x, y):
        return (self.lat0 - (y - self.H / 2.0) * self.cell / 110574.0,
                self.lon0 + (x - self.W / 2.0) * self.cell / self.kx)

    def draw(self, feats):
        from PIL import Image, ImageDraw
        im = Image.fromarray(self.mask)
        d = ImageDraw.Draw(im)
        # 1) море: квады справа от линии берега (в OSM суша слева, вода справа)
        for g in feats:
            if g.kind != "sea" or len(g.coords) < 2:
                continue
            for (la1, lo1), (la2, lo2) in zip(g.coords, g.coords[1:], strict=False):
                x1, y1 = self.xy(la1, lo1)
                x2, y2 = self.xy(la2, lo2)
                dx, dy = x2 - x1, y2 - y1
                ln = math.hypot(dx, dy) or 1.0
                # В OSM у линии берега суша слева, вода справа. В координатах растра (x — восток, y — юг)
                # «справа» от вектора (dx, dy) — это (-dy, dx). 20 км в пикселях — на случай, если берег у края растра.
                rx, ry = -dy / ln, dx / ln
                far = 20000.0 / self.cell
                d.polygon([(x1, y1), (x2, y2), (x2 + rx * far, y2 + ry * far), (x1 + rx * far, y1 + ry * far)], fill=4)
        # 2) озёра и реки
        for g in feats:
            if g.kind == "water" and len(g.coords) >= 3:
                d.polygon([self.xy(la, lo) for la, lo in g.coords], fill=1)
                for h in g.holes:                 # внутренние кольца озера — это острова
                    d.polygon([self.xy(la, lo) for la, lo in h], fill=8)
            elif g.kind == "river" and len(g.coords) >= 2:
                w = max(2, int(round(g.width_m / self.cell)))
                d.line([self.xy(la, lo) for la, lo in g.coords], fill=2, width=w)
        # 3) острова поверх воды
        for g in feats:
            if g.kind == "island" and len(g.coords) >= 3:
                d.polygon([self.xy(la, lo) for la, lo in g.coords], fill=8)
        self.mask = np.asarray(im, dtype=np.uint8)
        return self


def _dist_to_water(grid):
    from scipy import ndimage
    water = (grid.mask & 7) > 0
    return ndimage.distance_transform_edt(~water) * grid.cell, water


def _candidates(grid, radius_m, spacing_m=500.0, max_dist=4500.0, cap=800):
    """Точки на суше рядом с водой, где вообще имеет смысл ставить камеру."""
    dist, water = _dist_to_water(grid)
    step = max(1, int(round(spacing_m / grid.cell)))
    pts = []
    for y in range(step, grid.H - step, step):
        for x in range(step, grid.W - step, step):
            if water[y, x] or dist[y, x] > max_dist:
                continue
            la, lo = grid.ll(x, y)
            if math.hypot((la - grid.lat0) * 110574, (lo - grid.lon0) * grid.kx) > radius_m:
                continue
            pts.append((la, lo, float(dist[y, x])))
    pts.sort(key=lambda p: p[2])
    if len(pts) > cap:
        stride = len(pts) / cap
        pts = [pts[int(i * stride)] for i in range(cap)]
    return pts


# ------------------------------------------------------- линия воды с карты ----
def _ray_profiles(grid, cams, dem, eye=EYE, max_range=MAX_RANGE, step_m=40.0, cancel=None):
    """Для каждой камеры: по азимутам (шаг AZ_STEP) высота дальней кромки воды и тип воды.

    Возвращает список словарей {"hor": np.array углов, "type": str, "has": bool}.
    """
    az = np.arange(0.0, 360.0, AZ_STEP)
    nsteps = max(8, int(max_range / step_m))
    dists = (np.arange(nsteps) + 1) * step_m
    out = []
    chunk = 32
    for start in range(0, len(cams), chunk):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        part = cams[start:start + chunk]
        for la, lo, _d in part:
            cx, cy = grid.xy(la, lo)
            if not (0 <= cx < grid.W and 0 <= cy < grid.H):
                out.append(None)
                continue
            b = np.radians(az)[:, None]
            ox = np.sin(b) * dists[None, :] / grid.cell
            oy = -np.cos(b) * dists[None, :] / grid.cell
            xs = np.clip(np.rint(cx + ox).astype(np.int32), 0, grid.W - 1)
            ys = np.clip(np.rint(cy + oy).astype(np.int32), 0, grid.H - 1)
            m = grid.mask[ys, xs]
            water = (m & 7) > 0
            has = water.any(axis=1)
            if not has.any():
                out.append(None)
                continue
            rev = water[:, ::-1]
            far_idx = nsteps - 1 - np.argmax(rev, axis=1)
            far_idx = np.where(has, far_idx, -1)
            far_idx = np.minimum(far_idx, nsteps - 2)
            # тип воды в самой дальней точке
            fvals = m[np.arange(len(az)), np.maximum(far_idx, 0)]
            ftype = np.where((fvals & 4) > 0, 4, np.where((fvals & 2) > 0, 2, 1))
            # точка сразу за водой: там берег
            bi = np.minimum(far_idx + 2, nsteps - 1)
            bank_la, bank_lo = grid.ll(cx + ox[np.arange(len(az)), bi], cy + oy[np.arange(len(az)), bi])
            # высота камеры и дальнего берега
            gx, gy = ll2px(dem.z, la, lo)
            ground = float(dem.sample_px(np.array([gx]), np.array([gy]))[0])
            bx, by = _ll2px(dem.z, bank_la, bank_lo)
            bank = dem.sample_px(bx, by)
            bank = np.where(np.isnan(bank), ground, bank)
            far_m = np.where(has, (far_idx + 1) * step_m, 0.0)
            elev = np.degrees(np.arctan2(bank - (ground + eye), np.maximum(far_m, 1.0)))
            # море: если вода до самого края растра, это горизонт, а не берег
            sea = ((fvals & 4) > 0) & (far_idx >= nsteps - 3)
            elev = np.where(sea, 0.0, elev)
            elev = np.where(has, elev, -90.0)
            typ = "sea" if (ftype[has] == 4).mean() > 0.5 else "river" if (ftype[has] == 2).mean() > 0.4 else "lake"
            out.append({"hor": elev.astype(np.float32), "type": typ, "has": bool(has.any())})
    return out


def _focal_list(f35, W, H):
    diag = math.hypot(W, H)
    if f35:
        return [f35 * s for s in (0.92, 1.0, 1.1)], diag, f"EXIF {f35:.0f} мм"
    return [float(v) for v in F35_LADDER], diag, "не известно (перебор 13–135 мм)"


def _photo_points(photo):
    """(rel, ang) для линии воды на фото при разных фокусных; фото уже уменьшено."""
    W, H = photo["W"], photo["H"]
    pts = [p for p in photo["shore_pts"] if 0 <= p[0] < W and 0 <= p[1] < H]
    if len(pts) > 90:
        pts = pts[::max(1, len(pts) // 90)]
    return pts


def _type_penalty(photo_type, cand_type, W, H):
    """Штраф за несовпадение типа воды — в пикселях, как и ошибка линии.

    Море и большое озеро по фото почти неразличимы, поэтому между ними штраф маленький. Река отличается
    формой сильнее, но и её не надо наказывать слишком жестоко: ошибка линии у хорошего совпадения — единицы
    пикселей, поэтому штраф в сотни пикселей полностью решал бы исход вместо геометрии.
    """
    table = {
        "sea": {"sea": 0.0, "lake": 0.10, "river": 0.55},
        "lake": {"lake": 0.0, "sea": 0.10, "river": 0.30},
        "river": {"river": 0.0, "lake": 0.20, "sea": 0.40},
        "unknown": {"sea": 0.03, "lake": 0.03, "river": 0.03},
    }
    return table.get(photo_type, table["unknown"]).get(cand_type, 0.35) * min(W, H) * 0.06


def _island_penalty(grid, rows, W, photo_islands):
    """Сколько островов видно в кадре из точки при найденном направлении. Слишком много/мало — штраф.

    Остров на фото ищется по дыркам в маске воды, а остров, стоящий на линии берега (как на Lake Bled),
    так не находится. Поэтому при нуле островов на фото острова в кадре НЕ штрафуются: иначе настоящий
    остров, который нейросеть не заметила, отбрасывал бы верный берег.
    """
    if not photo_islands:
        return rows
    from scipy import ndimage
    lab, n = ndimage.label(grid.mask & 8)
    if n == 0:
        cents = []
    else:
        sizes = ndimage.sum(grid.mask & 8, lab, range(1, n + 1))
        cents = [c for c, s in zip(ndimage.center_of_mass(grid.mask & 8, lab, range(1, n + 1)),
                                   sizes, strict=False) if s * grid.cell ** 2 >= 1500]
    if not cents:
        for r in rows:
            r["score"] += min(0.2, 0.04 * photo_islands) * W
        return rows
    for r in rows:
        hfov = math.degrees(math.atan(W / 2.0 / max(1.0, r.get("fpx", 1000.0))))
        nvis = 0
        for cy, cx in cents:
            cla, clo = grid.ll(cx, cy)
            dy = (cla - r["lat"]) * 110574.0
            dx = (clo - r["lon"]) * grid.kx
            if math.hypot(dx, dy) > 20000:
                continue
            brg = (math.degrees(math.atan2(dx, dy)) + 360) % 360
            if abs((brg - r["heading"] + 180) % 360 - 180) <= hfov * 0.6:
                nvis += 1
        r["score"] += min(0.25, abs(nvis - photo_islands) * 0.015) * W
    return rows


def _nms(rows, top, sep_m=1500.0):
    out = []
    for r in rows:
        if all(math.hypot((r["lat"] - o["lat"]) * 110574,
                          (r["lon"] - o["lon"]) * 111320 * math.cos(math.radians(r["lat"]))) >= sep_m for o in out):
            out.append(r)
        if len(out) >= top:
            break
    return out


# ------------------------------------------------------------ картинка ----
def _result_image(feats, lat, lon, heading, rank, zoom=15, size=360, cancel=None):
    """Спутниковый снимок места + контуры воды и стрелка направления взгляда."""
    from PIL import Image, ImageDraw
    from .satscan import Cancelled as SatCancelled
    try:
        from .satscan import _stitch, _tile
        # _stitch берёт только уже скачанные тайлы; для карточки результата докачиваем недостающие
        gx, gy = ll2px(zoom, lat, lon)
        x0, y0 = gx - size / 2.0, gy - size / 2.0
        for tx in range(int(x0 // 256), int((x0 + size) // 256) + 1):
            for ty in range(int(y0 // 256), int((y0 + size) // 256) + 1):
                if cancel is not None and cancel.is_set():
                    raise SatCancelled()
                _tile(zoom, tx, ty, cancel)
        base = _stitch(lat, lon, zoom, size).convert("RGBA")
    except SatCancelled:
        raise Cancelled() from None
    except Exception as e:  # noqa: BLE001
        if cancel is not None and cancel.is_set():
            raise Cancelled() from None
        log.warning("снимок места не склеился: %s", e)
        base = Image.new("RGBA", (size, size), (238, 238, 232, 255))
    d = ImageDraw.Draw(base, "RGBA")
    cx, cy = ll2px(zoom, lat, lon)

    def px(la, lo):
        x, y = ll2px(zoom, la, lo)
        return x - cx + size / 2, y - cy + size / 2

    for g in feats:
        if len(g.coords) < 2:
            continue
        pts = [px(la, lo) for la, lo in g.coords]
        if g.kind == "sea":
            d.line(pts, fill=(70, 150, 255, 220), width=2)
        elif g.kind == "river":
            d.line(pts, fill=(60, 130, 255, 220), width=max(2, int(g.width_m / 15)))
        elif g.kind == "water":
            d.polygon(pts, fill=(60, 140, 255, 110), outline=(40, 110, 230, 220))
        elif g.kind == "island":
            d.polygon(pts, fill=(90, 170, 80, 130), outline=(50, 130, 50, 220))
    r = max(5, size // 60)
    d.ellipse([size / 2 - r, size / 2 - r, size / 2 + r, size / 2 + r], fill=(220, 40, 40, 255), outline=(255, 255, 255, 255))
    if heading is not None:
        a = math.radians(heading)
        L = size * 0.13
        d.line([size / 2, size / 2, size / 2 + math.sin(a) * L, size / 2 - math.cos(a) * L],
               fill=(220, 40, 40, 230), width=max(2, size // 120))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p = OUT_DIR / f"place_{int(time.time())}_{rank}.jpg"
    base.convert("RGB").save(p, quality=88)
    return str(p)


# ------------------------------------------------------------------ поиск ----
def scan(photo_path, lat, lon, radius_km, top=5, progress=None, cancel=None, device="cpu", model_dir=None,
         photo=None, eye=EYE):
    """Полный цикл. photo — уже разобранный analyze_photo (чтобы не гонять нейросеть дважды)."""
    progress = progress or (lambda m, f=None: None)
    t0 = time.time()
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if photo is None:
        photo = analyze_photo(photo_path, progress, device, model_dir, cancel=cancel)
    # Аэрофото/берег: линия воды почти ровная, OSM воду часто не отдаёт.
    # Ищем косу/лагуну по спутнику и привязываем к дорожке — это точнее линии воды.
    if photo.get("type") in ("sea", "river", "lake") and float(photo.get("share") or 0) >= 0.30:
        try:
            from . import water_sat
            sat = water_sat.find(lat, lon, radius_km, top=top, progress=progress, cancel=cancel)
        except Exception as exc:  # noqa: BLE001
            log.warning("спутниковый поиск косы: %s", exc)
            sat = []
        if sat:
            for k, r in enumerate(sat, 1):
                r.update(kind="sat", heading=None, f35=None, rms=None, rel=None,
                         ground=0, ctype="water", rank=k)
            progress("Готово", 1.0)
            return {"results": sat, "photo": photo,
                    "note": ("Линия воды на фото ровная — точку по ней не определить. "
                             "Точка найдена по спутниковому снимку: коса/лагуна у реки, "
                             "координата привязана к ближайшей дорожке. Сверьте с фото."),
                    "secs": time.time() - t0, "type": photo["type"], "focal": "—",
                    "islands": photo["islands"], "cams": 0, "informative": False,
                    "relief": 0.0, "share": 0.0}
    progress("Готовлю воду из OpenStreetMap…", 0.1)
    R = radius_km * 1000.0
    cover = R + MAX_RANGE + 2000.0          # вода нужна не только у центра, но и в пределах луча из любой точки
    cell = 20.0 if R <= 10000 else 30.0 if R <= 25000 else 40.0
    grid = Grid(lat, lon, cover, cell)
    try:
        feats = fetch_features(lat, lon, cover, cancel, progress)
        grid.draw(feats)
    except overpass.Cancelled:
        raise Cancelled() from None
    except Exception as e:  # noqa: BLE001
        log.exception("OSM вода")
        raise RuntimeError(f"Не удалось получить воду из OpenStreetMap: {(str(e).splitlines() or [''])[0][:160]}") from e
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    water = (grid.mask & 7) > 0
    if not water.any():
        raise RuntimeError("Вокруг центра в OpenStreetMap нет воды. Увеличьте радиус или выберите другой центр.")
    progress("Скачиваю рельеф…", 0.2)
    z = 11 if R <= 15000 else 10
    try:
        dem = skyline.load_dem(lat, lon, cover, z, cancel)
    except (Cancelled, skyline.Cancelled):
        raise Cancelled() from None
    except Exception as e:  # noqa: BLE001
        if cancel is not None and cancel.is_set():
            raise Cancelled() from None
        log.warning("рельеф для воды не скачался: %s", e)
        dem = None
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    cams = _candidates(grid, R, spacing_m=500.0 if R <= 15000 else 700.0, max_dist=4500.0, cap=650)
    if not cams:
        raise RuntimeError("Нет точек съёмки на суше рядом с водой: вода занимает всю область или её слишком мало.")
    progress(f"Считаю, как выглядит вода из {len(cams)} точек…", 0.3)
    prof = _ray_profiles(grid, cams, dem, eye=eye, cancel=cancel) if dem is not None else None
    if prof is None:
        raise RuntimeError("Без рельефа нельзя сравнить высоту берега. Проверьте интернет и повторите.")
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    pts = _photo_points(photo)
    f_list, diag, fsrc = _focal_list(photo["f35"], photo["W"], photo["H"])
    fpx = [f / 43.2666 * diag for f in f_list]
    rel, ang = skyline._rel_angles(pts, photo["W"], photo["H"], fpx)
    mid = len(ang) // 2
    span = float(np.ptp(ang[mid])) if ang.shape[1] > 1 else 0.0
    cf = np.polyfit(rel[mid], ang[mid], 1) if len(rel[mid]) > 2 else [0, 0]
    relief = float(np.std(ang[mid] - np.polyval(cf, rel[mid]))) if len(rel[mid]) > 2 else 0.0
    informative = relief >= 0.35 and len(pts) >= 15
    Hs = np.arange(0.0, 360.0, AZ_STEP)
    rows = []
    for i, (p, cam) in enumerate(zip(prof, cams, strict=False)):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if p is None:
            continue
        rms, hd, fi, cc = skyline._fit(p["hor"], AZ_STEP, Hs, rel, ang, fpx, cc_max=25.0)
        pen = _type_penalty(photo["type"], p["type"], photo["W"], photo["H"])
        rows.append({"lat": cam[0], "lon": cam[1], "rms": float(rms), "heading": float(hd), "fi": int(fi),
                     "cc": float(cc), "ctype": p["type"], "pen": float(pen), "score": float(rms + pen),
                     "_i": i, "fpx": fpx[fi]})
        if i % 40 == 0:
            progress(f"Сравниваю с фото: {i} из {len(cams)}", 0.35 + 0.35 * i / len(cams))
    if not rows:
        raise RuntimeError("Ни одна точка рядом с водой не дала линии берега. Увеличьте радиус.")
    rows.sort(key=lambda r: r["score"])
    # уточнение направления у лучших
    for r in rows[:120]:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        p = prof[r["_i"]]
        Hs2 = np.arange(r["heading"] - 2.0, r["heading"] + 2.01, 0.5)
        rms, hd, fi, cc = skyline._fit(p["hor"], AZ_STEP, Hs2, rel, ang, fpx, cc_max=25.0)
        r.update(rms=float(rms), heading=float(hd) % 360, fi=int(fi), cc=float(cc), fpx=fpx[fi])
        r["score"] = float(rms + r["pen"])
    rows.sort(key=lambda r: r["score"])
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    _island_penalty(grid, rows[:200], photo["W"], photo["islands"])
    rows.sort(key=lambda r: r["score"])
    final = _nms(rows, top, sep_m=1200.0)
    progress("Рисую результаты…", 0.8)
    for k, r in enumerate(final, 1):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        r["rank"] = k
        r["f35"] = fpx[r["fi"]] * 43.2666 / diag
        r["rel"] = r["rms"] / photo["W"]
        r["ground"] = 0
        try:
            gx, gy = ll2px(dem.z, r["lat"], r["lon"])
            r["ground"] = int(round(float(dem.sample_px(np.array([gx]), np.array([gy]))[0])))
        except Exception:  # noqa: BLE001
            pass
        r["image"] = _result_image(feats, r["lat"], r["lon"], r["heading"], k, cancel=cancel)
        r["rms"] = round(r["rms"], 1)
        r["score"] = round(r["score"], 1)
        r["heading"] = round(r["heading"], 1)
        r["f35"] = round(r["f35"])
    note = ("Это гипотезы: линия воды задаёт направление и дальность до берега, но не доказывает точку. "
            "Сверьте с фото и спутником; у рек и озёр похожие излучины часто повторяются.")
    if not informative:
        note = ("Линия воды на фото почти ровная: по ней можно проверить, с какой стороны и на какой дальности вода, "
                "но нельзя надёжно назвать точку. Совпадения ниже ничего не доказывают. " + note)
    if photo["type"] == "unknown":
        note = "Тип воды на фото неясен — проверка по типу почти не помогала. " + note
    if final and final[0]["rel"] > 0.03:
        note = "Совпадение слабое: ни одна точка не повторяет линию воды. Проверьте, что вода видна на фото, или увеличьте радиус. " + note
    progress("Готово", 1.0)
    return {"results": final, "photo": photo, "note": note, "secs": time.time() - t0,
            "type": photo["type"], "focal": fsrc, "islands": photo["islands"], "cams": len(cams),
            "informative": informative, "relief": relief, "share": span}
