"""Точка съёмки по ряду одинаковых элементов сооружения: опор моста, столбов, колонн, мачт, фонарей.

Вы (или нейросеть) отмечаете на фото одинаковые элементы по порядку, а у сооружения в OpenStreetMap известна линия
(мост, дорога, рельсы, ЛЭП). Каждый отмеченный элемент — это луч из камеры; он пересекает линию. Шаг между элементами
вдоль линии должен быть одинаковым (и равным известному расстоянию, если вы его указали). Перебираются положение камеры,
направление взгляда и фокусное расстояние; лучше всех та комбинация, у которой шаги выровнялись.
Идея взята из joint.py (опоры моста), но без привязки к одному фото.

Хорошо работает: от 6 элементов, линия сооружения есть в OSM, видны разные расстояния до элементов (не вид в лоб).
Результат — гипотезы, а не доказательство: сверьте с Street View.
"""
import math
import time

import numpy as np

from . import logbus

log = logbus.get("structure_fit")
F35_LADDER = [20, 24, 28, 35, 50, 70]
R_LAT = 110574.0


class Cancelled(Exception):
    pass


def _kx(lat):
    return 111320.0 * math.cos(math.radians(lat))


# ------------------------------------------------------------- линии OSM ----
def fetch_lines(lat, lon, radius_m, url, cancel=None):
    """Линии вокруг точки: [{'name','kind','pts': [(lat, lon)...]}] (мосты, рельсы, дороги, ЛЭП)."""
    from . import overpass

    a = f"(around:{int(radius_m)},{lat:.6f},{lon:.6f})"
    q = ("[out:json][timeout:30];(" +
         f'way["bridge"]["bridge"!="no"]{a};way["man_made"="bridge"]{a};'
         f'way["railway"~"^(rail|light_rail|tram|subway|monorail)$"]{a};'
         f'way["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|pedestrian|footway|cycleway)$"]{a};'
         f'way["power"="line"]{a};' + ");out geom 200;")
    els = overpass.fetch(q, url, attempts=1, timeout=45, use_mirrors=True, cancel=cancel)
    out = []
    for el in els:
        g = el.get("geometry") or []
        if len(g) < 2:
            continue
        t = el.get("tags", {})
        kind = ("мост" if t.get("bridge") not in (None, "no") or t.get("man_made") == "bridge" else
                "рельсы" if t.get("railway") else "ЛЭП" if t.get("power") else "дорога")
        out.append({"id": el.get("id"), "name": t.get("name") or t.get("ref") or f"way {el.get('id')}", "kind": kind,
                    "pts": [(p["lat"], p["lon"]) for p in g]})
    return out


# ---------------------------------------------------------------- решатель ----
def _focals(W, H, f35):
    diag = math.hypot(W, H)
    if f35:
        return [f35 * s / 43.2666 * diag for s in (0.95, 1.0, 1.05)], f"EXIF {f35:.0f} мм"
    return [f / 43.2666 * diag for f in F35_LADDER], "не известно (перебор 20–70 мм)"


def _score_cam(P_a, e, seg_len, chain0, cam, Hs, offs, spacing):
    """Лучший (score, индекс направления, шаг м) для одной камеры и одного фокусного. Всё в метрах (x восток, y север)."""
    w = P_a - cam
    az = np.radians(Hs[:, None] + offs[None, :])              # (nH, N)
    dx, dy = np.sin(az)[..., None], np.cos(az)[..., None]     # (nH, N, 1)
    den = dx * e[:, 1] - dy * e[:, 0]                         # (nH, N, S)
    with np.errstate(divide="ignore", invalid="ignore"):
        t = (w[:, 0] * e[:, 1] - w[:, 1] * e[:, 0]) / den
        u = (w[:, 0] * dy - w[:, 1] * dx) / den
    ok = (t > 25) & (u >= 0) & (u <= 1)
    tt = np.where(ok, t, np.inf)
    i = np.argmin(tt, axis=2)
    tmin = np.take_along_axis(tt, i[..., None], 2)[..., 0]
    valid = np.all(np.isfinite(tmin), axis=1)
    if not valid.any():
        return None
    uu = np.take_along_axis(u, i[..., None], 2)[..., 0]
    ch = chain0[i] + uu * seg_len[i]
    d = np.diff(ch, axis=1)
    sp = np.abs(d)
    m = sp.mean(axis=1)
    cv = sp.std(axis=1) / np.maximum(m, 1e-6)
    mono = np.all(d > 0, axis=1) | np.all(d < 0, axis=1)
    sc = cv + (~mono) * 1.0
    if spacing:
        sc = sc + np.abs(np.log(np.maximum(m, 1e-3) / spacing))
    else:
        sc = sc + ((m < 2.5) | (m > 150)) * 1.0
    sc[~valid] = np.inf
    k = int(np.argmin(sc))
    if not np.isfinite(sc[k]):
        return None
    return float(sc[k]), k, float(m[k])


