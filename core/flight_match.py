"""След самолёта на фото + трек рейса → место съёмки.

Идея. Самолёт летит по известному 3D-треку (широта, долгота, высота по времени, из ADS-B). Его инверсионный след на фото —
это тот же трек, видимый с земли. Если известны время, азимут камеры (направление взгляда) и фокусное, то для каждой
точки площадки на карте можно посчитать, как этот трек выглядел бы на небе, и сравнить с линией следа на фото. Лучше всего
совпадают точки, откуда фото снято. Если на фото виден и сам самолёт (голова следа), место определяется напрямую: известны
его координаты и высота, угол места даёт расстояние, азимут даёт сторону.

Что нужно:
  · время съёмки (UTC), азимут камеры (из EXIF или руками; если неизвестен, подбирается, но результат хуже),
  · приблизительная область (центр и радиус) — чем меньше, тем надёжнее,
  · треки рейсов за это время: CSV (Flightradar24 / FlightAware / любой с колонками время, широта, долгота, высота),
    OpenSky Trino (нужен аккаунт OpenSky) или свежий снимок через живое REST (только если фото сделано минуты назад).
Это гипотезы: дрейф следа ветром, наклон камеры и точность высоты дают ошибку в километры.
"""
import csv
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import logbus

log = logbus.get("flights")
R_EARTH = 6371000.0 * 1.13            # с учётом рефракции
R_LAT = 110574.0
FT = 0.3048


class Cancelled(Exception):
    pass


class Track:
    """Один рейс: массивы времени (unix, UTC), широты, долготы, высоты (м над уровнем моря)."""

    def __init__(self, name, t, lat, lon, alt):
        o = np.argsort(t)
        self.name = name
        self.t, self.lat, self.lon, self.alt = (np.asarray(v, float)[o] for v in (t, lat, lon, alt))

    def covers(self, t0, t1):
        return len(self.t) > 1 and self.t[0] <= t1 and self.t[-1] >= t0

    def at(self, ts):
        ts = np.asarray(ts, float)
        return (np.interp(ts, self.t, self.lat), np.interp(ts, self.t, self.lon), np.interp(ts, self.t, self.alt))


# ------------------------------------------------------------------ источники ----
def _to_unix(v):
    v = str(v).strip().strip('"')
    try:
        f = float(v)
        return f / 1000.0 if f > 1e11 else f
    except ValueError:
        pass
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00").replace(" ", "T"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return None


def parse_csv(path):
    """CSV выгрузка трека: Flightradar24 (Timestamp, UTC, Callsign, Position, Altitude[ft]…) или любой CSV с колонками
    времени, широты, долготы и высоты. Несколько рейсов в одном файле разделяются колонкой icao24/callsign/flight."""
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    sample = text[:2000]
    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t") if sample.strip() else csv.excel
    rows = list(csv.DictReader(text.splitlines(), dialect=dialect))
    if not rows:
        raise ValueError("Пустой CSV.")
    low = {k.lower().strip(): k for k in rows[0].keys() if k}

    def col(*names):
        for n in names:
            if n in low:
                return low[n]
        return None
    ct = col("timestamp", "time", "ts", "unix", "utc", "datetime")
    cpos = col("position")
    cla, clo = col("lat", "latitude"), col("lon", "lng", "longitude")
    calt = col("altitude", "alt", "alt_m", "baroaltitude", "geoaltitude", "alt_ft", "altitude_ft", "altitude (ft)")
    cid = col("icao24", "flight", "callsign", "id")
    if not ct or not calt or not (cpos or (cla and clo)):
        raise ValueError("В CSV нужны колонки: время, широта и долгота (или Position), высота.")
    feet = calt.lower() in ("altitude", "alt_ft", "altitude_ft", "altitude (ft)") and calt.lower() != "alt_m"
    if calt.lower() in ("baroaltitude", "geoaltitude", "alt_m", "alt"):
        feet = False
    groups = {}
    for r in rows:
        t = _to_unix(r[ct])
        if t is None:
            continue
        try:
            if cpos:
                la, lo = (float(x) for x in re.split(r"[,; ]+", str(r[cpos]).strip().strip('"'))[:2])
            else:
                la, lo = float(str(r[cla]).replace(",", ".")), float(str(r[clo]).replace(",", "."))
            al = float(str(r[calt]).replace(",", ".")) * (FT if feet else 1.0)
        except (ValueError, TypeError):
            continue
        groups.setdefault(r[cid] if cid else Path(path).stem, []).append((t, la, lo, al))
    out = []
    for name, pts in groups.items():
        if len(pts) >= 3:
            a = np.array(pts)
            out.append(Track(str(name), a[:, 0], a[:, 1], a[:, 2], a[:, 3]))
    if not out:
        raise ValueError("В CSV не нашлось ни одного трека из трёх и более точек.")
    return out


