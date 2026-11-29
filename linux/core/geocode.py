"""Город по названию → координаты центра. Сначала офлайн-справочник (мгновенно, без сети), затем Nominatim."""
import requests

from . import logbus, nominatim

log = logbus.get("geo")
NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"


def _norm(s: str) -> str:
    return " ".join((s or "").lower().replace("ё", "е").replace("-", " ").split())


def _offline(name: str, gaz):
    """«Madrid», «Madrid, Spain», «Ulan-Ude, Russia»: ищем по названию, страну (если указана) используем как фильтр."""
    if gaz is None:
        return None
    city_q, _, country_q = (x.strip() for x in name.partition(","))
    cq, kq = _norm(city_q), _norm(country_q)
    best = None
    for iso, lst in gaz.cities.items():
        if kq:
            cn = _norm(gaz.countries.get(iso, ""))
            if kq != _norm(iso) and kq not in cn and cn not in kq:
                continue
        for c in lst:
            if _norm(c["name"]) == cq and (best is None or c["pop"] > best[0]["pop"]):
                best = (c, iso)
    if not best:
        return None
    c, iso = best
    return {"lat": c["lat"], "lon": c["lon"], "label": f"{c['name']}, {gaz.countries.get(iso, iso)}", "src": "справочник"}


def _online(name: str, timeout=15):
    nominatim.throttle()
    r = requests.get(NOMINATIM_SEARCH, params={"q": name, "format": "jsonv2", "limit": 1, "addressdetails": 1,
                                               "accept-language": "en"},
                     headers={"User-Agent": "GRASINT/1.0 (personal research tool)"}, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    if not data:
        return None
    d = data[0]
    a = d.get("address", {})
    town = a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or a.get("state") or \
        (d.get("display_name") or name).split(",")[0]
    label = f"{town}, {a['country']}" if a.get("country") else town
    return {"lat": float(d["lat"]), "lon": float(d["lon"]), "label": label, "src": "Nominatim"}


def find_city(name: str, gaz=None):
    """{'lat','lon','label','src'} или None, если город не нашёлся. Сетевые ошибки пробрасываются только
    когда нет офлайн-ответа."""
    name = (name or "").strip()
    if not name:
        return None
    res = _offline(name, gaz)
    if res:
        log.info("город «%s» найден в справочнике: %s", name, res["label"])
        return res
    res = _online(name)
    if res:
        log.info("город «%s» найден через Nominatim: %s", name, res["label"])
    return res
