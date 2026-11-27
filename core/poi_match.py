"""Поиск кафе, магазинов, ТЦ и улиц по названию из описания/OCR.

Идея: если на фото вывеска «Москва» или в переписке «кафе Мечта», это имя
ищется в OSM вокруг городов-кандидатов. Найденное место даёт улицу и
координаты; точное совпадение названия поднимает кандидата в топ.
"""
from __future__ import annotations

import difflib
import math
import re
import time
import requests

from . import logbus, osm

log = logbus.get("poi")

GENERIC = {
    "кафе", "кофе", "магазин", "тц", "трц", "торговый", "центр", "ресторан",
    "бар", "столовая", "аптека", "банк", "отель", "гостиница", "рынок",
    "улица", "улице", "улицы", "проспект", "проспекте", "переулок", "переулке", "дом", "здание", "фото", "вывеска",
    "cafe", "shop", "mall", "street",
}
STOP = {"на", "в", "у", "и", "с", "по", "для", "от", "до", "из", "это", "the", "of", "at", "in"}

NAME_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9\-\s'«»\"]{2,40}")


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


def phrases(texts, limit: int = 20) -> list[str]:
    """Кандидаты в названия: 1–3 слова, без служебных слов."""
    out, seen = [], set()
    for text in texts or []:
        for m in NAME_RE.finditer(str(text)):
            raw = m.group(0).strip(" .,:;!?«»\"'")
            words = [w for w in raw.split()
                     if _norm(w) not in GENERIC and _norm(w) not in STOP]
            if not words:
                continue
            for n in (3, 2, 1):
                if len(words) >= n:
                    name = " ".join(words[:n]).strip()
                    key = _norm(name)
                    if len(key) >= 3 and key not in seen:
                        seen.add(key)
                        out.append(name)
                        if len(out) >= limit:
                            return out
    return out


def _elements(name: str, center, radius_m: int, url: str, timeout: int = 8):
    q = osm.build_query(center[0], center[1], radius_m, name=name)
    # один быстрый запрос: авто-режим не должен ждать минутами
    return osm.overpass.fetch(q, url, timeout=timeout, attempts=1, use_mirrors=False)


_last_nominatim = [0.0]


def _nominatim(name: str, city: str, center):
    if not city:
        return None
    wait = 1.1 - (time.time() - _last_nominatim[0])
    if wait > 0:
        time.sleep(wait)
    _last_nominatim[0] = time.time()
    try:
        r = requests.get("https://nominatim.openstreetmap.org/search",
                         params={"q": f"{name}, {city}", "format": "jsonv2",
                                 "limit": 1, "addressdetails": 1, "accept-language": "ru"},
                         headers={"User-Agent": "GRASINT/1.0 (personal research tool)"},
                         timeout=15)
        data = r.json()
    except Exception:  # noqa: BLE001
        return None
    if not data:
        return None
    d = data[0]
    display = str(d.get("display_name") or "")
    if similarity(name, display) < 0.35 and _norm(name) not in _norm(display):
        return None
    addr = d.get("address") or {}
    street = addr.get("road") or addr.get("pedestrian") or addr.get("footway") or ""
    house = addr.get("house_number") or ""
    return {"name": display.split(",")[0] or name, "score": 0.7,
            "lat": float(d["lat"]), "lon": float(d["lon"]),
            "street": street, "house": house,
            "address": ", ".join(x for x in (street, house) if x),
            "kind": addr.get("amenity") or addr.get("shop") or "",
            "dist_m": round(osm.distance_m(center[0], center[1], float(d["lat"]), float(d["lon"]))),
            "source": "nominatim"}


