"""Локальный кэш OSM: один раз скачали район — дальше ищем кафе, магазины,
улицы и ТЦ без сети и без Overpass.

База: ~/.cache/GRASINT/osm/cache.sqlite (SQLite, WAL).
Скачивание идёт плитками через core.overpass.fetch_area, поэтому большой
город не валит сервер и не вешает приложение.
"""
from __future__ import annotations

import difflib
import math
import re
import sqlite3
import time
from pathlib import Path

from . import logbus, overpass

log = logbus.get("osm.cache")

DB = Path.home() / ".cache" / "GRASINT" / "osm" / "cache.sqlite"
DEFAULT_URL = "https://overpass-api.de/api/interpreter"
_AREA_TTL = 90 * 24 * 3600

SCHEMA = """
CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY,
    osm_id TEXT,
    name TEXT NOT NULL,
    kind TEXT,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    street TEXT,
    house TEXT,
    city TEXT,
    region TEXT,
    updated REAL
);
CREATE INDEX IF NOT EXISTS places_name ON places(name);
CREATE INDEX IF NOT EXISTS places_geo ON places(lat, lon);
CREATE TABLE IF NOT EXISTS areas (
    key TEXT PRIMARY KEY,
    lat REAL, lon REAL, radius_km REAL,
    city TEXT, region TEXT, fetched REAL, count INTEGER
);
"""

TAGS = ("amenity", "shop", "tourism", "leisure", "office", "healthcare")
KINDS = {
    "amenity": "^(cafe|restaurant|fast_food|bar|pub|food_court|marketplace|pharmacy|bank|"
               "fuel|hospital|clinic|school|university|college|cinema|theatre|hotel|"
               "townhall|police|post_office|bus_station)$",
    "shop": "^(mall|department_store|supermarket|convenience|clothes|shoes|electronics|"
            "bakery|butcher|greengrocer|hardware|furniture|sports|books|gift|jewelry|"
            "mobile_phone|optician|chemist|travel_agency|car|car_repair|doityourself)$",
    "tourism": "^(museum|attraction|viewpoint|gallery|hotel|guest_house|hostel)$",
    "leisure": "^(park|garden|sports_centre|stadium|fitness_centre)$",
    "office": "^(government|company|estate_agent)$",
    "healthcare": "^(hospital|clinic|dentist|pharmacy)$",
}
STREET_TAGS = ("highway", "place")


def _conn() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=20)
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    return c