def solve(xs, W, H, f35, lines, target, radius_m=500.0, spacing=None, top=5, progress=None, cancel=None):
    """xs — столбцы пикселей отмеченных элементов; W, H — размер фото; target=(lat, lon) — примерное место сооружения.
    Возвращает {'results': [{lat, lon, heading, f35, spacing, score, line, kind}], 'focal', 'n'}."""
    progress = progress or (lambda m, f=None: None)
    xs = np.array(sorted(float(x) for x in xs))
    if len(xs) < 5:
        raise ValueError("Нужно отметить не меньше 5 одинаковых элементов (лучше 8–15).")
    lat0, lon0 = target
    kx = _kx(lat0)
    fpx, focal_txt = _focals(W, H, f35)
    cx = W / 2.0
    # линии: только те, что проходят близко к цели (иначе перебор слишком долгий)
    cand = []
    for ln in lines:
        P = np.array([[(lo - lon0) * kx, (la - lat0) * R_LAT] for la, lo in ln["pts"]], float)
        if len(P) < 2:
            continue
        near = np.hypot(P[:, 0], P[:, 1]).min()
        if near > 250:
            continue
        seg_len = np.hypot(*(P[1:] - P[:-1]).T)
        if seg_len.sum() < 3 * 5:
            continue
        cand.append((near, ln, P))
    cand.sort(key=lambda c: c[0])
    cand = cand[:8]
    if not cand:
        raise RuntimeError("Рядом с местом нет линий OSM (мост, рельсы, дорога, ЛЭП), на которые можно опереться.")
    log.info("опор %d, линий %d, фокус %s", len(xs), len(cand), focal_txt)
    results = []
    steps = [(60.0, radius_m), (15.0, 90.0)]
    t0 = time.time()
    for li, (_, ln, P) in enumerate(cand):
        P_a, P_b = P[:-1], P[1:]
        e = P_b - P_a
        seg_len = np.hypot(*e.T)
        chain0 = np.r_[0, np.cumsum(seg_len)][:-1]
        found = []
        centers = [(0.0, 0.0)]
        for si, (st, rad) in enumerate(steps):
            best = []
            for cxm, cym in centers:
                g = np.arange(-rad, rad + 1e-6, st)
                for yy in g:
                    for xx in g:
                        if cancel and cancel.is_set():
                            raise Cancelled()
                        cam = np.array([cxm + xx, cym + yy])
                        if np.hypot(*(P - cam).T).min() < 8:        # камера не на самой линии
                            continue
                        b0 = math.degrees(math.atan2(-cam[0], -cam[1])) % 360     # на цель (0, 0)
                        Hs = b0 + np.arange(-45, 45.01, 0.5 if si == 0 else 0.25)
                        for fi, f in enumerate(fpx):
                            offs = np.degrees(np.arctan((xs - cx) / f))
                            r = _score_cam(P_a, e, seg_len, chain0, cam, Hs, offs, spacing)
                            if r:
                                best.append((r[0], cam[0], cam[1], float(Hs[r[1]]), fi, r[2]))
            best.sort(key=lambda b: b[0])
            if si == 0:
                centers = []
                for b in best:
                    if all(math.hypot(b[1] - c[0], b[2] - c[1]) > 90 for c in centers):
                        centers.append((b[1], b[2]))
                    if len(centers) >= 4:
                        break
                if not centers:
                    break
            else:
                found = best
        spread = 0.0
        if found:
            lim = max(3 * found[0][0], found[0][0] + 0.003)
            same = [b for b in found if b[0] <= lim and b[2] * b[2] > 0 and (b[2] < 0) == (found[0][2] < 0)]
            for i1 in range(len(same)):
                for i2 in range(i1 + 1, len(same)):
                    spread = max(spread, math.hypot(same[i1][1] - same[i2][1], same[i1][2] - same[i2][2]))
        for b in found[:6]:
            results.append({"spread_m": round(spread), "lat": lat0 + b[2] / R_LAT, "lon": lon0 + b[1] / kx, "heading": round(b[3] % 360, 1),
                            "f35": round(fpx[b[4]] * 43.2666 / math.hypot(W, H), 0), "spacing": round(b[5], 1),
                            "score": round(b[0], 4), "line": ln["name"], "kind": ln["kind"]})
        progress(f"Перебираю положения камеры: линия {li + 1} из {len(cand)}", 0.1 + 0.85 * (li + 1) / len(cand))
    results.sort(key=lambda r: r["score"])
    out = []
    for r in results:
        if all(_dist(r, o) > 40 for o in out):
            out.append(r)
        if len(out) >= top:
            break
    return {"results": out, "focal": focal_txt, "n": len(xs), "lines": len(cand), "secs": time.time() - t0}


def _dist(a, b):
    return math.hypot((a["lat"] - b["lat"]) * R_LAT, (a["lon"] - b["lon"]) * _kx(a["lat"]))


def exif_f35(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            v = im.getexif().get_ifd(0x8769).get(0xA405)
            return float(v) if v and float(v) > 0 else None
    except Exception:  # noqa: BLE001
        return None


def run(photo, marks, W, H, target, spacing, url, radius_m=500.0, progress=None, cancel=None):
    """Полный цикл: линии OSM у цели + решение по отметкам (marks — [(x, y)] в пикселях фото размером W×H)."""
    progress = progress or (lambda m, f=None: None)
    progress("Беру из OpenStreetMap линии сооружений рядом…", 0.05)
    lines = fetch_lines(target[0], target[1], radius_m + 150, url, cancel)
    return solve([m[0] for m in marks], W, H, exif_f35(photo), lines, target, radius_m, spacing, 5, progress, cancel)
