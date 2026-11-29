"""Поиск места по признакам, которые человек видит на фото (этажность, тип дома, крыша, что рядом).

Как это работает:
  1. Из OSM берутся все дома вокруг точки (центр города от GeoCLIP или любая другая), у которых известна
     этажность (building:levels) — это «якорь».
  2. Отдельным запросом берутся объекты поблизости (остановки, трамвай, школы…), если вы их отметили.
  3. Каждому дому ставится оценка: совпала этажность / материал / крыша / есть ли рядом нужные объекты.
  4. Дома группируются в кварталы (ячейки ~200 м); кварталы ранжируются по числу совпавших признаков
     и по сумме очков.
  5. В «жёстком» режиме (strict) дом пропускается, если не совпал хотя бы один отмеченный признак —
     это резко сокращает список, но требует точных отметок.

Это не «доказательство», а список кандидатов, которые стоит открыть в Street View / Mapillary и сравнить с фото.
Данные OSM неполны: у части домов нет этажности или материала, такие дома пропускаются.
"""
import math
import re
from collections import defaultdict


from . import logbus, overpass

log = logbus.get("features")

# ---- что можно отметить ----
MATERIALS = {
    "Не знаю": None,
    "Панельный (панелька)": r"panel|concrete|reinforced_concrete|precast",
    "Кирпичный": r"brick",
    "Деревянный": r"wood|timber|log",
    "Стекло / металл (современный)": r"glass|steel|metal",
}
ROOFS = {
    "Не знаю": None,
    "Плоская": r"flat",
    "Двускатная": r"gabled|hipped|pitched|skillion",
    "Купол / сложная": r"dome|onion|pyramidal|round|complex",
}
AREAS = {
    "Не знаю": None,
    "Многоэтажки (жилой массив)": r"apartments|residential|yes|dormitory",
    "Частный сектор / дома": r"house|detached|semidetached_house|residential|yes",
    "Офисы / торговля": r"commercial|retail|office|supermarket",
    "Школа / больница / учреждение": r"school|kindergarten|hospital|university|civic|public",
}
# признак -> (подпись, OSM-фильтры внутри around)
NEARBY = {
    "bus_stop": ("Остановка", ['nwr["highway"="bus_stop"]', 'nwr["public_transport"="platform"]']),
    "tram": ("Трамвайные пути", ['nwr["railway"="tram"]']),
    "railway": ("Железная дорога", ['nwr["railway"="rail"]']),
    "school": ("Школа / детсад", ['nwr["amenity"~"^(school|kindergarten)$"]']),
    "shop": ("Магазин", ['nwr["shop"]']),
    "fuel": ("Заправка", ['nwr["amenity"="fuel"]']),
    "water": ("Река / водоём", ['nwr["waterway"~"river|stream|canal"]', 'nwr["natural"="water"]']),
    "park": ("Парк / сквер", ['nwr["leisure"~"park|garden|playground"]']),
    "church": ("Церковь / храм", ['nwr["amenity"="place_of_worship"]']),
    "parking": ("Парковка", ['nwr["amenity"="parking"]']),
    "traffic_lights": ("Светофор", ['nwr["highway"="traffic_signals"]']),
    "hospital": ("Больница / поликлиника", ['nwr["amenity"~"^(hospital|clinic|doctors)$"]']),
    "pharmacy": ("Аптека", ['nwr["amenity"="pharmacy"]']),
    "bank": ("Банк / банкомат", ['nwr["amenity"~"^(bank|atm)$"]']),
    "cafe": ("Кафе / ресторан", ['nwr["amenity"~"^(cafe|restaurant|fast_food)$"]']),
    "hotel": ("Гостиница", ['nwr["tourism"~"^(hotel|hostel|guest_house)$"]']),
    "police": ("Полиция", ['nwr["amenity"="police"]']),
    "station": ("Вокзал / станция", ['nwr["railway"~"^(station|halt)$"]', 'nwr["public_transport"="station"]']),
    "mall": ("Торговый центр", ['nwr["shop"="mall"]']),
    "market": ("Рынок", ['nwr["amenity"="marketplace"]']),
    "road": ("Крупная дорога", ['way["highway"~"^(motorway|trunk|primary|secondary)$"]']),
    "camera": ("Камера наблюдения", ['nwr["man_made"="surveillance"]']),
    "surf_paving": ("Дорога: брусчатка / плитка", ['way["highway"]["surface"~"^(paving_stones|sett|paving_stones:lanes)$"]']),
    "surf_cobble": ("Дорога: булыжник", ['way["highway"]["surface"~"^(cobblestone|unhewn_cobblestone)$"]']),
    "surf_concrete": ("Дорога: бетонные плиты", ['way["highway"]["surface"~"^(concrete|concrete:plates|concrete:lanes)$"]']),
    "surf_gravel": ("Дорога: гравий / щебень", ['way["highway"]["surface"~"^(gravel|fine_gravel|compacted|pebblestone)$"]']),
    "surf_dirt": ("Дорога: грунт / земля", ['way["highway"]["surface"~"^(dirt|ground|earth|mud|grass|sand)$"]']),
    "surf_asphalt": ("Дорога: асфальт (слабый признак)", ['way["highway"]["surface"="asphalt"]']),
    "conifer": ("Хвойные деревья / лес", ['nwr["leaf_type"="needleleaved"]', 'nwr["natural"="wood"]["leaf_type"="needleleaved"]']),
    "broadleaf": ("Лиственные деревья / лес", ['nwr["leaf_type"="broadleaved"]']),
    "birch": ("Берёзы", ['nwr["genus"="Betula"]', 'nwr["species"~"^Betula"]']),
    "mixed_forest": ("Смешанный лес", ['nwr["leaf_type"="mixed"]']),
    "palm": ("Пальмы", ['nwr["leaf_type"="palm"]', 'nwr["genus"~"^(Phoenix|Washingtonia|Trachycarpus|Chamaerops|Cocos)$"]']),
    "scrub": ("Кустарник", ['nwr["natural"="scrub"]']),
    "grassland": ("Луг / степь", ['nwr["natural"="grassland"]', 'nwr["landuse"="meadow"]']),
    "wetland": ("Болото / заболоченное место", ['nwr["natural"="wetland"]']),
    "heath": ("Пустошь / тундра", ['nwr["natural"~"^(heath|fell)$"]']),
    "farmland": ("Поля (пашня)", ['nwr["landuse"="farmland"]']),
    "orchard": ("Сад / плодовые деревья", ['nwr["landuse"="orchard"]']),
    "vineyard": ("Виноградники", ['nwr["landuse"="vineyard"]']),
    "sand": ("Песок / пустыня / пляж", ['nwr["natural"~"^(sand|desert|beach)$"]']),
    "rock": ("Голые скалы / осыпи", ['nwr["natural"~"^(bare_rock|scree|cliff)$"]']),
}
SURFACES = {"Не знаю": None, "Брусчатка / плитка": "surf_paving", "Булыжник": "surf_cobble", "Бетонные плиты": "surf_concrete",
            "Гравий / щебень": "surf_gravel", "Грунт / земля / песок": "surf_dirt", "Асфальт": "surf_asphalt"}
