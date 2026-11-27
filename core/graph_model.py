"""Модель «Графа связей»: фото → разделы анализа → результаты.

Дерево собирается из того, что уже посчитано на вкладках. Ничего не досчитывает:
если раздел не запускали, узел честно говорит «нет данных», а не выдумывает ответ.
"""
from __future__ import annotations

from . import weather_photo

SIZE = {
    "photo": (250, 176),
    "section": (204, 118),
    "token": (184, 84),
    "country": (184, 94),
    "region": (176, 90),
    "city": (196, 104),
    "poi": (188, 76),
    "note": (200, 70),
}


def _node(kind, title, lines=None, *, badge=None, accent=None, goto=None, url=None,
          image=None, temp=None, children=None):
    return {
        "kind": kind, "title": str(title), "lines": [str(x) for x in (lines or []) if str(x).strip()],
        "badge": badge, "accent": accent, "goto": goto, "url": url, "image": image,
        "temp": temp, "children": children or [],
    }


def _pct(p):
    try:
        return f"{float(p) * 100:.0f}%"
    except (TypeError, ValueError):
        return ""


def _temp_badge(weather):
    try:
        t = (weather or {}).get("temperature") or {}
        text = weather_photo.band5_text(t["low"], t["high"])
        return text if text != "не определить" else None
    except (KeyError, TypeError, ValueError):
        return None


def _exif_node(sess):
    ex = (sess or {}).get("exif") or {}
    lines = []
    wanted = ("Камера", "Модель", "Производитель", "Объектив", "Дата съёмки")
    for row in (ex.get("summary") or []):
        try:
            label, value = str(row[0]), str(row[1]).strip()
        except (IndexError, TypeError):
            continue
        if value and any(w.lower() in label.lower() for w in wanted):
            lines.append(f"{label}: {value}")
    gps = ex.get("gps") or {}
    if gps.get("lat") is not None:
        lines.append(f"GPS: {float(gps['lat']):.4f}, {float(gps['lon']):.4f}")
    taken = (ex.get("taken") or {}).get("local")
    if taken:
        lines.append("Дата: " + str(taken).replace("T", " "))
    if not lines:
        lines = ["метаданных нет" if ex else "EXIF не читали"]
    return _node("section", "EXIF", lines[:5], goto="exif")


def _analysis_node(sess, place_result=None):
    if place_result:
        top = place_result[0]
        city = ""
        if top.get("regions") and top["regions"][0].get("cities"):
            city = top["regions"][0]["cities"][0]["city"]
        lines = ["предположительное место", city or top.get("country", "")]
        lines.append(f"{top.get('country', '')} · {float(top.get('p') or 0) * 100:.0f}%")
        node = _node("section", "АНАЛИЗ", lines, goto="analyze", accent="ok")
        node["children"] = _result_nodes(place_result)
        return node
    st = sess or {}
    pt = st.get("point") or {}
    lines = []
    if pt.get("lat") is not None:
        lines.append(pt.get("label") or "точка определена")
        src = {"exif": "GPS из EXIF", "clip": "гипотеза GeoCLIP", "manual": "указано вручную"}
        lines.append(src.get(str(pt.get("source")), str(pt.get("source") or "источник неизвестен")))
        lines.append(f"{float(pt['lat']):.4f}, {float(pt['lon']):.4f}")
        if pt.get("source") == "clip":
            lines.append("это гипотеза, не подтверждение")
    else:
        lines = ["точка не определена", "запустите «Анализ»"]
    return _node("section", "АНАЛИЗ", lines, goto="analyze")


def _auto_node(auto):
    if not auto:
        return None
    lines = []
    conf = auto.get("confidence") or {}
    if conf.get("level"):
        gap = conf.get("gap")
        lines.append(f"уверенность: {conf['level']}" + (f" · отрыв {gap:.1f}" if gap is not None else ""))
    if auto.get("date") or auto.get("time"):
        lines.append(f"{auto.get('date') or '—'} {auto.get('time') or '—'} · пояс {auto.get('tz_offset')}")
    notes = [str(x) for x in (auto.get("notes") or []) if str(x).strip()]
    filters = auto.get("filters") or []
    if filters:
        lines.append(f"отсекло фильтров: {len(filters)}")
    if notes:
        lines.extend(notes[:3])
    ocr = [str(x) for x in (auto.get("ocr") or []) if str(x).strip()]
    if ocr:
        lines.append("надписи: " + ", ".join(ocr[:8]))
    pois = auto.get("pois") or []
    if pois:
        lines.append("названия: " + ", ".join(str(h.get("name")) for h in pois[:4] if h.get("name")))
    return _node("section", "АВТО", lines or ["результат без заметок"], goto="auto")


