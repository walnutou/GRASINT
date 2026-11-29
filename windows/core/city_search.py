"""Поиск по городу или области: какие города проверять и откуда брать их фото.

Город — один (название из поля или из выбранной области). Область — все её города: крупные из справочника
(geonamescache, от 15 тыс. жителей) и мелкие из OpenStreetMap через Overpass (посёлки городского типа, а при
включённом «и сёла» — и сёла). Для каждого города берутся фото с геометками из Wikimedia Commons и Википедии
(`wiki_search.nearby`): у них уже есть координаты и страница-источник.

Подсказки из переписки (дата, пояс, температура, погода) сужают список городов так же, как на вкладке Analysis.
"""
import re
from concurrent.futures import ThreadPoolExecutor

from . import logbus

log = logbus.get("city")

SKIP_WORDS = {"область", "край", "республика", "автономный", "округ", "автономная"}


def region_regex(name: str) -> str:
    """Название области из справочника → регулярное выражение для имени в OpenStreetMap
    («Якутия (Саха)» → «Якутия|Саха», в OSM это «Республика Саха (Якутия)»)."""
    words = [w for w in re.findall(r"[А-Яа-яЁё]{4,}", name) if w.lower() not in SKIP_WORDS]
    return "|".join(words) or name


def _dist_km(a, b):
    import math

    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b["lon"] - a["lon"]) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def _norm(s):
    return " ".join((s or "").lower().replace("ё", "е").split())


def overpass_towns(region_name: str, small: bool, url: str, cancel=None) -> list:
    """Города (и сёла) области из OpenStreetMap: [{city, lat, lon, pop: 0, kind}]."""
    from . import overpass

    kinds = "city|town|village" if small else "city|town"
    q = (f'[out:json][timeout:90];area["boundary"="administrative"]["admin_level"="4"]'
         f'["name"~"{overpass.qstr(region_regex(region_name))}"]->.a;'
         f'node(area.a)["place"~"^({kinds})$"]["name"];out tags center 1500;')
    data = overpass.fetch(q, url, cancel=cancel)
    out = []
    for el in data or []:
        t = el.get("tags") or {}
        if "lat" in el and t.get("name"):
            try:
                pop = int(re.sub(r"\D", "", t.get("population", "")) or 0)
            except ValueError:
                pop = 0
            out.append({"city": t["name"], "lat": el["lat"], "lon": el["lon"], "pop": pop, "kind": t.get("place", "")})
    return out


def towns_in_regions(gaz, codes, small=False, url="https://overpass-api.de/api/interpreter", say=None, cancel=None, iso="RU"):
    """Все города выбранных областей (по умолчанию РФ; iso — другая страна): (список по убыванию размера, заметки).
    Для не-российских областей дополнительного поиска в Overpass нет: у них нет русских названий для запроса."""
    from .regions import RU_REGIONS

    say = say or (lambda m, f=None: None)
    notes, out = [], []
    for code in codes:
        base = [{"city": c["name"], "lat": c["lat"], "lon": c["lon"], "pop": c["pop"], "tz": c.get("tz", ""),
                 "kind": "city"} for c in (gaz.cities.get(iso, []) if gaz else []) if c.get("admin1") == code]
        name = RU_REGIONS.get(code, code) if iso == "RU" else code
        say(f"Узнаю список городов: {name}…", 0.02)
        extra = []
        try:
            extra = overpass_towns(name, small, url, cancel=cancel) if iso == "RU" else []
        except Exception as e:  # noqa: BLE001
            log.warning("Overpass: города области %s не получены: %s", name, (str(e).splitlines() or [""])[0][:120])
            notes.append(f"{name}: мелкие города не получены с OpenStreetMap — взяты только города из справочника "
                         f"({len(base)}). Повторите позже или проверьте Overpass в Настройках.")
        seen = {_norm(c["city"]) for c in base}
        add = 0
        for t in extra:
            if _norm(t["city"]) in seen or any(_dist_km(t, b) < 4 for b in base):
                continue
            seen.add(_norm(t["city"]))
            base.append(t)
            add += 1
        log.info("%s: населённых пунктов %d (мелких из OpenStreetMap: %d)", name, len(base), add)
        out += base
    out.sort(key=lambda c: (-(c.get("pop") or 0), {"city": 0, "town": 1, "village": 2}.get(c.get("kind"), 3), c["city"]))
    return out, notes


def find_one(gaz, name: str, region_codes=None):
    """Один город по названию: сначала в выбранных областях, затем справочник и Nominatim."""
    from . import geocode

    import difflib

    from .web_search import _latin

    n = _norm(name)
    ru = gaz.cities.get("RU", []) if gaz else []
    pool = [c for c in ru if c.get("admin1") in set(region_codes)] if region_codes else ru
    # справочник на латинице («Moscow»), вводят по-русски («Москва»): сравниваем в транслитерации, с запасом на написание
    ln = _latin(name).replace("y", "i")
    best, best_r = None, 0.0
    for c in pool:
        lc = _latin(c["name"]).replace("y", "i")
        r = 1.0 if (_norm(c["name"]) == n or lc == ln) else difflib.SequenceMatcher(None, ln, lc).ratio()
        if r > best_r:
            best, best_r = c, r
    if best and best_r >= 0.86:
        return {"city": best["name"], "lat": best["lat"], "lon": best["lon"], "pop": best["pop"],
                "tz": best.get("tz", "")}
    r = geocode.find_city(name, gaz)
    if not r:
        return None
    return {"city": name, "lat": r["lat"], "lon": r["lon"], "pop": 0, "label": r.get("label", "")}