VEGETATION = {"Не знаю": None, "Хвойные (сосны, ели)": "conifer", "Лиственные (дуб, клён, липа)": "broadleaf",
              "Берёзы": "birch", "Смешанный лес": "mixed_forest", "Пальмы": "palm", "Кустарник": "scrub",
              "Луг / степь": "grassland", "Болото / заболоченное": "wetland", "Пустошь / тундра": "heath",
              "Поля (пашня)": "farmland", "Сад / плодовые деревья": "orchard", "Виноградники": "vineyard",
              "Песок / пустыня / пляж": "sand", "Голые скалы / осыпи": "rock"}
SYNONYMS = {
    "больница": "hospital", "поликлиника": "hospital", "госпиталь": "hospital", "hospital": "hospital", "clinic": "hospital",
    "аптека": "pharmacy", "pharmacy": "pharmacy", "банк": "bank", "bank": "bank", "банкомат": "bank",
    "кафе": "cafe", "ресторан": "cafe", "cafe": "cafe", "restaurant": "cafe",
    "отель": "hotel", "гостиница": "hotel", "hotel": "hotel", "полиция": "police", "police": "police",
    "вокзал": "station", "станция": "station", "station": "station", "тц": "mall", "торговый центр": "mall", "mall": "mall",
    "рынок": "market", "market": "market", "школа": "school", "school": "school", "церковь": "church", "храм": "church",
    "парк": "park", "park": "park", "заправка": "fuel", "азс": "fuel", "остановка": "bus_stop",
    "светофор": "traffic_lights", "магазин": "shop", "shop": "shop", "дорога": "road", "road": "road",
    "камера": "camera", "camera": "camera", "парковка": "parking", "parking": "parking", "река": "water", "river": "water",
}



