"""Горы на фото → место съёмки: линия горизонта на фото сравнивается с рельефом (высоты AWS Terrain Tiles, ~30 м, без ключа).

Как это работает, полностью автоматически:
  1. На фото находится линия «небо → горы» (по скачку яркости в каждом столбце).
  2. Фокусное расстояние берётся из EXIF; если его нет, перебирается ряд от сверхширокого до длиннофокусного.
  3. Вокруг центра поиска раскладывается сетка точек. Для каждой по рельефу считается, как выглядел бы горизонт во все
     стороны (с поправкой на кривизну Земли и рефракцию).
  4. Линия с фото накладывается на этот горизонт при всех направлениях взгляда и фокусных расстояниях; лучшие совпадения
     уточняются на сетке погуще.
Идея и параметры взяты из terrain.py (geo-sleuth).

Важное ограничение: контур дальних гор определяет лишь ЛИНИЮ ВЗГЛЯДА. Сдвиг на несколько сотен метров вдоль неё
почти не меняет картину, поэтому у нескольких результатов оценка может быть почти одинаковой.
Нужна вторая независимая привязка: дорога, река или здание на фото.
"""
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import logbus
from .paths import CACHE_DIR
from .satscan import Cancelled, ll2px, mpp

log = logbus.get("skyline")

TILE = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
UA = "GRASINT/1.0 (personal research tool)"
DEM_DIR = CACHE_DIR / "dem"
OUT_DIR = CACHE_DIR / "terrain"
R_EARTH = 6371008.8
K_REF = 0.13
F35_LADDER = [13, 17, 22, 29, 38, 50, 65, 85, 110, 135]
MAX_TILES = 400
CC_MAX = 6.0          # допустимый сдвиг горизонта по высоте, ° (наклон камеры и неточная линия горизонта)


# ------------------------------------------------------------------ рельеф ----
class Dem:
    """Мозаика высот в пикселях Web Mercator; нет плитки — NaN (а не 0 м, чтобы не выдумать море)."""

    def __init__(self, z, tx0, ty0, h):
        self.z, self.tx0, self.ty0, self.h = z, tx0, ty0, h

    def sample_px(self, x, y):
        xi = np.floor(np.asarray(x) - self.tx0 * 256).astype(np.int32)
        yi = np.floor(np.asarray(y) - self.ty0 * 256).astype(np.int32)
        H, W = self.h.shape
        ok = (xi >= 0) & (xi < W) & (yi >= 0) & (yi < H)
        np.clip(xi, 0, W - 1, out=xi)
        np.clip(yi, 0, H - 1, out=yi)
        out = self.h.ravel().take(yi * W + xi)
        out[~ok] = np.nan
        return out


def _fetch_tile(z, x, y, cancel):
    import requests
    from PIL import Image

    p = DEM_DIR / f"terrarium_{z}_{x}_{y}.png"

    def decode(path):
        try:
            with Image.open(path) as im:
                if im.size != (256, 256):
                    return None
                a = np.asarray(im.convert("RGB"), dtype=np.float32)
        except Exception:  # noqa: BLE001
            return None
        return a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768

    if p.exists():
        a = decode(p)
        if a is not None:
            return a
        p.unlink(missing_ok=True)
    for k in range(4):
        if cancel and cancel.is_set():
            raise Cancelled()
        try:
            r = requests.get(TILE.format(z=z, x=x, y=y), headers={"User-Agent": UA}, timeout=30)
            if r.status_code == 200 and r.content:
                DEM_DIR.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(f".{threading.get_ident()}.part")
                tmp.write_bytes(r.content)
                a = decode(tmp)
                if a is not None:
                    tmp.replace(p)
                    return a
                tmp.unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001
            if e.__class__.__name__ == "OfflineError":
                raise
        time.sleep(2 ** k * 0.5)
    return None