def narrow_by_conversation(cities, pre, say=None):
    """Подсказки из переписки (пояс, температура, погода на дату) → меньше городов. (список, заметка)."""
    from . import convo

    flt = convo.build(pre or {})
    if flt is None or len(cities) <= 1:
        return cities, ""
    say = say or (lambda m, f=None: None)
    say("Погода на дату разговора для городов…", 0.05)
    try:
        flt.prefetch(cities)
        kept = [c for c in cities if flt(c)]
    except Exception as e:  # noqa: BLE001
        log.warning("фильтр по переписке не применён: %s", e)
        return cities, "Подсказки из переписки не применены (ошибка, см. журнал)."
    log.info("по подсказкам (%s) осталось городов: %d из %d", convo.summary(pre), len(kept), len(cities))
    if not kept:
        return cities, ("Ни один город не подошёл по погоде на эту дату — не удалось сузить список, проверяю все "
                        "(проверьте дату, пояс и погоду).")
    return kept, ""


def photos(cities, per_city=30, radius=3500, say=None):
    """Фото с геометками вокруг центров городов: (items, city_of, notes). items — как у wiki_search.nearby."""
    from . import wiki_search

    say = say or (lambda m, f=None: None)
    items, city_of, notes = [], {}, []
    done = [0]

    def one(c):
        try:
            got, _ = wiki_search.nearby([{"lat": c["lat"], "lon": c["lon"], "radius": radius, "label": c["city"]}])
        except Exception as e:  # noqa: BLE001
            log.warning("фото города %s: %s", c["city"], (str(e).splitlines() or [""])[0][:100])
            got = []
        done[0] += 1
        say(f"Фото городов: {done[0]}/{len(cities)} ({c['city']})", done[0] / max(len(cities), 1))
        return c, got[:per_city]

    with_photos = set()
    with ThreadPoolExecutor(max_workers=2) as ex:          # больше — Wikimedia отвечает 429
        for c, got in ex.map(one, cities):
            for it in got:
                if it["img"] not in city_of:
                    city_of[it["img"]] = c["city"]
                    items.append(it)
                    with_photos.add(c["city"])
    return items, city_of, {"checked": len(cities), "with_photos": len(with_photos), "notes": notes}


def _tz_label(tz_name, date_str):
    """Название пояса из справочника («Asia/Yakutsk») → подпись для списка («UTC+9») на дату."""
    from datetime import date, datetime
    from zoneinfo import ZoneInfo

    try:
        d = date.fromisoformat(date_str)
    except (ValueError, TypeError):
        d = date.today()
    try:
        off = ZoneInfo(tz_name).utcoffset(datetime(d.year, d.month, d.day, 12))
    except Exception:  # noqa: BLE001
        return None
    if off is None:
        return None
    h = off.total_seconds() / 3600
    return f"UTC{'+' if h >= 0 else ''}{int(h)}" if h == int(h) else None


def _temp_label(t):
    from . import weather

    for label, (lo, hi) in weather.TEMP_RANGES.items():
        if lo <= t < hi:
            return label
    return None


def _weather_label(w):
    codes, snow, precip = w.get("codes") or [], w.get("snow") or 0, w.get("precip") or 0
    if any(c in (95, 96, 99) for c in codes):
        return "Гроза"
    if snow > 0 or any(c in (71, 73, 75, 77, 85, 86) for c in codes):
        return "Снег"
    if precip >= 0.5 or any(51 <= c <= 67 or 80 <= c <= 82 for c in codes):
        return "Дождь"
    if any(c in (45, 48) for c in codes):
        return "Туман"
    if any(c in (0, 1) for c in codes):
        return "Ясно"
    if any(c in (2, 3) for c in codes):
        return "Облачно"
    return None


def auto_conditions(gaz, code, name, date_str):
    """Условия «как у города»: пояс по городу или по области; температура и погода на дату — только для одного города
    (для области они бы просто повторяли её главный город и ничего не сужали). {"tz", "temp", "weather"} — что нашлось."""
    from . import weather

    out = {}
    lat = lon = None
    tz = None
    if name:
        c = find_one(gaz, name, [code] if code else None)
        if not c:
            return out
        lat, lon, tz = c["lat"], c["lon"], c.get("tz")
    ru = (gaz.cities.get("RU", []) if gaz else [])
    if not tz and lat is not None and ru:         # город найден по названию без пояса — берём пояс ближайшего из справочника
        tz = min(ru, key=lambda x: _dist_km({"lat": lat, "lon": lon}, {"lat": x["lat"], "lon": x["lon"]})).get("tz")
    if not tz and code:
        zs = [c.get("tz") for c in ru if c.get("admin1") == code and c.get("tz")]
        tz = max(set(zs), key=zs.count) if zs else None
    if tz:
        out["tz"] = _tz_label(tz, date_str)
    if name and lat is not None:
        try:
            weather.prefetch([{"lat": lat, "lon": lon}], date_str)
            w = weather.get(lat, lon, date_str)
        except Exception as e:  # noqa: BLE001
            log.debug("погода для автозаполнения: %s", e)
            w = None
        if w:
            if w.get("t_avg") is not None:
                out["temp"] = _temp_label(w["t_avg"])
            out["weather"] = _weather_label(w)
    return out