NEAR_M = 90
CELL_DEG = 0.002
MAX_BUILDINGS = 6000
MAX_RESULTS = 30  # сколько кварталов максимум отдаём в интерфейс


class FeatureError(ValueError):
    pass


# ---------- разбор ввода ----------
def parse_levels(text: str):
    s = (text or "").strip().replace(",", ".").replace("–", "-").replace("—", "-").replace(" ", "")
    if not s:
        return None
    m = re.fullmatch(r"(\d{1,2})\+", s)
    if m:
        return set(range(int(m.group(1)), 41))
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", s)
    if m:
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        if b - a > 20:
            raise FeatureError("Слишком широкий диапазон этажей.")
        return set(range(a, b + 1))
    m = re.fullmatch(r"(\d{1,2})", s)
    if m and int(m.group(1)) > 0:
        return {int(m.group(1))}
    raise FeatureError("Этажность: число (5), диапазон (4-6) или «9+».")


def parse_custom(text: str):
    kinds, custom = [], []
    for raw in re.split(r"[,;\n]+", text or ""):
        name = " ".join(raw.replace('"', "").replace("\\", "").split())
        if len(name) < 2:
            continue
        kind = SYNONYMS.get(name.lower())
        if kind:
            if kind not in kinds:
                kinds.append(kind)
        elif len(custom) < 6:
            rx = re.sub(r'([\^$.|?*+()\[\]{}])', r"\\\1", name)
            custom.append({"id": f"c{len(custom)}", "label": name, "rx": rx})
    return kinds, custom


def _levels_of(tags: dict):
    v = (tags.get("building:levels") or "").strip().replace(",", ".")
    try:
        return int(float(v))
    except ValueError:
        return None


# ---------- запросы ----------
def _around(lat, lon, radius_m):
    return f"(around:{int(radius_m)},{lat:.6f},{lon:.6f})"


def building_query(lat, lon, radius_m, levels: set | None, area=None, timeout=90, tol=1) -> str:
    a = area or _around(lat, lon, radius_m)
    if levels:
        wide = sorted({max(1, x + d) for x in levels for d in range(-int(tol), int(tol) + 1)})
        rx = "^(" + "|".join(str(x) for x in wide) + ")$"
        sel = f'way["building"]["building:levels"~"{rx}"]'
    else:
        sel = 'way["building"]["building:levels"]'
    return f"[out:json][timeout:{timeout}];\n{sel}{a};\nout center tags {MAX_BUILDINGS};"


def _custom_selectors(rx: str):
    rx = overpass.qstr(rx)
    return [f'nwr["{key}"~"{rx}",i]' for key in ("name", "name:en", "name:ru", "brand")]


def nearby_query(lat, lon, radius_m, kinds, area=None, timeout=90, custom=None) -> str:
    a = area or _around(lat, lon, radius_m)
    cmap = {c["id"]: c for c in (custom or [])}
    parts = []
    for k in kinds:
        sels = _custom_selectors(cmap[k]["rx"]) if k in cmap else NEARBY[k][1]
        parts += [f"  {sel}{a};" for sel in sels]
    return f"[out:json][timeout:{timeout}];\n(\n" + "\n".join(parts) + "\n);\nout center tags 20000;"