def _terrain_node(verdict):
    if isinstance(verdict, dict) and verdict and "class" not in verdict:
        try:
            from . import terrain as terrain_mod
            top = sorted(((k, float(v)) for k, v in verdict.items()
                          if isinstance(v, (int, float))), key=lambda kv: -kv[1])[:3]
        except Exception:  # noqa: BLE001
            top = []
        if top:
            return _node("section", "МЕСТНОСТЬ",
                         ["по фото: " + " · ".join(
                             f"{terrain_mod.RU.get(k, k)} {v * 100:.0f}%" for k, v in top)],
                         goto="terrain")
    if not verdict or not verdict.get("class"):
        return _node("section", "МЕСТНОСТЬ", ["нет данных", "откройте вкладку"], goto="terrain")
    from . import terrain as terrain_mod

    name = terrain_mod.RU.get(verdict.get("class")) or str(verdict.get("class"))
    p = verdict.get("p")
    lines = []
    if verdict.get("sure") is False:
        lines.append("предположение, не вердикт")
    lines.append(name + (f" · {float(p) * 100:.0f}%" if p is not None else ""))
    probs = verdict.get("probs") or {}
    if probs:
        top = sorted(probs.items(), key=lambda kv: -kv[1])[:3]
        lines.append(" · ".join(f"{terrain_mod.RU.get(k, k)} {v * 100:.0f}%" for k, v in top))
    elif verdict.get("second"):
        lines.append(f"альтернатива: {terrain_mod.RU.get(verdict['second'], verdict['second'])}")
    node = _node("section", "МЕСТНОСТЬ", lines, goto="terrain",
                 accent="warn" if verdict.get("sure") is False else None)
    node["children"].append(_node("note", name, ["вывод по фото"]))
    return node


def _weather_node(weather, places=None):
    w = weather or {}
    if not w:
        return _node("section", "ПОГОДА", ["нет данных", "нажмите «Определить погоду»"], goto="weather")
    temp = w.get("temperature") or {}
    cond = (w.get("weather") or {}).get("label") or "погода не определена"
    lines = [weather_photo.band5_text(temp.get("low"), temp.get("high")), cond]
    wind = w.get("wind") or {}
    if wind.get("defined"):
        lines.append(f"ветер {wind.get('beaufort_low')}–{wind.get('beaufort_high')} Бф")
    else:
        lines.append("ветер: мало признаков")
    season = (w.get("season") or {}).get("label")
    day = (w.get("daytime") or {}).get("label")
    if season or day:
        lines.append(" · ".join(x for x in (season, day) if x))
    node = _node("section", "ПОГОДА", lines, goto="weather", accent="warn")
    node["key"] = "weather"
    details = _place_nodes(places, _temp_badge(w))
    if not details:
        details = _weather_details(w)
    node["children"] = details
    return node


def _weather_details(w):
    """Если городов-кандидатов нет, раскрываем саму погоду по карточкам."""
    out = []
    cond = w.get("weather") or {}
    out.append(_node("note", "погода",
                     [str(cond.get("label") or "не определена")
                      + (f" · {float(cond['p']) * 100:.0f}%" if cond.get("p") is not None else "")],
                     goto="weather"))
    temp = w.get("temperature") or {}
    if temp.get("low") is not None:
        out.append(_node("note", "температура",
                         [weather_photo.band5_text(temp.get("low"), temp.get("high")),
                          f"точная {float(temp['low']):+.0f}…{float(temp['high']):+.0f} °C"],
                         accent="warn", goto="weather"))
    wind = w.get("wind") or {}
    if wind:
        if wind.get("defined"):
            txt = f"{wind.get('beaufort_low')}–{wind.get('beaufort_high')} Бф"
        else:
            txt = "мало признаков"
        out.append(_node("note", "ветер", [txt], goto="weather"))
    season = (w.get("season") or {}).get("label")
    day = (w.get("daytime") or {}).get("label")
    if season or day:
        out.append(_node("note", "время", [" · ".join(x for x in (season, day) if x)],
                         goto="weather"))
    return out