def load_dem(lat, lon, radius_m, z, cancel=None):
    cx, cy = ll2px(z, lat, lon)
    r = radius_m / mpp(z, lat) + 256
    tx0, ty0 = int((cx - r) // 256), int((cy - r) // 256)
    tx1, ty1 = int((cx + r) // 256), int((cy + r) // 256)
    nx, ny = tx1 - tx0 + 1, ty1 - ty0 + 1
    if nx * ny > MAX_TILES:
        raise ValueError(f"Слишком большая область рельефа ({nx}×{ny} плиток): уменьшите радиус")
    h = np.full((ny * 256, nx * 256), np.nan, dtype=np.float32)
    jobs = [(x, y) for y in range(ty0, ty1 + 1) for x in range(tx0, tx1 + 1)]
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda t: _fetch_tile(z, t[0], t[1], cancel), jobs))
    bad = 0
    for (x, y), a in zip(jobs, res, strict=False):
        if a is None:
            bad += 1
            continue
        h[(y - ty0) * 256:(y - ty0 + 1) * 256, (x - tx0) * 256:(x - tx0 + 1) * 256] = a
    if bad > len(jobs) * 0.3:
        raise RuntimeError(f"Не скачались данные рельефа ({bad} из {len(jobs)} плиток). Проверьте интернет.")
    return Dem(z, tx0, ty0, h)


# ---------------------------------------------------------------- фото ----
def _sky_edge(prof, ymin, ymax, k, drop, hold):
    """Первая сверху строка, где над ней ярче, чем под ней, на drop, и ещё hold строк ниже остаются тёмными
    (так пропускаются провода и антенны)."""
    n = len(prof)
    cs = np.concatenate([[0.0], np.cumsum(prof, dtype=np.float64)])
    y = np.arange(max(ymin, k), min(ymax, n - k - hold))
    if y.size == 0:
        return None
    above = (cs[y] - cs[y - k]) / k
    below = (cs[y + k] - cs[y]) / k
    held = (cs[y + k + hold] - cs[y + k]) / hold
    ok = (above - below >= drop) & (above - held >= drop)
    if not ok.any():
        return None
    y0 = int(y[np.argmax(ok)])
    yy = np.arange(max(k, y0 - k), min(n - k, y0 + k + 1))
    g = (cs[yy] - cs[yy - k]) / k - (cs[yy + k] - cs[yy]) / k
    return int(yy[np.argmax(g)])


