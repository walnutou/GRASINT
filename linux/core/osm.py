"""Шаг 2: карта. Ссылки на OSM / Overpass Turbo / панорамы и запросы к Overpass API."""
import math
import re
from urllib.parse import quote


from . import logbus, osm_tools, overpass

log = logbus.get("osm")

PRESETS = {
    "Все названные улицы": ['way["highway"]["name"]'],
    "Перекрёстки со светофором": ['node["highway"="traffic_signals"]'],
    "Кольцевые развязки": ['way["junction"="roundabout"]'],
    "Мосты и эстакады": ['way["bridge"]["highway"]'],
    "Ж/д переезды": ['node["railway"="level_crossing"]'],
    "Заправки": ['nwr["amenity"="fuel"]'],
    "Автобусные остановки": ['node["highway"="bus_stop"]'],
    "Кафе, бары, магазины": ['nwr["amenity"~"cafe|restaurant|bar|pub"]', 'nwr["shop"]'],
}


# Структурные шаблоны: ищут не «объекты с названием», а устройство места. Что вписать в поле «Название» — во втором элементе.
STRUCT = {
    "Маршрут транспорта по номеру": ("route", "номер маршрута, например 79 (автобус, маршрутка, троллейбус, трамвай)"),
    "Мосты через реку (название)": ("bridges", "название реки, например Зея"),
    "Пересечение ж/д и ЛЭП": ("rail_power", ""),
    "Пересечение реки и ЛЭП": ("river_power", ""),
    "Крупные склады и заводы": ("big", "площадь от, м² (по умолчанию 1500)"),
}
ALL_PRESETS = list(PRESETS) + list(STRUCT)


def is_struct(preset: str) -> bool:
    return preset in STRUCT


def struct_query(preset, text, lat, lon, radius):
    """Запрос структурного шаблона — для «Открыть в Overpass Turbo» (в окне программы он идёт несколькими шагами)."""
    mode = STRUCT[preset][0]
    bb = osm_tools.bbox_around(lat, lon, radius)
    if mode == "route":
        return osm_tools.route_query(text or "1", bb)
    if mode == "bridges":
        return osm_tools.bridges_query(text or "река", bb)
    if mode in ("rail_power", "river_power"):
        a, b = _LINES[mode]
        return osm_tools.intersections_query(a, b, bb)
    return osm_tools.buildings_query(bb)


_LINES = {"rail_power": ('["railway"="rail"]', '["power"="line"]'),
          "river_power": ('["waterway"="river"]', '["power"="line"]')}


def run_struct(preset, text, lat, lon, radius, url, cancel=None):
    """Выполняет структурный шаблон; результат — тот же список словарей, что у run_overpass."""
    mode = STRUCT[preset][0]
    text = (text or "").strip()
    if mode == "route":
        return osm_tools.route_streets(text, lat, lon, radius, url, cancel)
    if mode == "bridges":
        return osm_tools.river_crossings(text, lat, lon, radius, url, cancel)
    if mode in ("rail_power", "river_power"):
        a, b = _LINES[mode]
        return osm_tools.crossings_of_lines(a, b, lat, lon, radius, url, cancel, bend_min=0)
    try:
        min_area = float(text.replace(",", ".")) if text else 1500.0
    except ValueError:
        raise ValueError("В поле «Название» — только число: минимальная площадь здания в м², например 2000") from None
    return osm_tools.big_buildings(lat, lon, radius, url, min_area=min_area, cancel=cancel)


def osm_url(lat, lon, zoom=17):
    return f"https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}#map={zoom}/{lat:.6f}/{lon:.6f}"


def gmaps_url(lat, lon):
    return f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}"


def streetview_url(lat, lon):
    return f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat:.6f},{lon:.6f}"


def mapillary_url(lat, lon, zoom=17):
    return f"https://www.mapillary.com/app/?lat={lat:.6f}&lng={lon:.6f}&z={zoom}"


def mapillary_photo_url(pid):
    return f"https://www.mapillary.com/app/?pKey={pid}&focus=photo"


def suncalc_url(lat, lon, dt):
    return f"https://www.suncalc.org/#/{lat:.5f},{lon:.5f},17/{dt:%Y.%m.%d}/{dt:%H:%M}/1/3"


def overpass_turbo_url(query, lat, lon, zoom=16):
    return f"https://overpass-turbo.eu/?Q={quote(query)}&C={lat:.5f};{lon:.5f};{zoom}&R"


def _ql_regex(text: str) -> str:
    rx = re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", text.strip())
    return overpass.qstr(rx)


def build_query(lat, lon, radius=500, name="", preset="") -> str:
    around = f"(around:{int(radius)},{lat:.6f},{lon:.6f})"
    if name.strip():
        rx = _ql_regex(name)
        sels = [f'nwr["name"~"{rx}",i]', f'nwr["addr:street"~"{rx}",i]', f'nwr["name:en"~"{rx}",i]']
    else:
        sels = PRESETS.get(preset) or PRESETS["Все названные улицы"]
    body = "\n".join(f"  {s}{around};" for s in sels)
    return f"[out:json][timeout:30];\n(\n{body}\n);\nout center tags 80;"


def distance_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(a))


def run_overpass(query: str, center, url="https://overpass-api.de/api/interpreter", timeout=45):
    log.info("запрос к Overpass: %s", url)
    log.debug("запрос:\n%s", query)
    elements = overpass.fetch(query, url, timeout=timeout)  # повторы и запасные серверы
    log.info("Overpass вернул объектов: %d", len(elements))
    out, seen = [], set()
    for el in elements:
        lat = el.get("lat") or (el.get("center") or {}).get("lat")
        lon = el.get("lon") or (el.get("center") or {}).get("lon")
        if lat is None or lon is None:
            continue
        tags = el.get("tags", {})
        label = tags.get("name") or tags.get("addr:street") or tags.get("ref") or \
            tags.get("highway") or tags.get("amenity") or tags.get("shop") or el.get("type", "объект")
        kind = tags.get("highway") or tags.get("amenity") or tags.get("shop") or tags.get("railway") or el.get("type", "")
        key = (label, round(lat, 4), round(lon, 4))
        if key in seen:
            continue
        seen.add(key)
        out.append({"label": label, "kind": kind, "lat": lat, "lon": lon,
                    "dist_m": round(distance_m(center[0], center[1], lat, lon))})
    out.sort(key=lambda x: x["dist_m"])
    return out


def search_text(tokens, lat, lon, radius=5000, url="https://overpass-api.de/api/interpreter", delay=1.5,
                per_token=8, on_progress=None):
    """Ищет слова с фото среди названий улиц и объектов OSM вокруг точки.
    Запросы идут по одному с паузой — так требует публичный Overpass."""
    import time

    hits = []
    for i, tok in enumerate(tokens):
        if on_progress:
            on_progress(f"Ищу в OSM «{tok}» ({i + 1}/{len(tokens)})")
        try:
            res = run_overpass(build_query(lat, lon, radius, name=tok), (lat, lon), url)
        except Exception as e:  # noqa: BLE001
            log.warning("Overpass: поиск «%s» не удался: %s", tok, e)
            continue
        for r in res[:per_token]:
            hits.append({**r, "token": tok})
        if i < len(tokens) - 1:
            time.sleep(delay)
    hits.sort(key=lambda h: (-len(h["token"]), h["dist_m"]))
    log.info("поиск по надписям: слов %d, совпадений %d", len(tokens), len(hits))
    return hits
