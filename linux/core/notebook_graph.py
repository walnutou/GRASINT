"""Связи для «Графа связей»: распознанная надпись → поиск объектов в Overpass.

Идея простая: OCR прочитал на снимке «супермаркет» — значит рядом должны быть магазины.
Модуль переводит слово в точные теги OSM (`shop=supermarket`), ищет их вокруг лучшей точки
расследования и возвращает имена, расстояние и ссылку на карту.

Запрос ко всем надписям идёт одним пакетом: публичный Overpass плохо переносит серию
запросов подряд, а один общий отвечает быстрее и реже упирается в лимит.
Всё бесплатно, без ключей. Ответы кэшируются на диск.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from urllib.parse import quote

from . import logbus, overpass

log = logbus.get("notebook_graph")

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "cache" / "notebook_poi"
CACHE_TTL = 30 * 24 * 3600
CACHE_VERSION = 2
# порядок важен: французское зеркало отвечает быстрее всех и держит данные всего мира
MIRRORS = [
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
NOMINATIM = "https://nominatim.openstreetmap.org/search"
RADIUS = 2000
CAP = 250

# (слова в надписи, точные теги OSM, подпись)
_RULES_RAW = [
    (("супермаркет", "супермарк", "универсам", "гипермаркет", "минимаркет", "продукты", "гастроном"),
     [("shop", "supermarket"), ("shop", "convenience"), ("shop", "grocery")], "супермаркеты"),
    (("универмаг",), [("shop", "department_store")], "универмаги"),
    (("торговый центр", "торговый", "тц", "молл"), [("shop", "mall")], "торговые центры"),
    (("автосервис", "шиномонтаж", "авторемонт"), [("shop", "car_repair"), ("shop", "tyres")],
     "автосервис"),
    (("автомойка", "автомойк"), [("amenity", "car_wash")], "автомойки"),
    (("автосалон", "автомагазин"), [("shop", "car")], "автосалоны"),
    (("заправка", "азс", "бензин", "лукойл", "газпром", "роснефть", "тнк", "топливо"),
     [("amenity", "fuel")], "заправки"),
    (("парикмахер", "барбершоп", "барбер"), [("shop", "hairdresser")], "парикмахерские"),
    (("салон красоты", "маникюр", "ногтев"), [("shop", "beauty")], "салоны красоты"),
    (("стоматолог",), [("amenity", "dentist")], "стоматологии"),
    (("поликлиник",), [("amenity", "clinic"), ("amenity", "doctors")], "поликлиники"),
    (("больниц", "госпитал"), [("amenity", "hospital")], "больницы"),
    (("детский сад", "детсад", "ясли"), [("amenity", "kindergarten")], "детские сады"),
    (("университет", "институт"), [("amenity", "university")], "вузы"),
    (("колледж", "техникум", "училище"), [("amenity", "college")], "колледжи"),
    (("школа", "гимназия", "лицей"), [("amenity", "school")], "школы"),
    (("библиотек",), [("amenity", "library")], "библиотеки"),
    (("кинотеатр", "кино"), [("amenity", "cinema")], "кинотеатры"),
    (("гостиниц", "гостиница", "отел", "хостел"),
     [("tourism", "hotel"), ("tourism", "hostel"), ("tourism", "guest_house")], "гостиницы"),
    (("вокзал", "железнодорожн"), [("railway", "station")], "вокзалы"),
    (("аэропорт", "аэровокзал"), [("aeroway", "aerodrome")], "аэропорты"),
    (("банкомат",), [("amenity", "atm")], "банкоматы"),
    (("банк",), [("amenity", "bank")], "банки"),
    (("аптек",), [("amenity", "pharmacy")], "аптеки"),
    (("кофейн", "кофе"), [("amenity", "cafe")], "кофейни"),
    (("пицц",), [("amenity", "fast_food")], "пиццерии"),
    (("ресторан",), [("amenity", "restaurant")], "рестораны"),
    (("столовая",), [("amenity", "canteen")], "столовые"),
    (("бар", "паб", "пивн"), [("amenity", "bar"), ("amenity", "pub")], "бары"),
    (("рынок", "базар"), [("amenity", "marketplace")], "рынки"),
    (("почта", "почтов"), [("amenity", "post_office")], "почта"),
    (("парковк", "стоянк"), [("amenity", "parking")], "парковки"),
    (("фитнес", "спортзал", "тренажер"), [("leisure", "fitness_centre")], "фитнес-клубы"),
    (("музей",), [("tourism", "museum")], "музеи"),
    (("театр",), [("amenity", "theatre")], "театры"),
    (("парк", "сквер"), [("leisure", "park")], "парки"),
    (("оптика", "очки"), [("shop", "optician")], "оптика"),
    (("зоомагазин", "зоотовар"), [("shop", "pet")], "зоомагазины"),
    (("цветы", "цветочн"), [("shop", "florist")], "цветочные"),
    (("пекарн", "хлеб"), [("shop", "bakery")], "пекарни"),
    (("мясн", "мясо"), [("shop", "butcher")], "мясные"),
    (("ювелир",), [("shop", "jewelry")], "ювелирные"),
    (("обувь", "обувн"), [("shop", "shoes")], "обувные"),
    (("одежд",), [("shop", "clothes")], "магазины одежды"),
    (("книг",), [("shop", "books")], "книжные"),
    (("электрон", "бытов"), [("shop", "electronics")], "электроника"),
    (("мебел",), [("shop", "furniture")], "мебель"),
    (("стройматериал", "стройтовар", "хозтовар"),
     [("shop", "doityourself"), ("shop", "hardware")], "стройтовары"),
    (("алкогол", "вино", "разливн"), [("shop", "alcohol")], "алкоголь"),
    (("табак",), [("shop", "tobacco")], "табак"),
    (("магнит косметик",), [("shop", "beauty")], "салоны красоты"),
    (("пятерочка", "перекресток", "магнит", "дикси", "лента", "ашан", "auchan", "о'кей", "o'key",
      "окей", "вкусвилл", "самокат", "азбука вкуса", "монетка", "мария-ра", "ярче", "светофор",
      "бристоль", "верный", "spar", "спар", "глобус", "фикс прайс", "fix price", "семишагофф"),
     [("shop", "supermarket"), ("shop", "convenience")], "магазины"),
    (("вкусно и точка", "макдоналдс", "mcdonald", "burger king", "бургер кинг", "kfc", "ростикс",
      "додо", "domino", "papa john", "сабвэй", "subway", "шаурма", "шаверма"),
     [("amenity", "fast_food")], "фастфуд"),
    (("шоколадница", "кофемания", "старбакс", "starbucks", "сурф кофе", "one price", "кофе хауз"),
     [("amenity", "cafe")], "кофейни"),
    (("связной", "мвидео", "эльдорадо", "днс", "dns", "ситилинк", "re:store"),
     [("shop", "electronics")], "электроника"),
    (("ригла", "горздрав", "аптека 36", "планета здоровья", "аптека-апрель", "здравсити"),
     [("amenity", "pharmacy")], "аптеки"),
    (("сбербанк", "втб", "альфа-банк", "тинькофф", "газпромбанк", "райффайзен", "росбанк",
      "совкомбанк"), [("amenity", "bank")], "банки"),
    (("лукойл", "газпромнефть", "роснефть", "татнефть", "башнефть", "несте", "shell", "bp"),
     [("amenity", "fuel")], "заправки"),
    (("магазин", "лавка", "киоск"), [("shop", "convenience"), ("shop", "kiosk")], "магазины"),
    (("кафе",), [("amenity", "cafe")], "кафе"),
]
_RULES = []
for _words, _tags, _label in _RULES_RAW:
    for _word in _words:
        _RULES.append((_word, _tags, _label))
_RULES.sort(key=lambda r: -len(r[0]))

BRANDS = {
    "пятерочка", "перекресток", "магнит", "дикси", "лента", "ашан", "auchan", "о'кей", "o'key",
    "окей", "вкусвилл", "самокат", "азбука вкуса", "монетка", "мария-ра", "ярче", "светофор",
    "бристоль", "верный", "spar", "спар", "глобус", "фикс прайс", "fix price", "семишагофф",
    "магнит косметик", "вкусно и точка", "макдоналдс", "mcdonald", "burger king", "бургер кинг",
    "kfc", "ростикс", "додо", "domino", "papa john", "сабвэй", "subway", "шаурма", "шаверма",
    "шоколадница", "кофемания", "старбакс", "starbucks", "сурф кофе", "one price", "кофе хауз",
    "связной", "мвидео", "эльдорадо", "днс", "dns", "ситилинк", "re:store", "ригла", "горздрав",
    "аптека 36", "планета здоровья", "аптека-апрель", "здравсити", "сбербанк", "втб", "альфа-банк",
    "тинькофф", "газпромбанк", "райффайзен", "росбанк", "совкомбанк", "лукойл", "газпромнефть",
    "роснефть", "татнефть", "башнефть", "несте", "shell", "bp",
}

STOP = {
    "улица", "дом", "вход", "выход", "открыто", "закрыто", "часы", "работы", "режим", "телефон",
    "сайт", "скидка", "акция", "цена", "руб", "оплата", "картой", "наличными", "круглосуточно",
    "open", "closed", "sale", "new", "скидки", "магазина", "главный", "второй", "этаж", "офис",
    "центр", "город", "москва", "россия", "фото", "снимок", "пароль", "wifi", "wi-fi", "внимание",
    "24 часа", "часа", "часов", "мин", "минут", "пн", "вт", "ср", "чт", "пт", "сб", "вс",
}

_CYR = re.compile(r"[а-яё]", re.I)
_LAT = re.compile(r"[a-z]", re.I)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower().replace("ё", "е")


def _has_word(text: str, word: str) -> bool:
    """Слово с начала слова: «очк» не срабатывает на «пятёрочка», «бар» — на «барбершоп»."""
    return re.search(r"(^|[^a-zа-я])" + re.escape(word), text) is not None


def meaningful(token: str) -> bool:
    t = str(token or "").strip()
    if not (3 <= len(t) <= 28):
        return False
    n = _norm(t)
    if n in STOP or n.isdigit():
        return False
    letters = len(_CYR.findall(n)) + len(_LAT.findall(n))
    digits = sum(ch.isdigit() for ch in n)
    if letters < 3 or letters < len(n) * 0.5 or digits > letters:
        return False
    return True


def pick_tokens(states, limit=8):
    """Надписи, которые стоит искать: сначала те, что встретились на нескольких фото."""
    seen = {}
    for i, st in enumerate(states):
        for tok in ((st.get("ocr") or {}).get("tokens") or []):
            tok = str(tok or "").strip()
            if meaningful(tok):
                seen.setdefault(tok, set()).add(i)
    ordered = sorted(seen.items(), key=lambda kv: (-len(kv[1]), -len(kv[0])))
    return [(tok, sorted(photos)) for tok, photos in ordered[:limit]]


def anchor(states, clusters):
    """(lat, lon, radius_m) для поиска: лучший кластер, иначе точка на фото."""
    best = None
    for c in clusters or []:
        if c.get("photos"):
            best = c
            break
    if best is not None:
        radius = RADIUS if float(best.get("spread_km") or 0) < 10 else 3500
        return float(best["lat"]), float(best["lon"]), radius
    for st in states or []:
        pt = st.get("point") or {}
        if pt.get("lat") is not None and pt.get("lon") is not None:
            return float(pt["lat"]), float(pt["lon"]), RADIUS
    return None


def classify(token: str):
    """Надпись → (подпись, [(ключ, значение), …]) или None."""
    t = _norm(token)
    for word, tags, label in _RULES:
        if _has_word(t, word):
            return label, tags
    return None


def _dist_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371000 * 2 * math.asin(math.sqrt(min(1.0, h)))


def _center(el):
    if el.get("lat") is not None:
        return float(el["lat"]), float(el["lon"])
    c = el.get("center") or {}
    if c.get("lat") is not None:
        return float(c["lat"]), float(c["lon"])
    return None


def _kind(tags):
    for key in ("shop", "amenity", "tourism", "railway", "leisure", "aeroway"):
        if tags.get(key):
            return str(tags[key])
    return ""


def _cache_path(token, lat, lon, radius):
    key = hashlib.sha1(
        f"v{CACHE_VERSION}|{_norm(token)}|{lat:.3f}|{lon:.3f}|{radius}".encode(), usedforsecurity=False).hexdigest()[:20]
    return CACHE / f"{key}.json"


def _cache_get(token, lat, lon, radius):
    p = _cache_path(token, lat, lon, radius)
    try:
        if time.time() - p.stat().st_mtime > CACHE_TTL:
            return None
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _cache_put(token, lat, lon, radius, data):
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        _cache_path(token, lat, lon, radius).write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _turbo(query, lat, lon):
    return f"https://overpass-turbo.eu/?Q={quote(query)}&C={lat:.5f};{lon:.5f};16"


def _build_query(rules, lat, lon, radius):
    """Один запрос на все категории: только точные теги, без тяжёлых regex по названиям."""
    clauses, seen = [], set()
    for _label, tags in rules:
        for key, value in tags:
            clause = f'nwr["{key}"="{value}"](around:{radius},{lat:.6f},{lon:.6f});'
            if clause not in seen:
                seen.add(clause)
                clauses.append(clause)
    body = "".join(clauses)
    return f"[out:json][timeout:25];({body});out center {CAP};"


def _fetch_any(query, timeout=15):
    """Пробует зеркала по очереди: быстрые первыми, без долгих ожиданий на мёртвых."""
    last = None
    for url in MIRRORS:
        try:
            return overpass.fetch(query, url, attempts=1, timeout=timeout, use_mirrors=False)
        except overpass.Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("зеркало %s не ответило: %s", url.split("/")[2], e)
    raise last or overpass.OverpassError("нет доступных зеркал")


def _nominatim(token, lat, lon, radius, timeout=12):
    """Поиск по названию, когда слово не похоже на категорию (бренд, вывеска)."""
    import requests

    dlat = radius / 111000.0
    dlon = radius / (111000.0 * max(0.2, math.cos(math.radians(lat))))
    params = {
        "q": token, "format": "jsonv2", "limit": 10, "bounded": 1, "addressdetails": 0,
        "accept-language": "ru",
        "viewbox": f"{lon - dlon:.6f},{lat + dlat:.6f},{lon + dlon:.6f},{lat - dlat:.6f}",
    }
    t0 = time.time()
    r = requests.get(NOMINATIM, params=params, timeout=timeout,
                     headers={"User-Agent": "GRASINT/1.0 (offline investigation app)"})
    r.raise_for_status()
    data = r.json() or []
    items = []
    for x in data:
        try:
            ilat, ilon = float(x["lat"]), float(x["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        title = (x.get("name") or str(x.get("display_name") or "").split(",")[0]).strip()
        items.append({"name": title, "kind": x.get("type") or "", "lat": round(ilat, 6),
                      "lon": round(ilon, 6), "dist": round(_dist_m(lat, lon, ilat, ilon))})
    items.sort(key=lambda x: x["dist"])
    return {
        "status": "ok" if items else "empty",
        "token": token, "count": len(items), "names": items[:6], "label": "по названию",
        "filter": "q=" + token, "source": "nominatim",
        "url": (f"https://www.openstreetmap.org/#map=16/{items[0]['lat']}/{items[0]['lon']}"
                if items else f"https://www.openstreetmap.org/#map=15/{lat:.5f}/{lon:.5f}"),
        "anchor": [round(lat, 5), round(lon, 5)], "took": round(time.time() - t0, 1),
    }


def _matches(tags, token, rule):
    name = " ".join(str(tags.get(k) or "") for k in ("name", "brand", "operator", "official_name"))
    if _norm(token) and _norm(token) in _norm(name):
        return True
    if rule:
        for key, value in rule[1]:
            if str(tags.get(key) or "") == value:
                return True
    return False


def search_all(tokens, lat, lon, radius=RADIUS, timeout=15):
    """Ищет все надписи: категории — одним запросом Overpass, названия — через Nominatim."""
    out, todo = {}, []
    for tok in tokens:
        cached = _cache_get(tok, lat, lon, radius)
        if cached is not None:
            out[tok] = cached
        else:
            todo.append(tok)
    if not todo:
        return out

    cats, names = [], []
    for tok in todo:
        rule = classify(tok)
        (cats if rule else names).append((tok, rule))

    items, capped, took, batch_error = [], False, 0.0, None
    if cats:
        query = _build_query([(r[0], r[1]) for _t, r in cats], lat, lon, radius)
        t0 = time.time()
        try:
            els = _fetch_any(query, timeout=timeout)
            took = round(time.time() - t0, 1)
            capped = len(els) >= CAP
            for el in els:
                c = _center(el)
                if c is None:
                    continue
                tags = el.get("tags") or {}
                items.append({"tags": tags, "lat": c[0], "lon": c[1],
                              "dist": round(_dist_m(lat, lon, c[0], c[1])),
                              "name": (tags.get("name") or tags.get("brand")
                                       or tags.get("operator") or "").strip(),
                              "kind": _kind(tags)})
        except Exception as e:  # noqa: BLE001
            log.warning("overpass пакетом не ответил: %s", e)
            batch_error = str(e)[:120]

    for tok, rule in cats:
        if batch_error:
            out[tok] = {"status": "error", "token": tok, "count": 0, "names": [], "label": rule[0],
                        "reason": batch_error,
                        "url": _turbo(_build_query([(rule[0], rule[1])], lat, lon, radius), lat, lon)}
            continue
        found = [x for x in items if _matches(x["tags"], tok, rule)]
        norm = _norm(tok)
        if any(_has_word(norm, b) for b in BRANDS):
            exact = [x for x in found if norm in _norm(x["name"])]
            if exact:
                found = exact
        found.sort(key=lambda x: x["dist"])
        named = [x for x in found if x["name"]]
        res = {
            "status": "ok" if found else "empty",
            "token": tok,
            "count": len(found),
            "capped": capped and bool(found),
            "names": (named or found)[:6],
            "label": rule[0],
            "filter": ", ".join(f"{k}={v}" for k, v in rule[1]),
            "source": "overpass",
            "url": _turbo(_build_query([(rule[0], rule[1])], lat, lon, radius), lat, lon),
            "anchor": [round(lat, 5), round(lon, 5)],
            "took": took,
        }
        if res["status"] == "ok":
            _cache_put(tok, lat, lon, radius, res)
        out[tok] = res

    for i, (tok, _rule) in enumerate(names):
        if i:
            time.sleep(1.1)  # вежливость к Nominatim: не больше одного запроса в секунду
        try:
            res = _nominatim(tok, lat, lon, radius)
        except Exception as e:  # noqa: BLE001
            log.warning("nominatim по «%s» не ответил: %s", tok, e)
            res = {"status": "error", "token": tok, "count": 0, "names": [], "label": "по названию",
                   "reason": str(e)[:120],
                   "url": f"https://www.openstreetmap.org/#map=15/{lat:.5f}/{lon:.5f}"}
        if res["status"] == "ok":
            _cache_put(tok, lat, lon, radius, res)
        out[tok] = res
    return out


def poi_search(token, lat, lon, radius=RADIUS, timeout=15):
    """Один токен — обёртка над search_all (для проверок из консоли)."""
    return search_all([token], lat, lon, radius, timeout).get(
        token, {"status": "skip", "token": token, "count": 0, "names": [], "label": ""})
