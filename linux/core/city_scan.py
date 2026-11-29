"""Скан города целиком: границы из Nominatim, дороги/ЖД из Overpass, кандидаты по всей площади.

Сначала пробуем один запрос по административной области (быстро и без дыр).
Если область не найдена или запрос слишком тяжёлый — раскладываем город на плитки ~1 км.
"""
from __future__ import annotations

import math

import requests

from . import geom_match, logbus, nominatim, overpass

log = logbus.get("city_scan")
NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"
UA = {"User-Agent": "GRASINT/1.0 (personal research tool)"}


def city_boundary(name: str):
    """Границы города: geojson, bbox, area_id для Overpass."""
    name = (name or "").strip()
    if not name:
        return None
    nominatim.throttle()
    try:
        r = requests.get(NOMINATIM_SEARCH, params={
            "q": name, "format": "jsonv2", "limit": 1, "polygon_geojson": 1,
            "addressdetails": 1, "accept-language": "ru,en",
        }, headers=UA, timeout=25)
        r.raise_for_status()
        data = r.json()
    except requests.RequestException as e:
        log.warning("Nominatim: %s", e)
        return None
    if not data:
        return None
    d = data[0]
    bb = d.get("boundingbox") or []
    try:
        bbox = [float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])]  # south, north, west, east
    except (IndexError, ValueError, TypeError):
        return None
    osm_type, osm_id = d.get("osm_type"), d.get("osm_id")
    area_id = None
    if osm_type == "relation" and osm_id:
        area_id = 3600000000 + int(osm_id)
    elif osm_type == "way" and osm_id:
        area_id = 2400000000 + int(osm_id)
    return {
        "name": d.get("display_name") or name,
        "lat": float(d.get("lat") or (bbox[0] + bbox[1]) / 2),
        "lon": float(d.get("lon") or (bbox[2] + bbox[3]) / 2),
        "bbox": bbox,
        "geojson": d.get("geojson") or {},
        "area_id": area_id,
        "osm": f"{osm_type}/{osm_id}" if osm_type and osm_id else "",
    }


def _inside(lat, lon, geom):
    """Точка внутри Polygon/MultiPolygon (ray casting)."""
    if not geom:
        return True
    typ = geom.get("type")
    if typ == "Polygon":
        polys = [geom.get("coordinates") or []]
    elif typ == "MultiPolygon":
        polys = geom.get("coordinates") or []
    else:
        return True
    for poly in polys:
        if not poly:
            continue
        ring = poly[0]
        inside = False
        j = len(ring) - 1
        for i in range(len(ring)):
            yi, xi = ring[i][1], ring[i][0]
            yj, xj = ring[j][1], ring[j][0]
            if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / (yj - yi + 1e-12) + xi):
                inside = not inside
            j = i
        if inside:
            return True
    return False


def tiles(info, step_km=1.0, max_tiles=240):
    """Плитки ~1 км, змейкой: юг → север, чётные ряды слева направо."""
    if not info:
        return []
    s, n, w, e = info["bbox"]
    lat0 = (s + n) / 2
    dlat = step_km / 111.32
    dlon = step_km / (111.32 * max(math.cos(math.radians(lat0)), 0.05))
    rows = max(1, int(math.ceil((n - s) / dlat)))
    cols = max(1, int(math.ceil((e - w) / dlon)))
    out = []
    for ri in range(rows):
        lat = s + (ri + 0.5) * dlat
        order = range(cols) if ri % 2 == 0 else range(cols - 1, -1, -1)
        for ci in order:
            lon = w + (ci + 0.5) * dlon
            if _inside(lat, lon, info.get("geojson")):
                out.append({"lat": lat, "lon": lon, "row": ri, "col": ci})
                if len(out) >= max_tiles:
                    return out
    return out


def _area_query(info, kind, limit, cancel=None):
    area_id = info.get("area_id")
    if not area_id:
        return None
    sel = ('["railway"~"^(rail|light_rail|subway|tram|narrow_gauge)$"]' if kind == "rail"
           else '["highway"]')
    q = (f"[out:json][timeout:180];area({int(area_id)})->.a;way(area.a){sel};"
         f"out geom tags {int(limit)};")
    try:
        return overpass.fetch(q, "https://overpass-api.de/api/interpreter", attempts=1,
                              timeout=210, cancel=cancel)
    except Exception as e:  # noqa: BLE001
        log.warning("город целиком: %s", str(e)[:160])
        return None


