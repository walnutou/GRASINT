"""Структурный поиск в OSM: когда на фото нет названий, но есть «устройство места».

Маршрут автобуса №79, мост через реку, ЛЭП над железной дорогой, огромный склад в чистом поле, улица с домами справа
и пустырём слева. Вместо «найди всё вокруг» это сужает поиск до нескольких десятков точек.

Идеи и алгоритмы — из osm.py проекта geo-sleuth (github.com/Oldcircle/geo-sleuth, консольная утилита). Здесь они переписаны
под GRASINT: без curl, print и sys.exit; запросы идут через overpass.fetch (зеркала, повторы, отмена кнопкой);
результат — список словарей {label, kind, lat, lon, dist_m}, как у osm.run_overpass, поэтому показывается тем же списком.

Данные OSM неполны: «ничего не найдено» не значит «такого места нет» — особенно в малых городах и сёлах. Результат — кандидаты
для проверки глазами, а не основание что-то исключать.
"""
import math
import re

from . import logbus, overpass

log = logbus.get("osm_tools")

ROUTE_KINDS = "bus|minibus|trolleybus|tram|share_taxi"


# ---------- геометрия ----------
def bbox_around(lat, lon, radius_m):
    """(south, west, north, east) — квадрат вокруг точки."""
    dlat = radius_m / 111320
    dlon = radius_m / (111320 * max(math.cos(math.radians(lat)), 0.05))
    return lat - dlat, lon - dlon, lat + dlat, lon + dlon


def _bb(b):
    return f"({b[0]:.6f},{b[1]:.6f},{b[2]:.6f},{b[3]:.6f})"


def _dist(a, b) -> float:
    return overpass._hav(a[0], a[1], b[0], b[1])


def _center(el):
    return overpass._center(el)