def _area(make, lat, lon, radius_m, url, say, cap=None, cancel=None):
    try:
        return overpass.fetch_area(make, lat, lon, radius_m, url, say, cap=cap, cancel=cancel)
    except overpass.Cancelled as e:
        raise FeatureError("Поиск остановлен.") from e
    except overpass.OverpassError as e:
        raise FeatureError(f"Сервер Overpass не справился с запросом: {e}. Подождите минуту и повторите "
                           "или выберите другой сервер в Настройках.") from e


def _center(el):
    lat = el.get("lat") or (el.get("center") or {}).get("lat")
    lon = el.get("lon") or (el.get("center") or {}).get("lon")
    return (lat, lon) if lat is not None and lon is not None else None


# ---------- оценка ----------
def _hav(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(a))


class _Grid:
    def __init__(self, pts, cell=0.001):
        self.cell, self.g = cell, defaultdict(list)
        for lat, lon in pts:
            self.g[(int(lat / cell), int(lon / cell))].append((lat, lon))

    def near(self, lat, lon, meters):
        ci, cj = int(lat / self.cell), int(lon / self.cell)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for (la, lo) in self.g.get((ci + di, cj + dj), ()):
                    if _hav(lat, lon, la, lo) <= meters:
                        return True
        return False


def label_of(form: dict, kind: str) -> str:
    for c in form.get("custom") or []:
        if c["id"] == kind:
            return c["label"]
    return NEARBY[kind][0]


def _is_strict(form: dict) -> bool:
    return bool(form.get("strict", False))


def score_buildings(buildings, nearby: dict, form: dict, near_m=NEAR_M):
    """buildings: элементы Overpass; nearby: {kind: [(lat, lon), ...]}; form — введённые признаки.

    В обычном режиме дом проходит, если совпало хоть что-то (score > 0) и хотя бы один «рядом» есть.
    В жёстком (form['strict']) дом проходит, только если совпали ВСЕ отмеченные признаки:
      этажность (в пределах допуска), материал, крыша, застройка и все «рядом».
    """
    levels = form.get("levels")
    tol = int(form.get("tol", 1))
    mat, roof, area = form.get("material_rx"), form.get("roof_rx"), form.get("area_rx")
    grids = {k: _Grid(v) for k, v in nearby.items()}
    strict = _is_strict(form)
    out = []
    for el in buildings:
        c = _center(el)
        if not c:
            continue
        tags = el.get("tags", {})
        lv = _levels_of(tags)
        if lv is None:
            continue
        sc, why = 0.0, []
        lv_ok = False
        if levels:
            if lv in levels:
                sc += 3
                why.append(f"{lv} эт.")
                lv_ok = True
            elif any(abs(lv - x) == 1 for x in levels):
                sc += 1
                why.append(f"{lv} эт. (±1)")
                lv_ok = True
            elif any(abs(lv - x) <= tol for x in levels):
                d = min(abs(lv - x) for x in levels)
                sc += 0.5
                why.append(f"{lv} эт. (±{d})")
                lv_ok = True
            else:
                continue  # этажность не в допуске — дом не подходит никогда
        mat_ok = not mat
        if mat:
            m = (tags.get("building:material") or tags.get("building:cladding") or "").lower()
            if m and re.search(mat, m):
                sc += 2
                why.append("материал совпал")
                mat_ok = True
        roof_ok = not roof
        if roof:
            r = (tags.get("roof:shape") or "").lower()
            if r and re.search(roof, r):
                sc += 1.5
                why.append("крыша совпала")
                roof_ok = True
        area_ok = not area
        if area:
            b = (tags.get("building") or "").lower()
            if re.search(area, b):
                sc += 1
                area_ok = True
        near_ok = True
        for k, g in grids.items():
            if g.near(c[0], c[1], near_m):
                sc += 2
                why.append(label_of(form, k).lower() + " рядом")
            else:
                near_ok = False
        if strict:
            if not (lv_ok and mat_ok and roof_ok and area_ok and near_ok):
                continue
        else:
            if sc <= 0:
                continue
            if grids and not any(w.endswith("рядом") for w in why) and not levels:
                continue
        out.append({"lat": c[0], "lon": c[1], "levels": lv, "score": sc, "why": why,
                    "street": tags.get("addr:street", ""), "house": tags.get("addr:housenumber", "")})
    return out


