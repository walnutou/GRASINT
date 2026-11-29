"""Поиск похожих участков дороги/ЖД в OpenStreetMap по геометрии.

Сравнивает изгиб (прямая / плавный / резкий / серпантин), направление,
длину и уклон (тег incline) с тем, что видно на фото.
"""
from __future__ import annotations

import math

from . import elevation, overpass

CURVE_RU = {
    "straight": "прямая",
    "gentle_left": "плавно налево",
    "gentle_right": "плавно направо",
    "sharp_left": "резко налево",
    "sharp_right": "резко направо",
    "hairpin": "серпантин",
    "s_curve": "S-образная",
    "winding": "извилистая",
    "unknown": "не определено",
}


def _hav_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _bearing(a, b):
    dx = (b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    dy = b[0] - a[0]
    return math.degrees(math.atan2(dx, dy))


def _norm180(a):
    return (a + 180.0) % 360.0 - 180.0


def _midpoint(coords):
    if not coords:
        return None
    total = 0.0
    seg = []
    for a, b in zip(coords, coords[1:], strict=False):
        d = _hav_km(a[0], a[1], b[0], b[1])
        seg.append(d)
        total += d
    if total <= 0:
        return coords[len(coords) // 2]
    half = total / 2
    run = 0.0
    for (a, b), d in zip(zip(coords, coords[1:], strict=False), seg, strict=False):
        if run + d >= half:
            t = (half - run) / max(d, 1e-9)
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        run += d
    return coords[-1]


def polyline_metrics(coords, tags=None):
    tags = tags or {}
    coords = [(float(p[0]), float(p[1])) for p in coords if p]
    if len(coords) < 2:
        return None
    length = sum(_hav_km(a[0], a[1], b[0], b[1]) for a, b in zip(coords, coords[1:], strict=False))
    bearings = [_bearing(a, b) for a, b in zip(coords, coords[1:], strict=False)]
    turns = [_norm180(b - a) for a, b in zip(bearings, bearings[1:], strict=False)]
    abs_total = sum(abs(t) for t in turns)
    max_turn = max((abs(t) for t in turns), default=0.0)
    sign_changes = sum(1 for a, b in zip(turns, turns[1:], strict=False) if a * b < 0 and abs(a) > 4 and abs(b) > 4)
    turn = (bearings[-1] - bearings[0] + 180.0) % 360.0 - 180.0
    if max_turn < 6 and abs(turn) < 6:
        key = "straight"
    elif sign_changes >= 2 and max_turn >= 12:
        key = "s_curve"
    elif abs(turn) < 12 and max_turn >= 20:
        key = "winding"
    else:
        side = "left" if turn < 0 else "right"
        mag = abs(turn)
        key = "gentle_" + side if mag < 25 else "sharp_" + side if mag < 70 else "hairpin"
    mid = _midpoint(coords)
    incline = str(tags.get("incline") or "").strip()
    return {
        "length_km": round(length, 3),
        "turn_deg": round(turn, 1),
        "max_turn": round(max_turn, 1),
        "abs_turn": round(abs_total, 1),
        "curve": key,
        "curve_ru": CURVE_RU.get(key, key),
        "incline": incline,
        "mid": mid,
        "start": coords[0],
        "end": coords[-1],
    }


ROAD_SKIP = {"footway", "path", "cycleway", "pedestrian", "steps", "corridor", "bridleway"}
PAVED = {"asphalt", "concrete", "paved", "cobblestone", "concrete:plates", "paving_stones"}
UNPAVED = {"unpaved", "gravel", "dirt", "ground", "compacted", "sand", "fine_gravel", "pebblestone"}


def _surface_match(tags, surface):
    if not surface:
        return False
    s = str(tags.get("surface") or "").lower()
    hw = str(tags.get("highway") or "")
    if surface == "hard":
        return s in PAVED or (not s and hw in ("motorway", "trunk", "primary", "secondary",
                                               "tertiary", "residential", "unclassified",
                                               "living_street", "service"))
    if surface == "ground":
        return s in UNPAVED or hw == "track"
    return False


def _type_ru(tags, kind):
    if kind == "rail":
        rt = str(tags.get("railway") or "")
        return {"rail": "ЖД", "light_rail": "лёгкое метро", "subway": "метро",
                "tram": "трамвай", "narrow_gauge": "узкоколейка"}.get(rt, rt or "путь")
    hw = str(tags.get("highway") or "")
    if str(tags.get("bridge") or "") in ("yes", "viaduct"):
        return "мост"
    if str(tags.get("junction") or "") == "roundabout":
        return "кольцо"
    if hw in ("motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"):
        return "шоссе"
    if hw in ("secondary", "secondary_link", "tertiary", "tertiary_link",
              "residential", "unclassified", "living_street"):
        return "улица"
    if hw == "track":
        return "грунтовка"
    if hw in ("service", "road"):
        return "проезд"
    return hw or "дорога"


def _chunks(coords, max_km=0.35):
    """Режем длинный way на куски ~350 м, чтобы изгиб был локальным."""
    if len(coords) < 2:
        return []
    out, cur = [], [coords[0]]
    run = 0.0
    for a, b in zip(coords, coords[1:], strict=False):
        d = _hav_km(a[0], a[1], b[0], b[1])
        if run + d > max_km and len(cur) >= 2:
            out.append(cur)
            cur = [a]
            run = 0.0
        cur.append(b)
        run += d
    if len(cur) >= 2:
        out.append(cur)
    return out


def _query(lat, lon, radius_km, kind, limit):
    r = max(100, int(radius_km * 1000))
    if kind == "rail":
        sel = '["railway"~"^(rail|light_rail|subway|tram|narrow_gauge)$"]'
    else:
        sel = '["highway"]'
    return (f"[out:json][timeout:60];way(around:{r},{lat:.6f},{lon:.6f}){sel};"
            f"out geom tags {limit};")


def parse_ways(els, lat, lon, kind="road"):
    """Разобрать ответ Overpass с geometry на куски по ~350 м."""
    out = []
    for el in els:
        if el.get("type") != "way":
            continue
        tags = el.get("tags") or {}
        if kind == "road" and str(tags.get("highway") or "") in ROAD_SKIP:
            continue
        coords = [(g.get("lat"), g.get("lon")) for g in (el.get("geometry") or [])]
        coords = [c for c in coords if c[0] is not None and c[1] is not None]
        name = (tags.get("name") or tags.get("ref") or tags.get("highway")
                or tags.get("railway") or "без названия")
        for i, chunk in enumerate(_chunks(coords)):
            m = polyline_metrics(chunk, tags)
            if not m or not m["mid"]:
                continue
            m.update({
                "id": f"way/{el.get('id')}#{i}",
                "type_ru": _type_ru(tags, kind),
                "coords": chunk,
                "way_id": f"way/{el.get('id')}",
                "name": name,
                "tags": tags,
                "dist_km": round(_hav_km(lat, lon, m["mid"][0], m["mid"][1]), 2),
                "osm_url": f"https://www.openstreetmap.org/way/{el.get('id')}",
                "map_url": (f"https://www.openstreetmap.org/?mlat={m['mid'][0]:.6f}&mlon={m['mid'][1]:.6f}"
                            f"#map=16/{m['mid'][0]:.5f}/{m['mid'][1]:.5f}"),
            })
            out.append(m)
    return out


def ways(lat, lon, radius_km=5.0, kind="road", limit=40, url="https://overpass-api.de/api/interpreter", cancel=None):
    els = overpass.fetch(_query(lat, lon, radius_km, kind, limit), url, attempts=1, timeout=40, cancel=cancel)
    return parse_ways(els, lat, lon, kind)


def ways_in_area(area_id, lat, lon, kind="road", limit=2000, url="https://overpass-api.de/api/interpreter", cancel=None):
    """Все дороги/пути внутри административной области (город целиком)."""
    sel = ('["railway"~"^(rail|light_rail|subway|tram|narrow_gauge)$"]' if kind == "rail"
           else '["highway"]')
    q = (f"[out:json][timeout:180];area({int(area_id)})->.a;way(area.a){sel};"
         f"out geom tags {int(limit)};")
    els = overpass.fetch(q, url, attempts=1, timeout=210, cancel=cancel)
    return parse_ways(els, lat, lon, kind)


def rail_nodes(lat, lon, radius_km=5.0, url="https://overpass-api.de/api/interpreter", cancel=None):
    r = max(100, int(radius_km * 1000))
    q = (f'[out:json][timeout:40];node(around:{r},{lat:.6f},{lon:.6f})'
         '["railway"~"^(signal|switch|level_crossing|crossing)$"];out body 200;')
    try:
        els = overpass.fetch(q, url, attempts=1, timeout=35, cancel=cancel)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for el in els:
        if el.get("type") == "node" and el.get("lat") is not None:
            out.append({"lat": float(el["lat"]), "lon": float(el["lon"]),
                        "type": (el.get("tags") or {}).get("railway", ""),
                        "name": (el.get("tags") or {}).get("name", "")})
    return out


def _near_count(way, nodes, max_km=0.25):
    if not nodes:
        return 0
    pts = [way["start"], way["mid"], way["end"]]
    return sum(1 for n in nodes if min(_hav_km(n["lat"], n["lon"], p[0], p[1]) for p in pts if p) <= max_km)


def score_rows(rows, curve=None, surface=None, road_type=None, signals=None, switches=None):
    target_family = None
    if curve:
        if curve.startswith("gentle"):
            target_family = "gentle"
        elif curve.startswith("sharp"):
            target_family = "sharp"
        elif curve in ("straight", "hairpin", "s_curve", "winding"):
            target_family = curve
    for r in rows:
        score = 0.0
        why = []
        if curve:
            if r["curve"] == curve:
                score += 5
                why.append("изгиб")
            elif target_family and r["curve"].startswith(target_family):
                score += 3
                why.append("похожий изгиб")
            elif r["curve"] == "straight" and curve == "straight":
                score += 2
        if _surface_match(r["tags"], surface):
            score += 2
            why.append("покрытие")
        if road_type:
            tags = r["tags"]
            if road_type == "highway" and r["type_ru"] == "шоссе":
                score += 2
                why.append("шоссе")
            elif road_type == "street" and r["type_ru"] == "улица":
                score += 2
                why.append("улица")
            elif road_type == "unpaved" and (r["type_ru"] == "грунтовка" or _surface_match(tags, "ground")):
                score += 2
                why.append("грунтовка")
            elif road_type == "bridge" and str(tags.get("bridge") or "") in ("yes", "viaduct"):
                score += 2
                why.append("мост")
            elif road_type == "roundabout" and str(tags.get("junction") or "") == "roundabout":
                score += 2
                why.append("кольцо")
        if signals is not None and r.get("signals") is not None:
            if signals > 0 and r["signals"] > 0:
                score += 1
                why.append("светофоры")
            elif signals == 0 and r["signals"] == 0:
                score += 0.3
        if switches is not None and r.get("switches") is not None:
            if switches > 0 and r["switches"] > 0:
                score += 1
                why.append("стрелки")
            elif switches == 0 and r["switches"] == 0:
                score += 0.3
        if r.get("road_m") is not None:
            if r["road_m"] <= 0.05:
                score += 1.2
                why.append("дорога рядом")
            elif r["road_m"] <= 0.15:
                score += 0.5
                why.append("дорога недалеко")
        score -= min(3.0, r["dist_km"] * 0.3)
        if r.get("incline"):
            score += 0.2
        r["score"] = round(score, 2)
        r["why"] = why
    rows.sort(key=lambda r: (-r["score"], r["dist_km"]))
    return rows


def match(lat, lon, radius_km=5.0, kind="road", curve=None, limit=15, surface=None,
          road_type=None, signals=None, switches=None, with_elevation=False,
          url="https://overpass-api.de/api/interpreter", cancel=None):
    # геометрический поиск ограничен 1 км: дальше Overpass часто не тянет
    radius_km = min(float(radius_km), 1.0)
    rows = ways(lat, lon, radius_km, kind, limit=40, url=url, cancel=cancel)
    if kind == "rail":
        nodes = rail_nodes(lat, lon, radius_km, url=url, cancel=cancel)
        for r in rows:
            r["signals"] = sum(1 for n in nodes if n["type"] == "signal"
                               and _near_count(r, [n], 0.25))
            r["switches"] = sum(1 for n in nodes if n["type"] == "switch"
                                and _near_count(r, [n], 0.25))
    rows = score_rows(rows, curve, surface, road_type, signals, switches)
    rows = rows[:limit]
    if with_elevation:
        for r in rows[:5]:
            r["dem"] = elevation.profile(r.get("coords") or [r["start"], r["mid"], r["end"]])
    return rows