def _norm(text: str) -> str:
    s = str(text or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w\s\-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def similarity(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


def distance_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2 +
         math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371000 * 2 * math.asin(math.sqrt(a))


# ------------------------------------------------------------------ запись
def _area_key(lat: float, lon: float, radius_km: float) -> str:
    return f"{round(float(lat), 2)}:{round(float(lon), 2)}:{round(float(radius_km), 1)}"


def _upsert(c, hits, city, region, now):
    for h in hits:
        osm_id = str(h.get("osm_id") or "")
        row = (osm_id, h.get("name") or "", h.get("kind") or "",
               float(h["lat"]), float(h["lon"]), h.get("street") or "",
               h.get("house") or "", city or "", region or "", now)
        found = None
        if osm_id:
            found = c.execute("SELECT id FROM places WHERE osm_id=?", (osm_id,)).fetchone()
        if not found:
            found = c.execute(
                "SELECT id FROM places WHERE name=? AND abs(lat-?)<0.0002 AND abs(lon-?)<0.0002",
                (row[1], row[3], row[4])).fetchone()
        if found:
            c.execute("UPDATE places SET name=?,kind=?,lat=?,lon=?,street=?,house=?,city=?,"
                      "region=?,updated=?,osm_id=? WHERE id=?",
                      (row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[8],
                       row[9], row[0], found[0]))
        else:
            c.execute("INSERT INTO places(osm_id,name,kind,lat,lon,street,house,city,region,updated)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?)", row)


def save_area(lat, lon, radius_km, city, region, hits) -> int:
    now = time.time()
    c = _conn()
    try:
        _upsert(c, hits, city, region, now)
        c.execute("INSERT OR REPLACE INTO areas(key,lat,lon,radius_km,city,region,fetched,count)"
                  " VALUES(?,?,?,?,?,?,?,?)",
                  (_area_key(lat, lon, radius_km), float(lat), float(lon), float(radius_km),
                   city or "", region or "", now, len(hits)))
        c.commit()
    finally:
        c.close()
    log.info("кэш OSM: %s, объектов %d", city or f"{lat:.3f},{lon:.3f}", len(hits))
    return len(hits)


def store(hits, city="", region="") -> int:
    """Добавить найденные объекты, не помечая район скачанным целиком."""
    if not hits:
        return 0
    c = _conn()
    try:
        _upsert(c, hits, city, region, time.time())
        c.commit()
    finally:
        c.close()
    return len(hits)


# ------------------------------------------------------------- покрытие
def covered(lat, lon, radius_km: float) -> bool:
    """Есть ли скачанный район, покрывающий хотя бы 80% запрошенного радиуса."""
    try:
        c = _conn()
    except sqlite3.Error:
        return False
    try:
        rows = c.execute("SELECT lat,lon,radius_km,fetched FROM areas").fetchall()
    except sqlite3.Error:
        return False
    finally:
        c.close()
    need = float(radius_km) * 1000
    for alat, alon, ar, fetched in rows:
        if fetched and time.time() - float(fetched) > _AREA_TTL:
            continue
        if distance_m(lat, lon, alat, alon) + need <= float(ar) * 1000 * 1.05:
            return True
    return False


def stats() -> dict:
    try:
        c = _conn()
        n = c.execute("SELECT count(*) FROM places").fetchone()[0]
        a = c.execute("SELECT count(*), sum(radius_km) FROM areas").fetchone()
        c.close()
        return {"places": int(n or 0), "areas": int(a[0] or 0),
                "radius_km": round(float(a[1] or 0), 1), "db": str(DB),
                "size_mb": round(DB.stat().st_size / 1048576, 2) if DB.exists() else 0.0}
    except sqlite3.Error as e:
        return {"places": 0, "areas": 0, "radius_km": 0.0, "db": str(DB), "size_mb": 0.0,
                "error": str(e)}


# ------------------------------------------------------------------ поиск
def search(name: str, center, radius_km: float = 25.0, limit: int = 6) -> list[dict]:
    """Ищет по названию в локальной базе. Пусто — значит в кэше нет."""
    try:
        lat0, lon0 = float(center[0]), float(center[1])
        c = _conn()
        dlat = float(radius_km) / 111.0
        dlon = float(radius_km) / max(1e-6, 111.0 * math.cos(math.radians(lat0)))
        rows = c.execute(
            "SELECT name,kind,lat,lon,street,house,city FROM places "
            "WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
            (lat0 - dlat, lat0 + dlat, lon0 - dlon, lon0 + dlon)).fetchall()
        c.close()
    except (sqlite3.Error, TypeError, ValueError) as e:
        log.warning("кэш OSM не прочитан: %s", e)
        return []
    out = []
    for nm, kind, lat, lon, street, house, city in rows:
        score = similarity(name, nm)
        if score < 0.55:
            continue
        out.append({
            "name": nm, "score": round(score, 3), "lat": float(lat), "lon": float(lon),
            "street": street or "", "house": house or "",
            "address": ", ".join(x for x in (street, house) if x),
            "kind": kind or "", "city": city or "",
            "dist_m": round(distance_m(lat0, lon0, float(lat), float(lon))),
            "source": "cache",
        })
    out.sort(key=lambda x: (-x["score"], x["dist_m"]))
    return out[:limit]


# ------------------------------------------------------------- скачивание
def _make_query(center, radius_m):
    def build(area, timeout):
        sel = area if area else f"(around:{int(radius_m)},{center[0]:.6f},{center[1]:.6f})"
        parts = [f'nwr["{k}"~"{rx}"]["name"]{sel};' for k, rx in KINDS.items()]
        parts.append('nwr["highway"~"^(bus_stop|tram_stop|pedestrian|primary|secondary)$"]["name"]'
                     + sel + ";")
        body = "\n".join("  " + p for p in parts)
        return f"[out:json][timeout:{int(timeout)}];\n(\n{body}\n);\nout center tags 500;"
    return build


def _parse(elements, center, city, region) -> list[dict]:
    out = []
    for el in elements or []:
        tags = el.get("tags") or {}
        name = tags.get("name") or tags.get("name:ru") or ""
        if not name:
            continue
        lat = el.get("lat") or (el.get("center") or {}).get("lat")
        lon = el.get("lon") or (el.get("center") or {}).get("lon")
        if lat is None or lon is None:
            continue
        kind = ""
        for k in TAGS:
            if tags.get(k):
                kind = f"{k}={tags[k]}"
                break
        if not kind:
            kind = "highway=" + (tags.get("highway") or "object")
        out.append({
            "osm_id": f'{el.get("type") or ""}/{el.get("id") or ""}',
            "name": name, "kind": kind, "lat": float(lat), "lon": float(lon),
            "street": tags.get("addr:street") or "", "house": tags.get("addr:housenumber") or "",
            "city": city or "", "region": region or "",
        })
    return out


def download(lat, lon, radius_km=25.0, city="", region="", progress=None,
             cancel=None, budget_s=180, url=DEFAULT_URL) -> dict:
    """Скачивает POI района в кэш. Возвращает статистику."""
    say = progress or (lambda m, f=None: None)
    center = (float(lat), float(lon))
    say(f"OSM: качаю район {city or ''} ({radius_km:.0f} км)", 0.05)
    try:
        els, capped, missed = overpass.fetch_area(
            _make_query(center, int(radius_km * 1000)), center[0], center[1],
            int(radius_km * 1000), url, say=lambda m: say("OSM: " + str(m)[:80]),
            cap=12000, cancel=cancel, budget_s=budget_s, whole=radius_km <= 10)
    except overpass.Cancelled:
        return {"ok": False, "error": "остановлено", "count": 0}
    except overpass.OverpassError as e:
        return {"ok": False, "error": str(e), "count": 0}
    hits = _parse(els, center, city, region)
    n = save_area(center[0], center[1], radius_km, city, region, hits)
    return {"ok": True, "count": n, "capped": capped, "missed": missed,
            "radius_km": radius_km, "city": city, "partial": bool(missed)}