def cluster(houses, center, top=MAX_RESULTS):
    """Группирует дома в кварталы и ранжирует: сначала по числу уникальных признаков (matched),
    затем по сумме очков (total), затем по числу домов."""
    cells = defaultdict(list)
    for h in houses:
        cells[(int(h["lat"] / CELL_DEG), int(h["lon"] / CELL_DEG))].append(h)
    res = []
    for hs in cells.values():
        hs.sort(key=lambda h: -h["score"])
        lat = sum(h["lat"] for h in hs) / len(hs)
        lon = sum(h["lon"] for h in hs) / len(hs)
        best = hs[0]
        streets = sorted({h["street"] for h in hs if h["street"]})[:3]
        why = sorted(set(w for h in hs for w in h["why"]))
        res.append({
            "lat": round(lat, 6), "lon": round(lon, 6), "count": len(hs), "best": best["score"],
            "total": round(sum(h["score"] for h in hs), 1), "why": why, "matched": len(why),
            "streets": streets, "dist_m": round(_hav(center[0], center[1], lat, lon)),
        })
    res.sort(key=lambda r: (-r["matched"], -r["best"], -r["count"], r["dist_m"]))
    return res[:top]


# ---------- сборка ----------
def prepare_form(raw: dict) -> dict:
    form = {
        "levels": parse_levels(raw.get("levels", "")),
        "material_rx": MATERIALS.get(raw.get("material", "Не знаю")),
        "roof_rx": ROOFS.get(raw.get("roof", "Не знаю")),
        "area_rx": AREAS.get(raw.get("area", "Не знаю")),
        "near": [k for k in NEARBY if raw.get("near", {}).get(k)],
        "radius_m": int(float(raw.get("radius_km", 5)) * 1000),
        "tol": max(0, min(4, int(raw.get("tol", 1)))),
        "strict": bool(raw.get("strict", False)),
        "regions": list(raw.get("regions") or []),
        "area": raw.get("area_pre"),
        "tz_mode": raw.get("tz_mode", "soft"),
    }
    kinds, custom = parse_custom(raw.get("custom", ""))
    form["near"] += [k for k in kinds if k not in form["near"]]
    form["custom"] = custom
    form["near"] += [c["id"] for c in custom]
    if not (form["levels"] or form["near"] or form["material_rx"] or form["roof_rx"]):
        raise FeatureError("Отметьте хотя бы один признак: этажность, материал, крышу или что рядом.")
    if not form["levels"]:
        raise FeatureError("Укажите этажность хотя бы примерно (например 5 или 4-6): без неё дом не выбрать из тысяч.")
    return form


def search(lat, lon, form: dict, url="https://overpass-api.de/api/interpreter", on_progress=None, delay=2.0,
           cancel=None):
    import time

    base_say = on_progress or (lambda m: None)

    def say(m):
        mode = " [жёстко]" if _is_strict(form) else ""
        base_say(f"[радиус {form['radius_m'] / 1000:g} км{mode}] {m}")

    say("Запрашиваю дома из OSM…")
    log.info("поиск по признакам: strict=%s, %s",
             _is_strict(form), {k: v for k, v in form.items() if k != "levels"} | {"levels": sorted(form["levels"] or [])})
    buildings, capped, skipped = _area(
        lambda area, t: building_query(lat, lon, form["radius_m"], form["levels"], area, t, form.get("tol", 1)),
        lat, lon, form["radius_m"], url, say, cap=MAX_BUILDINGS, cancel=cancel)
    log.info("домов получено: %d (плиток пропущено: %d)", len(buildings), skipped)
    if not buildings:
        return {"clusters": [], "houses": 0, "buildings": 0}
    nearby = {}
    if form["near"]:
        time.sleep(delay)
        say(f"Ищу рядом: {', '.join(label_of(form, k).lower() for k in form['near'])}…")
        els, _, skipped_n = _area(lambda area, t: nearby_query(lat, lon, form["radius_m"], form["near"], area, t,
                                                               form.get("custom")),
                                  lat, lon, form["radius_m"], url, say, cancel=cancel)
        skipped += skipped_n
        for k in form["near"]:
            nearby[k] = []
        for el in els:
            c = _center(el)
            if not c:
                continue
            t = el.get("tags", {})
            for k in form["near"]:
                if _matches_kind(k, t, form):
                    nearby[k].append(c)
    say("Считаю совпадения…")
    houses = score_buildings(buildings, nearby, form)
    clusters = cluster(houses, (lat, lon))
    log.info("подходящих домов %d, кварталов %d (strict=%s)", len(houses), len(clusters), _is_strict(form))
    return {"clusters": clusters, "houses": len(houses), "buildings": len(buildings),
            "truncated": capped, "skipped_parts": skipped, "strict": _is_strict(form)}