def opensky_trino(t0, t1, bounds, say=None, user="", password=""):
    """Исторические треки через pyopensky (Trino). Нужен аккаунт OpenSky: https://opensky-network.org (бесплатно для
    исследований; доступ к архиву запрашивается в аккаунте). bounds = (запад, юг, восток, север). Пакет ставится сам."""
    say = say or (lambda m, f=None: None)
    try:
        from pyopensky.trino import Trino
    except ImportError:
        import subprocess
        import sys
        say("Ставлю пакет pyopensky (один раз)…", 0.02)
        for extra in ([], ["--break-system-packages"]):
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "pyopensky"] + extra,
                               capture_output=True, text=True, timeout=900)
            if r.returncode == 0:
                break
        import importlib
        importlib.invalidate_caches()
        from pyopensky.trino import Trino
    import pandas as pd
    say("Запрашиваю архив OpenSky (может занять минуты)…", 0.1)
    try:
        tr = Trino(user, password) if user else Trino()
    except TypeError:
        tr = Trino()
    df = tr.history(start=datetime.fromtimestamp(t0, timezone.utc), stop=datetime.fromtimestamp(t1, timezone.utc),
                         bounds=tuple(bounds))
    if df is None or len(df) == 0:
        return []
    ts = pd.to_datetime(df["time"], utc=True)
    df = df.assign(_t=(ts - pd.Timestamp("1970-01-01", tz="UTC")).dt.total_seconds())
    altc = "geoaltitude" if "geoaltitude" in df.columns else "baroaltitude"
    out = []
    for icao, g in df.dropna(subset=["lat", "lon", altc]).groupby("icao24"):
        if len(g) >= 3:
            cs = str(g["callsign"].dropna().iloc[0]).strip() if "callsign" in g and g["callsign"].notna().any() else ""
            out.append(Track(f"{cs or icao} ({icao})", g["_t"].values, g["lat"].values, g["lon"].values, g[altc].values))
    return out



# ------------------------------------------------------------------ геометрия ----
def _enu(lat, lon, lat0, lon0):
    kx = 111320.0 * math.cos(math.radians(lat0))
    return (np.asarray(lon) - lon0) * kx, (np.asarray(lat) - lat0) * R_LAT


def _ll(x, y, lat0, lon0):
    kx = 111320.0 * math.cos(math.radians(lat0))
    return lat0 + np.asarray(y) / R_LAT, lon0 + np.asarray(x) / kx


def _azel_from(cx, cy, ch, px, py, pa):
    """Азимут и угол места точек (px, py, высота pa) из камер (cx, cy, высота ch). Массивы: камеры (C,1), точки (1,S)."""
    dx, dy = px - cx, py - cy
    D = np.hypot(dx, dy)
    z = pa - ch - D * D / (2 * R_EARTH)
    az = np.degrees(np.arctan2(dx, dy)) % 360.0
    el = np.degrees(np.arctan2(z, np.maximum(D, 1.0)))
    return az, el, D


def _sphere_xy(az, el, az0=0.0):
    """Плоские координаты небосвода для сравнения расстояний: (разность азимутов × cos el, el), градусы."""
    d = ((az - az0 + 180.0) % 360.0) - 180.0
    return d * np.cos(np.radians(el)), el


def _line_points(line_px, n=20):
    (x0, y0), (x1, y1) = line_px
    t = np.linspace(0, 1, n)
    return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t


