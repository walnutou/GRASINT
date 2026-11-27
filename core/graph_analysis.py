"""Предположительное место по всему, что есть в графе.

Складывает независимые голоса: GPS/ручную точку, гипотезы GeoCLIP, совпадения
домов, похожие снимки Mapillary и объекты Overpass. Каждый голос взвешивается,
обратная геокодировка даёт страну/область/город, а проценты считаются от суммы
всех голосов. Ничего не скачивает — только локальный справочник городов.
"""
from __future__ import annotations

import math

from . import logbus
from .regions import RU_REGIONS

log = logbus.get("graph_analysis")

COUNTRY_RU = {
    "RU": "Россия", "KZ": "Казахстан", "BY": "Беларусь", "UA": "Украина", "UZ": "Узбекистан",
    "KG": "Кыргызстан", "TJ": "Таджикистан", "AM": "Армения", "AZ": "Азербайджан", "GE": "Грузия",
    "MD": "Молдова", "LV": "Латвия", "LT": "Литва", "EE": "Эстония", "PL": "Польша",
    "FI": "Финляндия", "DE": "Германия", "FR": "Франция", "IT": "Италия", "ES": "Испания",
    "PT": "Португалия", "NL": "Нидерланды", "BE": "Бельгия", "CH": "Швейцария", "AT": "Австрия",
    "CZ": "Чехия", "SK": "Словакия", "HU": "Венгрия", "RO": "Румыния", "BG": "Болгария",
    "RS": "Сербия", "HR": "Хорватия", "SI": "Словения", "GR": "Греция", "TR": "Турция",
    "US": "США", "GB": "Великобритания", "CN": "Китай", "JP": "Япония", "MN": "Монголия",
    "AE": "ОАЭ", "EG": "Египет", "TH": "Таиланд", "IN": "Индия", "IL": "Израиль",
}


def _dist_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(min(1.0, h)))


def _nearest_city(gaz, lat, lon):
    """Ближайший город, но район-«город» с малым населением уступает крупному рядом."""
    near = gaz.nearest(lat, lon)
    iso = near.get("iso")
    if not iso:
        return near
    best, best_d = near, None
    for c in (getattr(gaz, "cities", {}) or {}).get(iso, []):
        if (c.get("pop") or 0) < 300000:
            continue
        d = _dist_km(lat, lon, c["lat"], c["lon"])
        if d <= 25 and (best_d is None or d < best_d):
            best, best_d = c, d
    if best is not near:
        best = dict(best)
        best["km"] = round(_dist_km(lat, lon, best["lat"], best["lon"]), 1)
    return best


CITY_RU = {
    "Moscow": "Москва", "Saint Petersburg": "Санкт-Петербург", "Novosibirsk": "Новосибирск",
    "Yekaterinburg": "Екатеринбург", "Kazan": "Казань", "Nizhny Novgorod": "Нижний Новгород",
    "Chelyabinsk": "Челябинск", "Omsk": "Омск", "Samara": "Самара",
    "Rostov-na-Donu": "Ростов-на-Дону", "Ufa": "Уфа", "Krasnoyarsk": "Красноярск",
    "Voronezh": "Воронеж", "Perm": "Пермь", "Volgograd": "Волгоград", "Krasnodar": "Краснодар",
    "Saratov": "Саратов", "Tyumen": "Тюмень", "Almaty": "Алматы", "Astana": "Астана",
    "Minsk": "Минск", "Kyiv": "Киев", "Kharkiv": "Харьков", "Odesa": "Одесса",
}


def _country(iso, gaz):
    return COUNTRY_RU.get(iso) or ((getattr(gaz, "countries", {}) or {}).get(iso) or iso)


def _region(near):
    iso = str(near.get("iso") or "")
    if iso == "RU":
        return str(RU_REGIONS.get(str(near.get("admin1") or ""), near.get("name") or "—"))
    return str(near.get("name") or near.get("admin1") or "—")


def _add(points, lat, lon, weight, source):
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return
    if weight <= 0:
        return
    points.append((lat, lon, float(weight), source))


def analyze(*, point=None, clip_places=None, describe_rows=None, mapillary=None,
            street_rows=None, gaz=None, limit=8):
    """Список стран → областей → городов, от лучшего к худшему."""
    if gaz is None:
        return []
    points = []
    if point and point.get("lat") is not None:
        _add(points, point["lat"], point["lon"], 6.0,
             "GPS" if point.get("source") == "exif" else "точка")
    for p in (clip_places or []):
        _add(points, p.get("lat"), p.get("lon"), max(0.05, float(p.get("p") or 0.0)) * 10.0,
             "GeoCLIP")
    for r in (describe_rows or [])[:10]:
        _add(points, r.get("lat"), r.get("lon"), 1.0, "дома")
    items = (mapillary or {}).get("items") or []
    for it in items[:8]:
        _add(points, it.get("lat"), it.get("lon"), max(0.1, float(it.get("sim") or 0.0)),
             "Mapillary")
    for r in (street_rows or [])[:10]:
        _add(points, r.get("lat"), r.get("lon"), 0.2, "Overpass")

    if not points:
        return []
    countries = {}
    total = 0.0
    for lat, lon, weight, source in points:
        try:
            near = _nearest_city(gaz, lat, lon)
        except Exception:  # noqa: BLE001
            log.debug("не удалось определить город для %.4f, %.4f", lat, lon)
            continue
        iso = str(near.get("iso") or "??")
        country = _country(iso, gaz)
        region = _region(near)
        city = CITY_RU.get(str(near.get("name") or ""), str(near.get("name") or region))
        g = countries.setdefault(iso, {"country": country, "p": 0.0, "regions": {}})
        r = g["regions"].setdefault(region, {"region": region, "p": 0.0, "cities": {}})
        c = r["cities"].setdefault(city, {"city": city, "p": 0.0, "lat": 0.0, "lon": 0.0, "src": set()})
        for target in (g, r, c):
            target["p"] += weight
        c["lat"] += lat * weight
        c["lon"] += lon * weight
        c["src"].add(source)
        total += weight
    if total <= 0:
        return []

    out = []
    for country in sorted(countries.values(), key=lambda x: -x["p"])[:limit]:
        regions = []
        for region in sorted(country["regions"].values(), key=lambda x: -x["p"])[:limit]:
            cities = []
            for city in sorted(region["cities"].values(), key=lambda x: -x["p"])[:limit]:
                w = city["p"] or 1.0
                cities.append({
                    "city": city["city"], "p": city["p"] / total,
                    "lat": city["lat"] / w, "lon": city["lon"] / w,
                    "sources": sorted(city["src"]),
                })
            regions.append({"region": region["region"], "p": region["p"] / total, "cities": cities})
        out.append({"country": country["country"], "p": country["p"] / total, "regions": regions})
    return out


def summary(result):
    """Короткая строка для тоста/подписи: город, область, страна и процент."""
    if not result:
        return ""
    c = result[0]
    if not c.get("regions"):
        return f"{c['country']} · {c['p'] * 100:.0f}%"
    r = c["regions"][0]
    city = r["cities"][0]["city"] if r.get("cities") else ""
    bits = [x for x in (city, r.get("region"), c.get("country")) if x]
    return f"{', '.join(dict.fromkeys(bits))} · {c['p'] * 100:.0f}%"