def _area_nodes(info, cancel=None):
    area_id = info.get("area_id")
    if not area_id:
        return []
    q = (f'[out:json][timeout:120];area({int(area_id)})->.a;'
         'node(area.a)["railway"~"^(signal|switch)$"];out body 1000;')
    try:
        els = overpass.fetch(q, "https://overpass-api.de/api/interpreter", attempts=1,
                             timeout=150, cancel=cancel)
    except Exception:  # noqa: BLE001
        return []
    return [{"lat": float(el["lat"]), "lon": float(el["lon"]),
             "type": (el.get("tags") or {}).get("railway", "")}
            for el in els if el.get("type") == "node" and el.get("lat") is not None]


def _nearest_road_m(r, roads):
    best = None
    la, lo = r["mid"]
    for p in roads:
        d = geom_match._hav_km(la, lo, p[0], p[1]) * 1000.0
        if best is None or d < best:
            best = d
    return None if best is None else round(best, 1)


def scan(city_name, kind="road", curve=None, surface=None, road_type=None,
         signals=None, switches=None, limit=15, max_ways=2500, near_road=False,
         on_progress=None, cancel=None, with_elevation=True):
    """Скан города. on_progress(текст, доля 0…1). cancel — threading.Event."""
    say = on_progress or (lambda m, f=None: None)
    info = city_boundary(city_name)
    if not info:
        return {"rows": [], "error": "город не найден", "city": None}
    say(f"Город: {info['name'].split(',')[0]} — запрашиваю дороги/пути…", 0.05)
    els = _area_query(info, kind, max_ways, cancel)
    rows = []
    if els:
        rows = geom_match.parse_ways(els, info["lat"], info["lon"], kind)
        say(f"Участков в городе: {len(rows)} — считаю совпадения…", 0.55)
        if kind == "rail":
            nodes = _area_nodes(info, cancel)
            for r in rows:
                r["signals"] = sum(1 for n in nodes if n["type"] == "signal"
                                   and geom_match._near_count(r, [n], 0.25))
                r["switches"] = sum(1 for n in nodes if n["type"] == "switch"
                                    and geom_match._near_count(r, [n], 0.25))
            if near_road:
                say("Ищу дороги рядом с путями…", 0.7)
                road_els = _area_query(info, "road", 1500, cancel)
                road_pts = []
                if road_els:
                    road_pts = [(x["mid"][0], x["mid"][1])
                                for x in geom_match.parse_ways(road_els, info["lat"], info["lon"], "road")]
                if road_pts:
                    for r in rows:
                        r["road_m"] = _nearest_road_m(r, road_pts)
    else:
        # запасной путь: плитки ~1 км
        ts = tiles(info, 1.0, max_tiles=160)
        say(f"Область не подошла — сканирую плитками: {len(ts)}…", 0.05)
        seen = set()
        for i, t in enumerate(ts):
            if cancel is not None and cancel.is_set():
                break
            try:
                part = geom_match.ways(t["lat"], t["lon"], 0.7, kind, limit=25, cancel=cancel)
            except Exception:  # noqa: BLE001
                part = []
            for r in part:
                if r["id"] not in seen:
                    seen.add(r["id"])
                    rows.append(r)
            say(f"Плитка {i + 1}/{len(ts)} · найдено {len(rows)}", 0.05 + 0.65 * (i + 1) / max(1, len(ts)))
    if not rows:
        return {"rows": [], "error": "в городе ничего не найдено", "city": info}
    rows = geom_match.score_rows(rows, curve, surface, road_type, signals, switches)
    rows = rows[:limit]
    if with_elevation:
        for r in rows[:5]:
            r["dem"] = geom_match.elevation.profile(r.get("coords") or [r["start"], r["mid"], r["end"]])
    say(f"Готово: {len(rows)} кандидатов", 1.0)
    return {"rows": rows, "error": "", "city": info}