def solve(tracks, line, W, H, f_px, t_photo, center, radius_km, heading=None, head=None, cam_alt=0.0,
          back=600.0, fwd=30.0, top=5, progress=None, cancel=None, pitch=0.0):
    """tracks — список Track; line = ((x0,y0),(x1,y1)) пиксели; heading — азимут камеры или None (подбирается);
    head = (x, y) пиксель, где виден сам самолёт (или None). Возвращает список гипотез по возрастанию ошибки:
    {'name','lat','lon','err_deg','heading','track':[(lat,lon,alt)…],'mode','dist_km'} (err_deg — средняя угловая ошибка)."""
    from .contrail import pix_to_azel
    progress = progress or (lambda m, f=None: None)
    lat0, lon0 = center
    R = radius_km * 1000.0
    step = max(400.0, R / (35.0 if heading is not None else 14.0))
    g = np.arange(-R, R + 1e-6, step)
    gx, gy = np.meshgrid(g, g)
    m = gx * gx + gy * gy <= R * R
    cx, cy = gx[m][:, None], gy[m][:, None]                    # камеры (C, 1)
    lx, ly = _line_points(line)
    a0, e0 = pix_to_azel(lx, ly, W, H, f_px, 0.0, pitch)               # направления линии при азимуте камеры 0
    heads = [heading] if heading is not None else list(np.arange(0.0, 360.0, 10.0))
    ts = np.arange(t_photo - back, t_photo + fwd + 1e-6, 6.0 if heading is not None else 10.0)
    cand = []
    near = [tr for tr in tracks if tr.covers(t_photo - back, t_photo + fwd)]
    if not near:
        raise RuntimeError("Нет ни одного трека, который покрывает время съёмки. Проверьте время и часовой пояс "
                           "(фото сделано в " + datetime.fromtimestamp(t_photo, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") + ").")
    # заранее отбрасываем рейсы, которые не проходят рядом с областью
    keep = []
    for tr in near:
        la, lo, al = tr.at(ts)
        x, y = _enu(la, lo, lat0, lon0)
        d = np.hypot(x, y).min()
        if d < R + 250000:
            keep.append((d, tr))
    keep.sort(key=lambda z: z[0])
    keep = [k[1] for k in keep[:40 if heading is None else 80]]
    for ti, tr in enumerate(keep):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        progress(f"Сравниваю рейс {ti + 1} из {len(keep)}: {tr.name}", 0.1 + 0.8 * ti / len(keep))
        la, lo, al = tr.at(ts)
        px, py = _enu(la, lo, lat0, lon0)
        az, el, D = _azel_from(cx, cy, cam_alt, px[None, :], py[None, :], al[None, :])   # (C, S)
        up = el > 2.0
        if up.sum() < 6:
            continue
        for h in heads:
            la_az = (a0 + h) % 360.0
            # расстояния от точек линии до ломаной трека на небе
            best_err = np.full(len(cx), np.inf)
            tx, ty = _sphere_xy(az, el, h)                           # (C, S)
            lxx, lyy = _sphere_xy(la_az, e0, h)                      # (L,)
            dd = np.sqrt((lxx[None, :, None] - tx[:, None, :]) ** 2 + (lyy[None, :, None] - ty[:, None, :]) ** 2)
            dd = np.where(up[:, None, :], dd, 90.0)                  # точки под горизонтом не считаются
            best_err = dd.min(axis=2).mean(axis=1)                   # средняя угловая ошибка по линии, градусы
            for ci in np.argsort(best_err)[:3]:
                if np.isfinite(best_err[ci]):
                    cand.append((float(best_err[ci]), ti, int(ci), float(h)))
    cand.sort(key=lambda c: c[0])
    out, used = [], []
    cam_x, cam_y = cx[:, 0], cy[:, 0]
    for err, ti, ci, h in cand:
        key = (ti, round(cam_x[ci] / 3000), round(cam_y[ci] / 3000))
        if key in used:
            continue
        used.append(key)
        tr = keep[ti]
        cla, clo = _ll(cam_x[ci], cam_y[ci], lat0, lon0)
        la, lo, al = tr.at(ts)
        px, py = _enu(la, lo, lat0, lon0)
        d = np.hypot(px - cam_x[ci], py - cam_y[ci])
        sel = d < 250000
        out.append({"name": tr.name, "lat": float(cla), "lon": float(clo), "err_deg": round(err, 2), "heading": round(h % 360, 1),
                    "track": [(float(a), float(b), float(c)) for a, b, c in zip(la[sel][::3], lo[sel][::3], al[sel][::3], strict=False)],
                    "mode": "по линии следа", "dist_km": round(float(d.min()) / 1000, 1)})
        if len(out) >= top * 3:
            break
    # самолёт виден на фото: точное место для каждого рейса, если направление известно
    if head is not None and heading is not None:
        ha, he = pix_to_azel(head[0], head[1], W, H, f_px, heading, pitch)
        ha, he = float(ha), float(he)
        if he > 3.0:
            for tr in keep:
                la, lo, al = tr.at([t_photo])
                px, py = _enu(la, lo, lat0, lon0)
                Dd = (al[0] - cam_alt) / math.tan(math.radians(he))
                for _ in range(3):
                    Dd = (al[0] - cam_alt - Dd * Dd / (2 * R_EARTH)) / math.tan(math.radians(he))
                x = px[0] - Dd * math.sin(math.radians(ha))
                y = py[0] - Dd * math.cos(math.radians(ha))
                if math.hypot(x, y) > R * 1.5:
                    continue
                cla, clo = _ll(x, y, lat0, lon0)
                la2, lo2, al2 = tr.at(ts)
                px2, py2 = _enu(la2, lo2, lat0, lon0)
                az2, el2, _ = _azel_from(np.array([[x]]), np.array([[y]]), cam_alt, px2[None, :], py2[None, :], al2[None, :])
                tx, ty = _sphere_xy(az2, el2, heading)
                lxx, lyy = _sphere_xy((a0 + heading) % 360.0, e0, heading)
                dd = np.sqrt((lxx[None, :, None] - tx[:, None, :]) ** 2 + (lyy[None, :, None] - ty[:, None, :]) ** 2)
                err = float(np.where((el2 > 2.0)[:, None, :], dd, 90.0).min(axis=2).mean())
                out.append({"name": tr.name, "lat": float(cla), "lon": float(clo), "err_deg": round(err, 2),
                            "heading": round(heading % 360, 1),
                            "track": [(float(a), float(b), float(c)) for a, b, c in zip(la2[::3], lo2[::3], al2[::3], strict=False)],
                            "mode": "по самолёту на фото", "dist_km": round(abs(Dd) / 1000, 1)})
    good = {r["name"] for r in out if r["mode"].startswith("по самолёту") and r["err_deg"] < 2.0}
    out = [r for r in out if r["name"] not in good or r["mode"].startswith("по самолёту")]   # точка по самолёту точнее полосы
    out.sort(key=lambda r: r["err_deg"])
    # по одному лучшему на рейс и по месту
    res, seen = [], []
    for r in out:
        if all(math.hypot((r["lat"] - s[0]) * R_LAT, (r["lon"] - s[1]) * 111320 * math.cos(math.radians(lat0))) > 2500 or r["name"] != s[2]
               for s in seen):
            seen.append((r["lat"], r["lon"], r["name"]))
            res.append(r)
        if len(res) >= top:
            break
    progress("Готово", 1.0)
    return res


# ------------------------------------------------------------------ кварталы ----
def places_along(track, gaz=None, n=6, near=(None, None), max_km=80.0):
    """Над какими местами шёл трек: n точек вдоль участка трека ближе max_km к точке съёмки.
    Возвращает [{'lat','lon','alt','city','km'}] (город из офлайн-справочника)."""
    if not track:
        return []
    pts = track
    if near[0] is not None:
        pts = [p for p in track if math.hypot((p[0] - near[0]) * R_LAT, (p[1] - near[1]) * 111320 * math.cos(math.radians(near[0]))) / 1000 <= max_km] or track
    idx = np.linspace(0, len(pts) - 1, min(n, len(pts))).astype(int)
    out = []
    for i in idx:
        la, lo, al = pts[i]
        rec = {"lat": la, "lon": lo, "alt": al, "city": "", "km": None}
        if gaz is not None:
            try:
                c = gaz.nearest(la, lo)
                rec["city"], rec["km"] = c["name"], c.get("km")
            except Exception:  # noqa: BLE001
                pass
        out.append(rec)
    return out


def quarters(places, say=None):
    """Дописывает к местам район или квартал по Nominatim (бесплатно, не чаще раза в секунду). Ошибки сети не мешают."""
    import requests
    say = say or (lambda m, f=None: None)
    for i, p in enumerate(places):
        say(f"Название района {i + 1} из {len(places)}…", None)
        try:
            r = requests.get("https://nominatim.openstreetmap.org/reverse",
                             params={"lat": p["lat"], "lon": p["lon"], "zoom": 14, "format": "jsonv2", "accept-language": "ru"},
                             headers={"User-Agent": "GRASINT/1.0 (personal research tool)"}, timeout=12)
            a = r.json().get("address", {}) if r.ok else {}
            p["quarter"] = ", ".join(x for x in (a.get("suburb") or a.get("neighbourhood") or a.get("city_district"),
                                                  a.get("city") or a.get("town") or a.get("village")) if x)
        except Exception:  # noqa: BLE001
            p["quarter"] = ""
        time.sleep(1.1)
    return places

