"""Дорога и железная дорога: кандидаты из OpenStreetMap по признакам вокруг точки."""
import math

from . import logbus, overpass

log = logbus.get("infra")

ROAD_PRESETS = {
    "Любая дорога": '["highway"]',
    "Шоссе": '["highway"~"^(motorway|trunk|primary)$"]',
    "Улицы": '["highway"~"^(secondary|tertiary|residential|unclassified|living_street)$"]',
    "Грунтовые": '["highway"]["surface"~"unpaved|gravel|dirt|ground|compacted"]',
    "Мосты": '["highway"]["bridge"]',
    "Кольца": '["highway"]["junction"="roundabout"]',
}
RAIL_PRESETS = {
    "Все ж/д пути": '["railway"~"^(rail|light_rail|subway|tram|narrow_gauge)$"]',
    "Станции": '["railway"~"^(station|halt)$"]',
    "Переезды": '["railway"="level_crossing"]',
    "Мосты": '["railway"="rail"]["bridge"]',
    "Электрифицированные": '["railway"="rail"]["electrified"~"yes|contact_line|rail"]',
}


def _dist_km(lat, lon, lat0, lon0):
    p1, p2 = math.radians(lat), math.radians(lat0)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon0 - lon) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def _parse(elements, lat, lon):
    out = []
    for el in elements:
        tags = el.get("tags") or {}
        if el.get("type") == "node":
            la, lo = el.get("lat"), el.get("lon")
        else:
            c = el.get("center") or {}
            la, lo = c.get("lat"), c.get("lon")
        if la is None or lo is None:
            continue
        name = tags.get("name") or tags.get("ref") or tags.get("highway") or tags.get("railway") or "без названия"
        out.append({"id": f"{el.get('type')}/{el.get('id')}", "name": name, "lat": float(la), "lon": float(lo),
                    "tags": tags, "dist_km": round(_dist_km(float(la), float(lo), lat, lon), 1)})
    out.sort(key=lambda x: x["dist_km"])
    return out


def roads(lat, lon, radius_km=5, preset="Любая дорога", url="https://overpass-api.de/api/interpreter", cancel=None):
    sel = ROAD_PRESETS.get(preset, ROAD_PRESETS["Любая дорога"])
    q = (f'[out:json][timeout:60];way(around:{int(radius_km * 1000)},{lat:.6f},{lon:.6f}){sel};'
         "out center tags 120;")
    log.info("дорога: %s, радиус %s км", preset, radius_km)
    return _parse(overpass.fetch(q, url, timeout=70, cancel=cancel), lat, lon)


def rail(lat, lon, radius_km=10, preset="Все ж/д пути", url="https://overpass-api.de/api/interpreter", cancel=None):
    sel = RAIL_PRESETS.get(preset, RAIL_PRESETS["Все ж/д пути"])
    q = (f'[out:json][timeout:70];('
         f"way(around:{int(radius_km * 1000)},{lat:.6f},{lon:.6f}){sel};"
         f"node(around:{int(radius_km * 1000)},{lat:.6f},{lon:.6f}){sel};"
         ");out center tags 160;")
    log.info("жд: %s, радиус %s км", preset, radius_km)
    return _parse(overpass.fetch(q, url, timeout=80, cancel=cancel), lat, lon)