def _rx(text: str) -> str:
    """Текст пользователя → безопасное регулярное выражение для Overpass QL."""
    return overpass.qstr(re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", (text or "").strip()))


def _cluster(items, radius):
    """items: [(метка, (lat, lon), теги)] → группы {center, members}. Мост часто разбит на несколько линий, переезд — по узлу на путь."""
    groups = []
    for name, ll, tags in items:
        for g in groups:
            if _dist(g["center"], ll) <= radius:
                g["members"].append((name, ll, tags))
                n = len(g["members"])
                g["center"] = ((g["center"][0] * (n - 1) + ll[0]) / n, (g["center"][1] * (n - 1) + ll[1]) / n)
                break
        else:
            groups.append({"center": tuple(ll), "members": [(name, ll, tags)]})
    return groups


def _sample(ways, step):
    """Точка каждые step метров вдоль линий (из `out geom`)."""
    pts = []
    for el in ways:
        geom = el.get("geometry") or []
        acc = 0.0
        for a, b in zip(geom, geom[1:], strict=False):
            pa, pb = (a["lat"], a["lon"]), (b["lat"], b["lon"])
            seg = _dist(pa, pb)
            while seg > 0 and acc <= seg:
                t = acc / seg
                pts.append((pa[0] + (pb[0] - pa[0]) * t, pa[1] + (pb[1] - pa[1]) * t))
                acc += step
            acc -= seg
    return pts


def _row(label, kind, ll, center):
    return {"label": label, "kind": kind, "lat": round(ll[0], 6), "lon": round(ll[1], 6),
            "dist_m": round(_dist(center, ll))}


# ---------- 1. маршрут транспорта по номеру ----------
def route_query(ref, bb):
    r = overpass.qstr(ref.strip())
    b = _bb(bb)
    return (f'[out:json][timeout:90];relation["type"="route"]["route"~"^({ROUTE_KINDS})$"]["ref"="{r}"]{b}->.R;'
            f'.R out tags;(way(r.R)["highway"]{b};way(r.R)["railway"]{b};);out geom tags;')


def route_streets(ref, lat, lon, radius_m, url, cancel=None):
    """Улицы, по которым идёт маршрут с этим номером (автобус, маршрутка, троллейбус, трамвай) в радиусе от точки.
    Номер на фоне автобуса или остановки — сильная подсказка: поиск сужается с «всего города» до одной линии."""
    if not (ref or "").strip():
        raise ValueError("Впишите номер маршрута в поле «Название», например 79")
    els = overpass.fetch(route_query(ref, bbox_around(lat, lon, radius_m)), url, timeout=100, cancel=cancel)
    rels = [e for e in els if e.get("type") == "relation"]
    ways = [e for e in els if e.get("type") == "way" and e.get("geometry")]
    if not rels:
        return []
    t = rels[0].get("tags") or {}
    rname = t.get("name") or (f"{t.get('from', '')} → {t.get('to', '')}" if t.get("from") or t.get("to") else "")
    kind = f"маршрут {ref.strip()}" + (f" · {rname[:40]}" if rname else "")
    best = {}
    for w in ways:
        wt = w.get("tags") or {}
        name = wt.get("name") or wt.get("ref") or "(улица без названия)"
        for p in _sample([w], 60):
            d = _dist((lat, lon), p)
            if name not in best or d < best[name][0]:
                best[name] = (d, p)
    out = [_row(name, kind, p, (lat, lon)) for name, (d, p) in best.items()]
    out.sort(key=lambda r: r["dist_m"])
    log.info("маршрут %s: линий %d, улиц %d", ref, len(rels), len(out))
    return out


# ---------- 2. мосты, плотины, паромы через реку ----------
def bridges_query(name, bb, buffer=40):
    b = _bb(bb)
    line = f'["waterway"~"^(river|stream|canal)$"]["name"~"{_rx(name)}",i]'
    return (f"[out:json][timeout:120];way{line}{b}->.L;("
            f'way["bridge"]["bridge"!="no"](around.L:{buffer:.0f}){b};'
            f'nwr["waterway"~"^(dam|weir)$"](around.L:{buffer:.0f}){b};'
            f'way["route"="ferry"](around.L:{buffer:.0f}){b};);out center tags;')


def river_crossings(name, lat, lon, radius_m, url, cancel=None):
    """Мосты, плотины и паромные переправы через реку с таким названием — в радиусе от точки."""
    if not (name or "").strip():
        raise ValueError("Впишите название реки в поле «Название», например Зея")
    els = overpass.fetch(bridges_query(name, bbox_around(lat, lon, radius_m)), url, timeout=130, cancel=cancel)
    items = []
    for el in els:
        ll = _center(el)
        if not ll:
            continue
        tags = el.get("tags") or {}
        items.append((tags.get("name") or "", ll, tags))
    out = []
    for g in _cluster(items, 150):
        tags = [m[2] for m in g["members"]]
        names = sorted({m[0] for m in g["members"] if m[0]})
        if any(t.get("waterway") in ("dam", "weir") for t in tags):
            kind = "плотина / водослив"
        elif any(t.get("route") == "ferry" for t in tags):
            kind = "паромная переправа"
        else:
            use = []
            if any(t.get("railway") for t in tags):
                use.append("ж/д")
            if any(t.get("highway") for t in tags):
                use.append("дорога")
            kind = "мост (" + ("/".join(use) or "прочее") + ")"
        out.append(_row(", ".join(names)[:50] or f"{kind} через {name.strip()}", kind, g["center"], (lat, lon)))
    out.sort(key=lambda r: r["dist_m"])
    log.info("мосты через «%s»: мест %d (из %d объектов)", name, len(out), len(items))
    return out


# ---------- 3. пересечение двух линейных объектов ----------
def _match(el, flt):
    """Грубо: подходит ли объект под фильтр тегов (смотрим только условия вида ["ключ"="значение"] и ["ключ"])."""
    tags = el.get("tags") or {}
    for k, v in re.findall(r'\["([^"]+)"="([^"]+)"\]', flt):
        if tags.get(k) != v:
            return False
    for k in re.findall(r'\["([^"=\]]+)"\]', flt):
        if k not in tags:
            return False
    return True


def _band(s):
    a, b = str(s).split(":")
    return float(a), float(b)


def intersections_query(a, b, bb):
    s = _bb(bb)
    return (f"[out:json][timeout:200];way{a}{s}->.a;way{b}(around.a:30){s}->.b;.a out geom tags;.b out geom tags;")


def crossings_of_lines(a, b, lat, lon, radius_m, url, cancel=None, cluster=100.0, bend_min=0.0, bend_within="100:1000"):
    """Точки, где пересекаются линии A и B (железная дорога × ЛЭП, река × ЛЭП …). bend_min > 0 — отметить места, где B за
    пересечением ещё и поворачивает (угловая опора ЛЭП, излучина реки); такие идут первыми, остальные не удаляются."""
    els = overpass.fetch(intersections_query(a, b, bbox_around(lat, lon, radius_m)), url, timeout=210, cancel=cancel)
    A = [e for e in els if e.get("type") == "way" and e.get("geometry") and _match(e, a)]
    B = [e for e in els if e.get("type") == "way" and e.get("geometry") and not any(e is x for x in A)]
    if not A or not B:
        log.info("пересечения: линий A %d, B %d — пересечений быть не может", len(A), len(B))
        return []
    lat0 = A[0]["geometry"][0]["lat"]
    kx, ky = 111320 * math.cos(math.radians(lat0)), 110540

    def pr(g):
        return g["lon"] * kx, g["lat"] * ky

    def seg_cells(s0, s1):
        """Клетки 500 м, через которые проходит отрезок (а не только клетки его концов: отрезок ЛЭП бывает длиной в километры)."""
        n = max(1, int(math.dist(s0, s1) // 100))
        return {(int((s0[0] + (s1[0] - s0[0]) * i / n) // 500), int((s0[1] + (s1[1] - s0[1]) * i / n) // 500))
                for i in range(n + 1)}

    cells = {}
    for el in A:
        pts = [pr(g) for g in el["geometry"]]
        for s0, s1 in zip(pts, pts[1:], strict=False):
            for c in seg_cells(s0, s1):
                cells.setdefault(c, []).append((s0, s1, el))

    def cross(p1, p2, p3, p4):
        d = (p2[0] - p1[0]) * (p4[1] - p3[1]) - (p2[1] - p1[1]) * (p4[0] - p3[0])
        if abs(d) < 1e-9:
            return None
        t = ((p3[0] - p1[0]) * (p4[1] - p3[1]) - (p3[1] - p1[1]) * (p4[0] - p3[0])) / d
        u = ((p3[0] - p1[0]) * (p2[1] - p1[1]) - (p3[1] - p1[1]) * (p2[0] - p1[0])) / d
        if 0 <= t <= 1 and 0 <= u <= 1:
            return p1[0] + t * (p2[0] - p1[0]), p1[1] + t * (p2[1] - p1[1])
        return None

    lo_b, hi_b = _band(bend_within)

    def find_bend(el, hit):
        if bend_min <= 0:
            return None
        pts = [pr(g) for g in el["geometry"]]
        k = min(range(len(pts)), key=lambda i: math.dist(pts[i], hit))
        for direction in (1, -1):
            d, i = 0.0, k
            while 0 < i + direction < len(pts) - 1:
                nxt = i + direction
                d += math.dist(pts[i], pts[nxt])
                i = nxt
                if d > hi_b:
                    break
                if d < lo_b:
                    continue
                a1 = math.atan2(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
                a2 = math.atan2(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
                turn = abs(math.degrees(a2 - a1))
                turn = min(turn % 360, 360 - turn % 360)
                if turn >= bend_min:
                    return round(d), round(turn)
        return None

    hits = []
    for el in B:
        pts = [pr(g) for g in el["geometry"]]
        for s0, s1 in zip(pts, pts[1:], strict=False):
            for c in seg_cells(s0, s1):
                for a0, a1, ael in cells.get(c, []):
                    x = cross(a0, a1, s0, s1)
                    if not x:
                        continue
                    ta, tb = ael.get("tags") or {}, el.get("tags") or {}
                    lbl = " ".join(filter(None, [ta.get("name", ""), tb.get("name", ""), tb.get("voltage", "")]))
                    hits.append((lbl[:40], (x[1] / ky, x[0] / kx), {"bend": find_bend(el, x)}))
    rows = []
    for g in _cluster(hits, cluster):
        bends = [m[2]["bend"] for m in g["members"] if m[2]["bend"]]
        rows.append((g["members"][0][0], g["center"], min(bends) if bends else None))
    rows.sort(key=lambda r: (r[2] is None, _dist((lat, lon), r[1])))
    out = []
    for lbl, ll, bend in rows:
        extra = f"поворот {bend[1]}° через {bend[0]} м" if bend else ""
        out.append(_row((lbl or "пересечение") + (f" · {extra}" if extra else ""), "пересечение линий", ll, (lat, lon)))
    log.info("пересечения: A %d × B %d → %d мест", len(A), len(B), len(out))
    return out


# ---------- 4. крупные здания ----------
def _ring_area(coords):
    if len(coords) < 3:
        return 0.0
    lat0 = sum(c[0] for c in coords) / len(coords)
    kx, ky = 111320 * math.cos(math.radians(lat0)), 110574
    xy = [(c[1] * kx, c[0] * ky) for c in coords]
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(xy, xy[1:] + xy[:1], strict=False))) / 2


BIG_BUILDING = '["building"~"^(industrial|warehouse|factory|hangar|farm_auxiliary|retail|supermarket|commercial|garage|garages|barn|cowshed)$"]'


def buildings_query(bb, flt=BIG_BUILDING, limit=4000):
    return f"[out:json][timeout:150];way{flt}{_bb(bb)};out geom {int(limit)};"


def big_buildings(lat, lon, radius_m, url, min_area=1500.0, cancel=None, within=200.0, flt=BIG_BUILDING):
    """Здания с большой площадью основания (склады, заводы, фермы). Чем меньше построек вокруг, тем выше в списке:
    одинокий склад в поле находится легче, чем один из сотни в промзоне."""
    els = overpass.fetch(buildings_query(bbox_around(lat, lon, radius_m), flt), url, timeout=160, cancel=cancel)
    rows = []
    for el in els:
        g = [(n["lat"], n["lon"]) for n in el.get("geometry") or []]
        if len(g) < 4:
            continue
        area = _ring_area(g[:-1] if g[0] == g[-1] else g)
        rows.append({"c": (sum(p[0] for p in g) / len(g), sum(p[1] for p in g) / len(g)), "area": area,
                     "tags": el.get("tags") or {}})
    big = [r for r in rows if r["area"] >= min_area]
    cs = within / 111000
    cells = {}
    for r in rows:
        cells.setdefault((int(r["c"][0] / cs), int(r["c"][1] / cs)), []).append(r)
    for r in big:
        ci, cj = int(r["c"][0] / cs), int(r["c"][1] / cs)
        r["nb"] = sum(1 for di in (-1, 0, 1) for dj in (-1, 0, 1) for o in cells.get((ci + di, cj + dj), [])
                      if o is not r and _dist(r["c"], o["c"]) <= within)
    big.sort(key=lambda r: (r["nb"], -r["area"]))
    out = []
    for r in big:
        t = r["tags"]
        kind = f"здание {int(r['area'])} м², рядом построек: {r['nb']}"
        label = " ".join(filter(None, [t.get("name", ""), t.get("building") if t.get("building") != "yes" else ""])) or "здание без названия"
        out.append(_row(label, kind, r["c"], (lat, lon)))
    log.info("крупные здания: всего %d, от %d м² — %d", len(rows), min_area, len(out))
    return out


# ---------- 5. «улица глазами камеры» ----------



# ---------- сколько OSM вообще знает об этом месте ----------