def extract_ridge(path, n_cols=64, max_w=1000):
    """(точки [[x,y]…], ширина, высота, f35 из EXIF или None). Координаты — на уменьшенной копии."""
    from PIL import Image, ImageOps

    with Image.open(path) as im0:
        f35 = None
        try:
            v = im0.getexif().get_ifd(0x8769).get(0xA405)
            if v and float(v) > 0:
                f35 = float(v)
        except Exception:  # noqa: BLE001
            pass
        im = ImageOps.exif_transpose(im0).convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, int(im.height * max_w / im.width)))
    W, H = im.size
    a = np.asarray(im, dtype=np.float32)
    L = a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114
    k, hold, halfw = max(3, H // 120), max(8, H // 50), max(1, W // 400)
    ymax = int(H * 0.8)
    best = []
    for drop in (30, 18):                                      # при дымке порог ниже
        pts = []
        for x in np.linspace(halfw, W - 1 - halfw, n_cols).astype(int):
            e = _sky_edge(L[:, x - halfw:x + halfw + 1].mean(axis=1), 0, ymax, k, drop, hold)
            if e is not None:
                pts.append([int(x), int(e)])
        if len(pts) > len(best):
            best = pts
        if len(pts) >= n_cols * 0.7:
            break
    if len(best) >= 5:                                         # выбросы: деревья, столбы, облака на гребне
        ys = np.array([p[1] for p in best], dtype=float)
        med = np.array([np.median(ys[max(0, i - 2):i + 3]) for i in range(len(ys))])
        best = [p for p, m in zip(best, med, strict=False) if abs(p[1] - m) <= H * 0.08]
    return best, W, H, f35


# -------------------------------------------------------------- горизонт ----
def _dists(rng, n, near, step):
    """Расстояния вдоль луча. step задан: ровный шаг step м до 15 км (острая вершина в 5 км шире 100 м, шаг 190 м её пропускал),
    дальше шаг растёт. Иначе прежняя геометрическая сетка."""
    if not step:
        return near * (rng / near) ** (np.arange(n) / (n - 1))
    split = min(15000.0, rng)
    d1 = np.arange(near, split, step)
    if rng <= split:
        return d1
    return np.concatenate([d1, split * (rng / split) ** (np.arange(40) / 39.0)])


def horizons(dem, cams, az_step=1.0, rng=40000.0, n=150, near=150.0, eye=2.0, cancel=None, progress=None, step=None):
    """Для каждой точки (lat, lon) — угол возвышения горизонта по азимутам 0..360. Возвращает (hor[ncam, naz], ground[ncam])."""
    az = np.arange(0, 360, az_step)
    dist = _dists(rng, n, near, step)
    b = np.radians(az)[:, None]
    ox, oy = np.sin(b) * dist[None, :], -np.cos(b) * dist[None, :]      # метры на восток и на «вверх по пикселям»
    drop = dist ** 2 / (2 * R_EARTH) * (1 - K_REF)
    hor = np.full((len(cams), len(az)), np.nan, dtype=np.float32)
    ground = np.full(len(cams), np.nan, dtype=np.float32)
    for i, (la, lo) in enumerate(cams):
        if cancel and cancel.is_set():
            raise Cancelled()
        cx, cy = ll2px(dem.z, la, lo)
        g = dem.sample_px(np.array([cx]), np.array([cy]))[0]
        if np.isnan(g):
            continue
        s = 1.0 / mpp(dem.z, la)
        h = dem.sample_px(cx + ox * s, cy + oy * s)
        ang = np.degrees(np.arctan2(h - drop[None, :] - (g + eye), dist[None, :]))
        hor[i] = np.nanmax(np.where(np.isnan(ang), -90.0, ang), axis=1)
        ground[i] = g
        if progress and i % 100 == 0:
            progress(i, len(cams))
    return hor, ground


UP_TOL = 1.5      # градусов: рельеф может торчать выше линии горизонта на фото не больше этого (там были бы видны горы)


def _fit(hor, step, Hs, rel, a, fpx, up=None, w=None, cc_max=CC_MAX):
    """Лучшее (rms в пикселях, heading, индекс фокусного, cc) для одного горизонта. rel, a: (nf, N) смещения и углы точек фото.
    Ошибка считается в пикселях: в градусах длинный фокус всегда «выигрывает», потому что сужает углы.
    w — вес точек (контраст края): шумные столбцы меньше влияют. Крупные выбросы мягко ограничиваются (Хубер), чтобы
    одно дерево или облако не портило совпадение."""
    pos = ((Hs[:, None, None] + rel[None]) % 360.0) / step
    i0 = np.floor(pos).astype(np.int64)
    fr = pos - i0
    nn = len(hor)
    i1 = (i0 + 1) % nn
    i0 %= nn
    model = hor[i0] * (1 - fr) + hor[i1] * fr
    res = a[None] - model
    cc = np.clip(np.median(res, axis=2), -cc_max, cc_max)
    r = res - cc[..., None]
    # Хубер: до 1.5° ошибка учитывается как есть, дальше — с коэффициентом 0.25 (выброс не определяет место)
    k = 1.5
    ar = np.abs(r)
    r = np.where(ar <= k, r, np.sign(r) * (k + (ar - k) * 0.25))
    pxdeg = np.asarray(fpx)[None, :] * math.pi / 180.0
    if w is not None:
        ww = np.asarray(w, dtype=np.float64)
        ww = np.clip(ww, 0.05, 1.0)
        ww = ww / ww.mean()
        rms = np.sqrt((r * r * ww[None, :]).mean(axis=2)) * pxdeg
    else:
        rms = np.sqrt((r * r).mean(axis=2)) * pxdeg
    if up is not None:
        # верхняя граница: весь видимый горизонт на фото (с домами) не может быть ниже рельефа. Если синтетические горы
        # торчат над крышами и небом там, где на фото ничего нет, это не то место
        ru, au = up
        pu = ((Hs[:, None, None] + ru[None]) % 360.0) / step
        j0 = np.floor(pu).astype(np.int64)
        fu = pu - j0
        j1 = (j0 + 1) % nn
        j0 %= nn
        mu = hor[j0] * (1 - fu) + hor[j1] * fu
        v = np.maximum(0.0, mu + cc[..., None] - au[None] - UP_TOL)
        pen = np.sqrt((v * v).mean(axis=2)) * pxdeg
        rms = np.sqrt(rms * rms + 4.0 * pen * pen)
    k = np.unravel_index(int(np.argmin(rms)), rms.shape)
    return float(rms[k]), float(Hs[k[0]]), int(k[1]), float(cc[k])


def _rel_angles(pts, W, H, fpx_list):
    cx, hrow = W / 2.0, H / 2.0
    xs = np.array([p[0] for p in pts], dtype=float)
    ys = np.array([p[1] for p in pts], dtype=float)
    rel = np.stack([np.degrees(np.arctan((xs - cx) / f)) for f in fpx_list])
    ang = np.stack([np.degrees(np.arctan((hrow - ys) / f)) for f in fpx_list])
    return rel, ang


def _grid(lat, lon, radius_m, spacing_m):
    n = int(radius_m // spacing_m)
    out = []
    kx = 111320 * math.cos(math.radians(lat))
    for r in range(-n, n + 1):
        for c in range(-n, n + 1):
            dx, dy = c * spacing_m, r * spacing_m
            if dx * dx + dy * dy <= radius_m ** 2:
                out.append((lat + dy / 110574, lon + dx / kx))
    return out


def _dist_m(a, b):
    return math.hypot((a[0] - b[0]) * 110574, (a[1] - b[1]) * 111320 * math.cos(math.radians(a[0])))


def _nms(rows, top, sep_m):
    out = []
    for r in rows:
        if all(_dist_m((r["lat"], r["lon"]), (o["lat"], o["lon"])) >= sep_m for o in out):
            out.append(r)
        if len(out) >= top:
            break
    return out


def _overlay(photo, W, H, row, fpx, path, seen=None):
    """Крупный план участка с горами: зелёная линия — горы, найденные на фото; красная — как их линия выглядела бы из этого места.
    Красная рисуется только там, где на фото есть горы, чтобы сравнивать было что с чем."""
    from PIL import Image, ImageDraw, ImageOps

    with Image.open(photo) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    sc = im.width / W
    d = ImageDraw.Draw(im)
    hor, step = row["_hor"], row["_step"]

    def horizon_y(x):
        rel = math.degrees(math.atan((x - W / 2) / fpx))
        pos = ((row["heading"] + rel) % 360) / step
        i0 = int(pos) % len(hor)
        v = hor[i0] * (1 - (pos - int(pos))) + hor[(i0 + 1) % len(hor)] * (pos - int(pos))
        return H / 2 - fpx * math.tan(math.radians(v + row["cc"]))

    wd = max(3, im.width // 300)
    if seen:
        sp = sorted(seen)
        x0, x1 = sp[0][0], sp[-1][0]
        red = [(x * sc, horizon_y(x) * sc) for x in range(int(x0), int(x1) + 1, 3)]
        if len(red) > 1:
            d.line(red, fill=(255, 40, 40), width=wd)
        d.line([(x * sc, y * sc) for x, y in sp], fill=(60, 230, 90), width=wd)
        ys = [y for _, y in sp] + [horizon_y(x) for x in (x0, x1)]
        mx, my = max(0.08 * W, (x1 - x0) * 0.25), 0.12 * H
        box = (max(0, x0 - mx) * sc, max(0, min(ys) - my) * sc, min(W, x1 + mx) * sc, min(H, max(ys) + my) * sc)
        if box[2] - box[0] > 20 and box[3] - box[1] > 20:
            im = im.crop(tuple(int(v) for v in box))
            if im.width < 500:                                  # узкий участок увеличиваем, чтобы было видно
                k = 500 / im.width
                im = im.resize((500, max(1, int(im.height * k))))
    else:
        pts = [(x * sc, horizon_y(x) * sc) for x in range(0, W, 3)]
        d.line(pts, fill=(255, 40, 40), width=wd)
    im.thumbnail((1000, 1000))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    im.save(path, quality=88)


def scan(photo, lat, lon, radius_km, top=5, progress=None, cancel=None, loader=load_dem, ridge=None, ridge_fn=None,
         alt_range=None, f35_force=None, eye=2.0):
    """Возвращает {"results": [...], "ridge": n, "secs": s}. Каждый результат: lat, lon, rms (пикселей), heading, f35, ground, image."""
    progress = progress or (lambda m, f=None: None)
    t0 = time.time()
    progress("Ищу линию гор на фото…", 0.02)
    if ridge is None and ridge_fn is not None:
        ridge = ridge_fn(photo)
    wts = None
    if ridge is not None:
        pts, W, H, f35 = ridge[:4]
        if len(ridge) > 5 and ridge[5]:
            wts = list(ridge[5])
        if len(pts) < 8:
            raise RuntimeError("Гор на фоне неба на фото не нашлось (или их видно слишком мало). Проведите линию гор вручную.")
    else:
        pts, W, H, f35 = extract_ridge(photo)
        if len(pts) < 12:
            raise RuntimeError("На фото не нашлась линия гор на фоне неба (нужен хорошо видный горизонт).")
    if f35_force:
        f35 = float(f35_force)
    upts = None
    if ridge is not None and len(ridge) > 4 and ridge[4]:
        upts = ridge[4]
    if not upts:
        try:
            upts = extract_ridge(photo)[0]
        except Exception:  # noqa: BLE001
            upts = []
    if len(upts) > 40:
        upts = upts[::max(1, len(upts) // 40)]
    if len(upts) < 6:
        upts = None
    diag = math.hypot(W, H)
    if f35:
        f_list = [f35 * s for s in (0.92, 1.0, 1.1)]
        src = f"EXIF {f35:.0f} мм"
    else:
        f_list = [float(v) for v in F35_LADDER]
        src = "не известно (перебор 13–135 мм)"
    fpx = [f / 43.2666 * diag for f in f_list]
    if len(pts) > 70:                                     # сотни точек замедляют перебор и не добавляют точности
        order = sorted(range(len(pts)), key=lambda i: pts[i][0])
        step = max(1, len(pts) // 70)
        pts = [pts[i] for i in order][::step]
        if wts is not None:
            wts = [wts[i] for i in order][::step]
    if wts is not None and len(wts) != len(pts):
        wts = None
    rel, ang = _rel_angles(pts, W, H, fpx)
    mid = len(ang) // 2
    span = float(np.ptp(ang[mid]))
    cf = np.polyfit(rel[mid], ang[mid], 1)
    relief = float(np.std(ang[mid] - np.polyval(cf, rel[mid])))       # неровность линии гор после вычитания наклона
    upc = _rel_angles(upts, W, H, fpx) if upts else None
    flat = span < 1.0
    log.info("линия гор: %d точек, размах %.1f°, фокус %s", len(pts), span, src)

    R, rng = radius_km * 1000.0, 40000.0
    spacing = max(400.0, 2 * R / 45)
    progress("Скачиваю рельеф…", 0.06)
    dem = loader(lat, lon, R + rng + 2000, 11 if R <= 15000 else 10, cancel)
    cams = [(round(a, 7), round(b, 7)) for a, b in _grid(lat, lon, R, spacing)]
    progress(f"Считаю горизонт из {len(cams)} точек…", 0.2)
    az_step = 1.0
    hor, ground = horizons(dem, cams, az_step, rng, 150, eye=eye, cancel=cancel, step=100.0,
                           progress=lambda i, n: progress(f"Считаю горизонт: {i} из {n}", 0.2 + 0.3 * i / n))
    Hs = np.arange(0, 360, 1.0)
    rows = []
    for i, (la, lo) in enumerate(cams):
        if cancel and cancel.is_set():
            raise Cancelled()
        if np.isnan(ground[i]) or (alt_range and not (alt_range[0] <= ground[i] <= alt_range[1])):
            continue
        rms, hd, fi, cc = _fit(hor[i], az_step, Hs, rel, ang, fpx, upc, wts)
        if i % 8 == 0:
            time.sleep(0.002)                             # отдаём время окну, чтобы приложение не зависало
        rows.append({"lat": la, "lon": lo, "rms": rms, "heading": hd, "fi": fi, "cc": cc})
        if i % 200 == 0:
            progress(f"Сравниваю с фото: {i} из {len(cams)}", 0.5 + 0.2 * i / len(cams))
    if not rows:
        if alt_range:
            raise RuntimeError(f"В этой области нет мест на высоте {alt_range[0]:.0f}–{alt_range[1]:.0f} м. Проверьте высоту места "
                               f"или центр поиска.")
        raise RuntimeError("В этой области нет данных рельефа.")
    rows.sort(key=lambda r: r["rms"])
    # у лучших 300 точек направление уточняется шагом 0.25°: на 1° у длинного фокуса набегает десяток пикселей
    index = {c: i for i, c in enumerate(cams)}
    for r in rows[:300]:
        i = index[(r["lat"], r["lon"])]
        rms, hd, fi, cc = _fit(hor[i], az_step, np.arange(r["heading"] - 1.0, r["heading"] + 1.01, 0.25), rel, ang, fpx,
                               upc, wts)
        r.update(rms=rms, heading=hd % 360, fi=fi, cc=cc)
    rows = sorted(rows[:300], key=lambda r: r["rms"]) + rows[300:]
    seeds = _nms(rows, top + 1, max(2500.0, spacing * 3))

    rng2 = 30000.0
    # уточнение вокруг лучших: рельеф погуще (z12, шаг луча 40 м), сетка 200 м, направление ±3° шагом 0.25°
    final = []
    for k, s in enumerate(seeds):
        progress(f"Уточняю место {k + 1} из {len(seeds)}…", 0.72 + 0.25 * k / len(seeds))
        d2 = loader(s["lat"], s["lon"], 2500 + rng2 + 1500, 12, cancel)
        cs = _grid(s["lat"], s["lon"], 2500.0, 200.0)
        h2, g2 = horizons(d2, cs, 0.5, rng2, 200, eye=eye, cancel=cancel, step=40.0)
        f0 = fpx[s["fi"]]
        scales = [0.9, 0.95, 1.0, 1.05, 1.1]
        if f35:
            scales = [0.97, 1.0, 1.03]
        fl = [f0 * m for m in scales]
        rel2, ang2 = _rel_angles(pts, W, H, fl)
        Hs2 = np.arange(s["heading"] - 3, s["heading"] + 3.01, 0.25)
        upl = _rel_angles(upts, W, H, fl) if upts else None
        best = None
        for j, (la, lo) in enumerate(cs):
            if np.isnan(g2[j]) or (alt_range and not (alt_range[0] <= g2[j] <= alt_range[1])):
                continue
            rms, hd, fi, cc = _fit(h2[j], 0.5, Hs2, rel2, ang2, fl, upl, wts)
            if best is None or rms < best["rms"]:
                best = {"lat": la, "lon": lo, "rms": rms, "heading": hd % 360, "cc": cc, "fpx": fl[fi],
                        "ground": float(g2[j]), "_hor": h2[j], "_step": 0.5}
        if best:
            final.append(best)
    final.sort(key=lambda r: r["rms"])
    final = _nms(final, top, 2000.0)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    for k, r in enumerate(final, 1):
        r["rank"] = k
        r["f35"] = r["fpx"] * 43.2666 / diag
        p = OUT_DIR / f"sky_{stamp}_{k}.jpg"
        _overlay(photo, W, H, r, r["fpx"], p, pts)
        r["image"] = str(p)
        r["rel"] = r["rms"] / W                  # ошибка в долях ширины кадра
        r["rms"] = round(r["rms"], 1)
        r["heading"] = round(r["heading"], 1)
        r["f35"] = round(r["f35"], 0)
        r["ground"] = round(r["ground"])
        for key in ("_hor", "_step", "fpx"):
            r.pop(key, None)
    note = ""
    if flat:
        note = "Линия гор на фото почти ровная — по ней место определяется плохо."
    elif len(final) > 1 and final[1]["rms"] - final[0]["rms"] < max(1.0, 0.3 * final[0]["rms"]):
        note = ("Несколько мест подходят почти одинаково: контур гор определяет лишь направление взгляда, а не расстояние. "
                "Выберите по второй привязке: дорога, река, постройки на фото.")
    xs = [p[0] for p in pts]
    share = (max(xs) - min(xs)) / W
    informative = share >= 0.25 and relief >= 0.4
    if not informative:
        note = ("Линия гор на фото почти ровная и короткая: по ней можно только исключить места, где горы торчали бы над "
                "домами, но не назвать конкретное. Совпадения ниже ничего не доказывают. " + note)
    if final and final[0]["rel"] > 0.02:
        note = "Совпадение слабое: ни одно место не повторяет линию гор. Проверьте линию гор (зелёная) или радиус поиска. " + note
    progress("Готово", 1.0)
    return {"results": final, "ridge": len(pts), "share": share, "relief": relief, "informative": informative, "focal": src, "note": note, "secs": time.time() - t0}