def _nominatim_free(name: str, center, radius_km: float):
    """Запасной поиск без города: Nominatim в пределах области вокруг кандидата.

    Нужен, когда вывеска не нашлась в Overpass (например, объект есть в OSM,
    но не попал в фильтр тегов) или город у кандидата не заполнен.
    """
    try:
        lat, lon = float(center[0]), float(center[1])
        dlat = float(radius_km) / 111.0
        dlon = float(radius_km) / max(1e-6, 111.0 * math.cos(math.radians(lat)))
        wait = 1.1 - (time.time() - _last_nominatim[0])
        if wait > 0:
            time.sleep(wait)
        _last_nominatim[0] = time.time()
        r = requests.get("https://nominatim.openstreetmap.org/search",
                         params={"q": name, "format": "jsonv2", "limit": 1,
                                 "addressdetails": 1, "accept-language": "ru",
                                 "bounded": 1,
                                 "viewbox": f"{lon - dlon},{lat + dlat},{lon + dlon},{lat - dlat}"},
                         headers={"User-Agent": "GRASINT/1.0 (personal research tool)"},
                         timeout=15)
        data = r.json()
    except Exception:  # noqa: BLE001
        return None
    if not data:
        return None
    d = data[0]
    try:
        plat, plon = float(d["lat"]), float(d["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    score = similarity(name, str(d.get("display_name") or name))
    if score < 0.5:
        return None
    a = d.get("address") or {}
    return {"name": name, "score": round(max(0.6, score), 3), "lat": plat, "lon": plon,
            "street": a.get("road") or "", "house": a.get("house_number") or "",
            "address": d.get("display_name", ""),
            "kind": a.get("amenity") or a.get("shop") or a.get("tourism") or "",
            "dist_m": round(osm.distance_m(lat, lon, plat, plon)),
            "source": "nominatim-free", "city": a.get("city") or a.get("town") or "",
            "candidate": {"iso": (a.get("country_code") or "").upper(),
                          "admin1": a.get("state") or "", "tz": ""}}


def search(name: str, center, radius_km: float = 25.0, city: str = "",
           url="https://overpass-api.de/api/interpreter", timeout: int = 8,
           offline: bool = False):
    """Найти объект по названию вокруг точки. Сначала локальный кэш OSM."""
    from . import osm_cache
    cached = osm_cache.search(name, center, radius_km)
    have_area = osm_cache.covered(center[0], center[1], radius_km)
    if cached and have_area:
        log.info("POI «%s»: из локального кэша (%d)", name, len(cached))
        return cached
    if offline:
        return cached
    try:
        els = _elements(name, center, int(radius_km * 1000), url, timeout)
    except Exception as e:  # noqa: BLE001
        log.warning("POI «%s»: Overpass не ответил: %s", name, e)
        els = []
    out = []
    for el in els:
        tags = el.get("tags") or {}
        label = tags.get("name") or tags.get("name:ru") or tags.get("name:en") or ""
        if not label:
            continue
        score = similarity(name, label)
        if score < 0.55:
            continue
        lat = el.get("lat") or (el.get("center") or {}).get("lat")
        lon = el.get("lon") or (el.get("center") or {}).get("lon")
        if lat is None or lon is None:
            continue
        street = tags.get("addr:street") or ""
        house = tags.get("addr:housenumber") or ""
        out.append({
            "name": label, "score": round(score, 3),
            "lat": float(lat), "lon": float(lon),
            "street": street, "house": house,
            "address": ", ".join(x for x in (street, house) if x),
            "kind": tags.get("amenity") or tags.get("shop") or tags.get("tourism") or "",
            "dist_m": round(osm.distance_m(center[0], center[1], float(lat), float(lon))),
            "source": "osm",
            "osm_id": f'{el.get("type") or ""}/{el.get("id") or ""}',
        })
    if not out:
        one = _nominatim(name, city, center) or _nominatim_free(name, center, radius_km)
        if one:
            out.append(one)
    if out:
        try:
            osm_cache.store(out, city, "")
        except Exception as e:  # noqa: BLE001
            log.warning("кэш OSM не записал: %s", e)
    merged = {f"{h['name']}|{round(h['lat'], 4)}|{round(h['lon'], 4)}": h
              for h in cached + out}
    out = list(merged.values())
    out.sort(key=lambda x: (-x["score"], x["dist_m"]))
    return out


def search_candidates(names, places, radius_km: float = 25.0, max_names: int = 4,
                      max_places: int = 6, url="https://overpass-api.de/api/interpreter",
                      deadline: float | None = None, timeout: int = 8,
                      offline: bool = False):
    """Ищет названия в городах-кандидатах. Возвращает хиты с привязкой к городу."""
    hits = []
    for place in (places or [])[:max_places]:
        if deadline is not None and time.time() >= deadline:
            log.info("POI: время поиска истекло, продолжаю без названий")
            break
        center = (float(place["lat"]), float(place["lon"]))
        for name in (names or [])[:max_names]:
            if deadline is not None and time.time() >= deadline:
                break
            for item in search(name, center, radius_km,
                               place.get("city") or place.get("label") or "", url,
                               timeout=timeout, offline=offline)[:4]:
                hits.append({
                    **item,
                    "query": name,
                    "candidate": place,
                    "city": place.get("city") or place.get("label") or "",
                })
        if hits:
            # один город уже дал совпадение — не тратим время на все остальные
            if max(h["score"] for h in hits) >= 0.9:
                break
    hits.sort(key=lambda x: (-x["score"], x["dist_m"]))
    return hits