def _place_nodes(places, temp):
    """Страна → область → топ-3 города. Температура висит над каждым городом."""
    if not places:
        return []
    by_country = {}
    for p in places:
        try:
            float(p["lat"]), float(p["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        iso = str(p.get("iso") or "")
        c = by_country.setdefault(iso, {"name": p.get("country") or iso or "страна не определена",
                                        "p": 0.0, "places": []})
        c["places"].append(p)
        try:
            c["p"] = max(c["p"], float(p.get("p_country") or 0.0))
        except (TypeError, ValueError):
            pass
    for c in by_country.values():
        if c["p"] <= 0:
            c["p"] = min(1.0, sum(float(p.get("p") or 0.0) for p in c["places"]))

    countries = sorted(by_country.values(), key=lambda c: -c["p"])[:3]
    out = []
    for c in countries:
        if c["p"] <= 0:
            continue
        regions = {}
        for p in c["places"]:
            key = str(p.get("region") or p.get("admin1") or p.get("city") or "регион")
            r = regions.setdefault(key, {"p": 0.0, "places": []})
            r["places"].append(p)
            try:
                r["p"] += float(p.get("p") or 0.0)
            except (TypeError, ValueError):
                pass
        top_regions = sorted(regions.items(), key=lambda kv: -kv[1]["p"])[:2]
        region_nodes = []
        for rname, r in top_regions:
            cities = {}
            for p in r["places"]:
                key = str(p.get("city") or rname)
                old = cities.get(key)
                try:
                    val = float(p.get("p") or 0.0)
                except (TypeError, ValueError):
                    val = 0.0
                if old is None or val > old["p"]:
                    cities[key] = {"p": val, "lat": p.get("lat"), "lon": p.get("lon")}
            top_cities = sorted(cities.items(), key=lambda kv: -kv[1]["p"])[:3]
            if not top_cities:
                continue
            city_nodes = []
            for cname, cv in top_cities:
                url = (f"https://www.openstreetmap.org/#map=12/{float(cv['lat']):.4f}/{float(cv['lon']):.4f}"
                       if cv.get("lat") is not None else None)
                city_nodes.append(_node(
                    "city", cname, [], badge=_pct(cv["p"]),
                    accent="ok" if cv["p"] >= 0.5 else None,
                    temp=temp, url=url))
            region_nodes.append(_node(
                "region", rname, [], badge=_pct(r["p"]),
                accent="ok" if r["p"] >= 0.5 else None, children=city_nodes))
        if region_nodes:
            out.append(_node(
                "country", c["name"], [], badge=_pct(c["p"]),
                accent="ok" if c["p"] >= 0.5 else None, children=region_nodes))
    return out


def _result_nodes(result):
    out = []
    for country in result or []:
        regions = []
        for region in country.get("regions") or []:
            cities = []
            for city in region.get("cities") or []:
                url = None
                if city.get("lat") is not None and city.get("lon") is not None:
                    url = f"https://www.openstreetmap.org/#map=11/{float(city['lat']):.4f}/{float(city['lon']):.4f}"
                cities.append(_node("city", city.get("city") or "город", [], badge=_pct(city.get("p")),
                                    url=url))
            regions.append(_node("region", region.get("region") or "область", [],
                                 badge=_pct(region.get("p")), children=cities))
        out.append(_node("country", country.get("country") or "страна", [],
                         badge=_pct(country.get("p")), children=regions))
    return out


def _describe_node(rows):
    if not rows:
        return _node("section", "ЧТО НА ФОТО", ["нет данных", "откройте вкладку"], goto="describe")
    lines = []
    for r in list(rows)[:3]:
        streets = r.get("streets") or []
        name = ", ".join(streets) if streets else f"{r.get('lat', 0):.3f}, {r.get('lon', 0):.3f}"
        matched = r.get("matched")
        lines.append(f"{name}" + (f" · совпало {matched}" if matched else ""))
    return _node("section", "ЧТО НА ФОТО", lines, goto="describe")


def _street_node(rows):
    if not rows:
        return _node("section", "УЛИЦА", ["нет данных", "откройте вкладку"], goto="map")
    lines = []
    for r in list(rows)[:3]:
        lines.append(f"{r.get('label') or r.get('name') or 'объект'}"
                     + (f" · {int(r['dist_m'])} м" if r.get("dist_m") is not None else ""))
    return _node("section", "УЛИЦА", lines, goto="map")


def _similar_node(mapillary):
    items = (mapillary or {}).get("items") or []
    if not items:
        return _node("section", "ПОХОЖИЕ СНИМКИ", ["нет поиска", "Улица → Mapillary"], goto="map")
    lines = []
    for it in items[:3]:
        sim = it.get("sim")
        line = (f"{float(sim) * 100:.0f}%" if sim is not None else "похоже")
        if it.get("dist_m") is not None:
            line += f" · {it['dist_m']} м"
        if it.get("verdict"):
            line += f" · {it['verdict']}"
        lines.append(line)
    return _node("section", "ПОХОЖИЕ СНИМКИ", lines, goto="map")


def _cams_node(webcams):
    items = (webcams or {}).get("items") or []
    if not items:
        return _node("section", "КАМЕРЫ РЯДОМ", ["нет поиска", "Улица → камеры"], goto="map")
    lines = []
    for it in items[:3]:
        line = str(it.get("title") or "камера")
        if it.get("dist_m") is not None:
            line += f" · {it['dist_m']} м"
        if it.get("verdict"):
            line += f" · {it['verdict']}"
        lines.append(line)
    return _node("section", "КАМЕРЫ РЯДОМ", lines, goto="map")


def _photo_search_node(web_search):
    cands = (web_search or {}).get("candidates") or []
    if not cands:
        return _node("section", "ПОИСК ПО ФОТО", ["нет поиска", "Улица → поиск по фото"], goto="map")
    lines = []
    for c in cands[:3]:
        line = str(c.get("source") or "фото")
        if c.get("sim") is not None:
            line += f" · {float(c['sim']) * 100:.0f}%"
        lines.append(line)
    return _node("section", "ПОИСК ПО ФОТО", lines, goto="map")


def _overpass_node(rows):
    lines = []
    for r in (rows or [])[:3]:
        line = str(r.get("name") or r.get("label") or "объект")
        if r.get("dist_m") is not None:
            line += f" · {r['dist_m']} м"
        lines.append(line)
    if not lines:
        lines = ["нет данных", "Улица → Overpass"]
    return _node("section", "OVERPASS", lines, goto="map")


def _road_node(rows):
    if isinstance(rows, dict) and rows:
        top = sorted(((k, float(v)) for k, v in rows.items()
                      if isinstance(v, (int, float))), key=lambda kv: -kv[1])[:4]
        if top:
            return _node("section", "ДОРОГА",
                         ["по фото: " + " · ".join(f"{k} {v * 100:.0f}%" for k, v in top)],
                         goto="road")
    if not rows:
        return _node("section", "ДОРОГА", ["нет данных", "откройте вкладку"], goto="road")
    lines = []
    for r in list(rows)[:3]:
        lines.append(f"{r.get('name') or 'без названия'}"
                     + (f" · {r['dist_km']} км" if r.get("dist_km") is not None else ""))
    return _node("section", "ДОРОГА", lines, goto="road")


def _sun_node(terrain_verdict, sun_text=""):
    if sun_text:
        return _node("section", "СОЛНЦЕ И ТЕНЬ", [sun_text], goto="sun")
    if terrain_verdict and terrain_verdict.get("class"):
        from . import terrain as terrain_mod

        name = terrain_mod.RU.get(terrain_verdict.get("class")) or ""
        return _node("section", "СОЛНЦЕ И ТЕНЬ", ["рельеф: " + name, "проверьте тень на вкладке"], goto="sun")
    return _node("section", "СОЛНЦЕ И ТЕНЬ", ["нет данных", "откройте вкладку"], goto="sun")


def _ocr_node(tokens, overpass=None):
    if not tokens:
        return _node("section", "НАДПИСИ", ["ничего не распознано"])
    overpass = overpass or {}
    children = []
    for tok, _photos in list(tokens)[:4]:
        res = overpass.get(tok) or {}
        status = res.get("status")
        if status == "loading":
            badge, lines = "…", ["ищу в OpenStreetMap"]
        elif status == "ok":
            badge = str(res.get("count", 0))
            lines = [f"{x.get('name') or x.get('kind') or 'объект'} · {x.get('dist')} м"
                     for x in (res.get("names") or [])[:2]]
            if not lines:
                lines = [str(res.get("label") or "найдено")]
        elif status in ("empty", "skip"):
            badge, lines = "0", ["рядом не найдено"]
        elif status == "nopoint":
            badge, lines = "?", ["нужна точка для поиска"]
        elif status == "error":
            badge, lines = "!", ["Overpass не ответил"]
        else:
            badge, lines = "…", ["поиск не запускался"]
        poi = [_node("poi", x.get("name") or x.get("kind") or "объект",
                     [f"{x.get('kind') or ''} · {x.get('dist')} м".strip(" ·")],
                     url=(f"https://www.openstreetmap.org/#map=17/{x['lat']}/{x['lon']}"
                          if x.get("lat") is not None else None))
               for x in (res.get("names") or [])[:1]]
        children.append(_node("token", tok, lines, badge=badge,
                              accent="ok" if status == "ok" else None,
                              url=res.get("url"), children=poi))
    node = _node("section", "НАДПИСИ", [f"{len(tokens)} слов(а) с фото"], children=children)
    node["key"] = "ocr"
    return node


def _investigation_node(states, clusters):
    if not states:
        return None
    lines = [f"фото: {len(states)}", f"кластеров: {len(clusters)}"]
    if clusters:
        top = clusters[0]
        label = top.get("label") or "кандидат"
        lines.append(f"лучший: {label} · {top.get('photos')} фото")
    return _node("section", "РАССЛЕДОВАНИЕ", lines, goto="investigation")


def build(*, sess=None, weather=None, describe_rows=None, street_rows=None, road_rows=None,
          terrain_verdict=None, sun_text="", places=None, tokens=None, overpass=None,
          mapillary=None, webcams=None, web_search=None, place_result=None,
          street_open=False, states=None, clusters=None):
    """Возвращает корень дерева."""
    sess = sess or {}
    st = sess
    name = st.get("name") or "фото"
    root_lines = []
    pt = st.get("point") or {}
    if pt.get("lat") is not None:
        root_lines.append(f"{float(pt['lat']):.4f}, {float(pt['lon']):.4f}")
    exif = st.get("exif") or {}
    taken = (exif.get("taken") or {}).get("local")
    if taken:
        root_lines.append(str(taken).replace("T", " ")[:16])
    if not sess:
        root_lines = ["нет активного анализа"]
    root = _node("photo", name, root_lines, image=st.get("file"), goto="analyze")

    if places is None:
        places = ((st.get("clip") or {}).get("places") or [])
    # «Что на фото» и «Улица» — отдельные блоки
    what = _describe_node(describe_rows)
    # «Надписи» показываем только если распознавание реально что-то дало
    what["children"] = [_ocr_node(tokens, overpass)] if tokens else []
    analysis = _analysis_node(st, place_result)
    if places:
        analysis["children"] = _place_nodes(places, None) + analysis.get("children", [])
    sections = [analysis, what]
    auto_node = _auto_node(st.get("auto"))
    if auto_node:
        sections.append(auto_node)

    used = bool((mapillary or {}).get("items") or (webcams or {}).get("items")
                or (web_search or {}).get("candidates") or street_rows)
    street = _street_node(street_rows)
    if used:
        street["expandable"] = True
        street["open"] = bool(street_open)
        if street_open:
            street["children"] = [
                _similar_node(mapillary),
                _cams_node(webcams),
                _photo_search_node(web_search),
                _overpass_node(street_rows),
            ]
        else:
            filled = sum(bool(x) for x in ((mapillary or {}).get("items"), (webcams or {}).get("items"),
                                           (web_search or {}).get("candidates"), street_rows))
            street["lines"] = [f"заполнено блоков: {filled} из 4", "нажмите, чтобы раскрыть"]
            street["children"] = []
    else:
        street["lines"] = ["ничего не искали", "содержимое скрыто"]
        street["children"] = []
    sections.append(street)

    sections += [
        _weather_node(weather, places),
        _road_node(road_rows),
        _terrain_node(terrain_verdict),
        _sun_node(terrain_verdict, sun_text),
        _exif_node(st),
    ]
    inv = _investigation_node(states, clusters or [])
    if inv:
        sections.append(inv)
    root["children"] = sections
    return root


def build_investigation(states, clusters=None, tokens=None, overpass=None, place_result=None):
    """Один общий граф расследования: фото не расходятся по отдельным графам."""
    states = states or []
    root = _node("photo", "Расследование",
                 [f"{len(states)} фото", f"кластеров {len(clusters or [])}"],
                 image=(states[0].get("file") if states else None), goto="investigation")
    kids = []
    for c in (clusters or [])[:4]:
        try:
            coords = f"{float(c['lat']):.3f}, {float(c['lon']):.3f}"
        except (KeyError, TypeError, ValueError):
            coords = ""
        kids.append(_node("country", c.get("label") or "кандидат",
                          [f"{c.get('photos', 0)} фото", coords],
                          badge=str(c.get("photos", "")),
                          accent="ok" if (c.get("photos") or 0) >= 2 else None))
    for st in states[:8]:
        pt = st.get("point") or {}
        line = pt.get("label") or ("без точки" if not pt.get("lat") else "точка есть")
        kids.append(_node("note", st.get("name") or "фото", [line], image=st.get("file"),
                          goto="investigation"))
    place = _analysis_node({}, place_result) if place_result else None
    if place:
        kids.append(place)
    root["children"] = kids
    return root


# ------------------------------------------------------------------ раскладка
def measure(node, hgap=26):
    w, _h = SIZE.get(node["kind"], (190, 90))
    node["w"], node["h"] = w, _h
    if not node["children"]:
        node["_tw"] = float(w)
        return node["_tw"]
    need = sum(measure(c, hgap) for c in node["children"]) + hgap * (len(node["children"]) - 1)
    node["_tw"] = max(float(w), need)
    return node["_tw"]


def place(node, left=0.0, depth=0, vgap=150.0, hgap=26):
    node["x"] = left + node["_tw"] / 2.0
    node["y"] = float(depth * vgap)
    cursor = left
    for c in node["children"]:
        place(c, cursor, depth + 1, vgap, hgap)
        cursor += c["_tw"] + hgap


def flatten(node, out=None):
    out = [] if out is None else out
    out.append(node)
    for c in node["children"]:
        flatten(c, out)
    return out


def _shift(node, dx):
    node["x"] += dx
    for c in node["children"]:
        _shift(c, dx)


def _depths(root):
    levels = {}
    stack = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        levels.setdefault(depth, []).append(node)
        for c in node["children"]:
            stack.append((c, depth + 1))
    return levels


def layout_many(roots, gap=150, hgap=26, vgap=54):
    """Несколько независимых графов друг под другом: между ними нет связей."""
    trees = [layout(r, hgap, vgap) for r in roots if r]
    if not trees:
        return layout(_node("photo", "нет фото", []), hgap, vgap) | {"trees": []}
    width = max(d["width"] for d in trees)
    y = 0.0
    nodes = []
    for data in trees:
        dx = (width - data["width"]) / 2.0
        for n in data["nodes"]:
            n["x"] += dx
            n["y"] += y
        data["offset_y"] = y
        nodes += data["nodes"]
        y += data["height"] + gap
    return {"nodes": nodes, "trees": trees, "width": width, "height": y - gap,
            "root": roots[0], "root_x": roots[0]["x"],
            "top_width": max(d["top_width"] for d in trees)}


def layout(root, hgap=26, vgap=54):
    """Сверху вниз, но с овальным силуэтом.

    Фото — в вершине. Ряд разделов идёт дугой (края выше центра), а ветка погоды
    растягивается шире ряда и центрируется: сверху узко, в середине широко,
    снизу снова уже — получается овал, а не прямоугольная сетка.
    """
    measure(root, hgap)
    levels = _depths(root)
    ys, y = {}, 0.0
    for depth in sorted(levels):
        ys[depth] = y
        y += max(n["h"] for n in levels[depth]) + (vgap + 26 if depth == 0 else vgap)

    def put(node, left, depth):
        node["x"] = left + node["_tw"] / 2.0
        node["y"] = ys[depth]
        cursor = left
        for c in node["children"]:
            put(c, cursor, depth + 1)
            cursor += c["_tw"] + hgap

    put(root, 0.0, 0)

    # овальный силуэт: края рядов поднимаются, ряд из 5 блоков выгибается дугой
    for depth, level in levels.items():
        if depth == 0 or len(level) < 2:
            continue
        xs = [n["x"] for n in level]
        cx0 = (min(xs) + max(xs)) / 2.0
        half = max(abs(x - cx0) for x in xs) or 1.0
        arc = 34.0 if depth == 1 else 22.0
        for n in level:
            n["y"] -= arc * (abs(n["x"] - cx0) / half) ** 2

    nodes = flatten(root)
    min_x = min(n["x"] - n["w"] / 2 for n in nodes)
    max_x = max(n["x"] + n["w"] / 2 for n in nodes)
    # фото — по центру овала: слева и справа одинаковый запас
    cx = root["x"]
    half = max(cx - min_x, max_x - cx)
    for n in nodes:
        n["x"] += half - cx
    width = 2 * half
    height = max(n["y"] + n["h"] for n in nodes)
    kids = root.get("children") or []
    top_width = (sum(c["_tw"] for c in kids) + hgap * (len(kids) - 1)) if kids else root["w"]
    return {"nodes": nodes, "width": width, "height": height, "root": root,
            "top_width": top_width, "root_x": root["x"]}