def search_relaxed(lat, lon, form: dict, url, on_progress=None, relax=True, delay=2.0, cancel=None):
    """Поиск, который сам расширяется, если ничего не нашёл.
    В жёстком режиме смягчение ВЫКЛЮЧЕНО: пользователь сам просил «только полные совпадения»."""
    import time

    say = on_progress or (lambda m: None)
    res = search(lat, lon, form, url, on_progress, delay, cancel)
    res["relaxed"] = []
    if res["clusters"] or not relax or _is_strict(form):
        return res
    steps = []
    if form["radius_m"] < 20000 and not res.get("skipped_parts"):
        steps.append(("радиус увеличен вдвое", {"radius_m": min(20000, form["radius_m"] * 2)}))
    if form.get("levels"):
        wide = {max(1, x + d) for x in form["levels"] for d in (-1, 0, 1)}
        steps.append(("этажность расширена на ±1", {"levels": wide}))
    cur, notes = dict(form), []
    for note, change in steps:
        cur.update(change)
        notes.append(note)
        say("Ничего не нашлось — расширяю поиск: " + ", ".join(notes) + "…")
        time.sleep(delay)
        res = search(lat, lon, cur, url, on_progress, delay, cancel)
        if res["clusters"]:
            res["relaxed"] = list(notes)
            return res
    res["relaxed"] = list(notes)
    return res


def compare_cities(places, form: dict, url, on_progress=None, delay=2.0, cancel=None, radius_m=3000):
    import time

    say = on_progress or (lambda m: None)
    out = []
    for i, pl in enumerate(places):
        if cancel is not None and cancel.is_set():
            raise FeatureError("Поиск остановлен.")
        f = dict(form)
        f["radius_m"] = min(form["radius_m"], radius_m)
        say(f"Город {i + 1} из {len(places)}: {pl['city']}, {pl['country']}…")
        try:
            res = search(pl["lat"], pl["lon"], f, url, lambda m, c=pl["city"]: say(f"{c}: {m}"), delay, cancel)
            err = None
        except FeatureError as e:
            if str(e).startswith("Поиск остановлен"):
                raise
            res, err = {"clusters": [], "houses": 0, "buildings": 0}, str(e)
        cl = res["clusters"]
        out.append({"city": pl["city"], "country": pl["country"], "lat": pl["lat"], "lon": pl["lon"], "p": pl.get("p", 0),
                    "clusters": len(cl), "houses": res["houses"], "buildings": res["buildings"],
                    "best": max((c["best"] for c in cl), default=0), "err": err})
        if i + 1 < len(places):
            time.sleep(delay)
    out.sort(key=lambda r: (-r["best"], -r["houses"], -r["p"]))
    return out


def boost_by_ocr(clusters, ocr: dict | None, near_m=250):
    """Надписи с фото (OCR) повышают кандидатов. Усиленный буст: совпавшая длинная надпись
    (≥6 символов) даёт +10 и почти гарантированно вытаскивает квартал наверх; совпадение с улицей +5."""
    if not clusters or not ocr:
        return clusters
    tokens = [t.lower() for t in (ocr.get("tokens") or []) if len(t) >= 4]
    strong = [t for t in tokens if len(t) >= 6]
    hits = ocr.get("hits") or []
    for c in clusters:
        c["ocr_boost"] = 0
        streets = " ".join(c.get("streets") or []).lower()
        for t in tokens:
            if t in streets:
                c["why"] = list(c["why"]) + [f"надпись «{t}» совпала с улицей"]
                c["ocr_boost"] += 5
                break
        for h in hits:
            if _hav(c["lat"], c["lon"], h["lat"], h["lon"]) <= near_m:
                label = h["label"]
                boost = 10 if any(len(s) >= 6 and s in label.lower() for s in strong) else 3
                c["why"] = list(c["why"]) + [f"рядом «{label}» с фото"]
                c["ocr_boost"] += boost
                break
    return sorted(clusters, key=lambda c: (-c["ocr_boost"], -c["matched"], -c["best"]))


def _matches_kind(kind: str, t: dict, form: dict | None = None) -> bool:
    for c in (form or {}).get("custom") or []:
        if c["id"] == kind:
            rx = re.compile(c["rx"], re.I)
            return any(rx.search(t.get(key, "")) for key in ("name", "name:en", "name:ru", "brand"))
    am = t.get("amenity", "")
    return {
        "bus_stop": t.get("highway") == "bus_stop" or t.get("public_transport") == "platform",
        "tram": t.get("railway") == "tram",
        "railway": t.get("railway") == "rail",
        "school": am in ("school", "kindergarten"),
        "shop": "shop" in t,
        "fuel": am == "fuel",
        "water": bool(t.get("waterway")) or t.get("natural") == "water",
        "park": bool(re.search(r"park|garden|playground", t.get("leisure", ""))),
        "church": am == "place_of_worship",
        "parking": am == "parking",
        "traffic_lights": t.get("highway") == "traffic_signals",
        "hospital": am in ("hospital", "clinic", "doctors"),
        "pharmacy": am == "pharmacy",
        "bank": am in ("bank", "atm"),
        "cafe": am in ("cafe", "restaurant", "fast_food"),
        "hotel": t.get("tourism") in ("hotel", "hostel", "guest_house"),
        "police": am == "police",
        "station": t.get("railway") in ("station", "halt") or t.get("public_transport") == "station",
        "mall": t.get("shop") == "mall",
        "market": am == "marketplace",
        "road": t.get("highway") in ("motorway", "trunk", "primary", "secondary"),
        "camera": t.get("man_made") == "surveillance",
        "conifer": t.get("leaf_type") == "needleleaved",
        "broadleaf": t.get("leaf_type") == "broadleaved",
        "birch": t.get("genus") == "Betula" or t.get("species", "").startswith("Betula"),
        "mixed_forest": t.get("leaf_type") == "mixed",
        "palm": t.get("leaf_type") == "palm" or t.get("genus") in ("Phoenix", "Washingtonia", "Trachycarpus", "Chamaerops", "Cocos"),
        "scrub": t.get("natural") == "scrub",
        "grassland": t.get("natural") == "grassland" or t.get("landuse") == "meadow",
        "wetland": t.get("natural") == "wetland",
        "heath": t.get("natural") in ("heath", "fell"),
        "farmland": t.get("landuse") == "farmland",
        "orchard": t.get("landuse") == "orchard",
        "vineyard": t.get("landuse") == "vineyard",
        "sand": t.get("natural") in ("sand", "desert", "beach"),
        "rock": t.get("natural") in ("bare_rock", "scree", "cliff"),
        "surf_paving": t.get("surface") in ("paving_stones", "sett", "paving_stones:lanes"),
        "surf_cobble": t.get("surface") in ("cobblestone", "unhewn_cobblestone"),
        "surf_concrete": t.get("surface") in ("concrete", "concrete:plates", "concrete:lanes"),
        "surf_gravel": t.get("surface") in ("gravel", "fine_gravel", "compacted", "pebblestone"),
        "surf_dirt": t.get("surface") in ("dirt", "ground", "earth", "mud", "grass", "sand"),
        "surf_asphalt": t.get("surface") == "asphalt",
    }[kind]