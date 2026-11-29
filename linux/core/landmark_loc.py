"""Здание на фото → само здание и точка, откуда сделан снимок.

1. Какое это здание. Либо вы даёте ссылку или название (Википедия, Wikidata, Commons, OpenStreetMap, Google Maps,
   просто «широта, долгота»), либо программа сама: берёт статьи Википедии с фото рядом с центром поиска и сверяет
   их главные фото с вашим (нейросеть MegaLoc + совпадение ключевых точек SIFT).
2. Откуда снято. У здания известны координаты, а у снимков вокруг него (Wikimedia Commons, Mapillary) — места, где они
   сделаны. Ваше фото сверяется с ними тем же способом; лучшее совпадение показывает точку съёмки.
Совпавшие ключевые точки SIFT — почти доказательство; одно сходство нейросети — только подсказка.
"""
import hashlib
import re
import time
from urllib.parse import unquote

import numpy as np
import requests

from . import logbus, mapillary, wiki_search
from .paths import CACHE_DIR

log = logbus.get("landmark_loc")
UA = {"User-Agent": "GRASINT/1.0 (personal research tool)"}
DIR = CACHE_DIR / "landmark_loc"


class Cancelled(Exception):
    pass


# ------------------------------------------------------------- цель ----
def _num(s):
    return float(s.replace(",", "."))


def parse_coords(text):
    """Координаты из ссылки или текста: Google Maps (@lat,lon, !3d!4d, q=), OSM (#map=z/lat/lon), «lat, lon»."""
    t = unquote(text or "")
    for rx in (r"@(-?\d{1,2}\.\d+),(-?\d{1,3}\.\d+)", r"!3d(-?\d{1,2}\.\d+)!4d(-?\d{1,3}\.\d+)",
               r"mlat=(-?\d{1,2}\.\d+)&mlon=(-?\d{1,3}\.\d+)", r"#map=\d+/(-?\d{1,2}\.\d+)/(-?\d{1,3}\.\d+)",
               r"[?&](?:q|ll|query|center)=(-?\d{1,2}\.\d+),\s*(-?\d{1,3}\.\d+)",
               r"^\s*(-?\d{1,2}[.,]\d+)\s*[,; ]\s*(-?\d{1,3}[.,]\d+)\s*$"):
        m = re.search(rx, t)
        if m:
            la, lo = _num(m.group(1)), _num(m.group(2))
            if -90 <= la <= 90 and -180 <= lo <= 180:
                return la, lo
    return None


def _get(url, params=None, timeout=20):
    r = requests.get(url, params=params, headers=UA, timeout=timeout)
    r.raise_for_status()
    return r


def _wiki_title(host, title):
    j = _get(f"https://{host}/w/api.php", {
        "action": "query", "format": "json", "formatversion": "2", "titles": title, "redirects": 1,
        "prop": "coordinates|pageimages", "piprop": "thumbnail", "pithumbsize": 900, "colimit": 1}).json()
    for p in (j.get("query") or {}).get("pages") or []:
        co = (p.get("coordinates") or [None])[0]
        if co:
            return {"name": p.get("title", title), "lat": co["lat"], "lon": co["lon"],
                    "thumb": (p.get("thumbnail") or {}).get("source"), "src": host.split(".")[0] + ".wikipedia"}
    return None


def _wiki_search(query):
    for lang in ("ru", "en"):
        try:
            j = _get(f"https://{lang}.wikipedia.org/w/api.php", {
                "action": "query", "format": "json", "formatversion": "2", "list": "search", "srsearch": query,
                "srlimit": 5}).json()
        except (requests.RequestException, ValueError):
            continue
        for h in (j.get("query") or {}).get("search") or []:
            try:
                got = _wiki_title(f"{lang}.wikipedia.org", h["title"])
            except (requests.RequestException, ValueError):
                got = None
            if got:
                return got
    return None


def _osm_object(kind, oid, url):
    from . import overpass

    els = overpass.fetch(f"[out:json][timeout:25];{kind}({oid});out center tags;", url, attempts=1, timeout=35,
                         use_mirrors=True)
    for el in els:
        c = overpass._center(el)
        if c:
            t = el.get("tags", {})
            return {"name": t.get("name") or t.get("name:ru") or f"OSM {kind} {oid}", "lat": c[0], "lon": c[1],
                    "thumb": None, "src": "OpenStreetMap"}
    return None


def resolve(text, overpass_url="https://overpass-api.de/api/interpreter"):
    """Ссылка / название / координаты → {'name','lat','lon','thumb','src'} или None."""
    t = (text or "").strip()
    if not t:
        return None
    m = re.search(r"https?://([a-z\-]+)\.(?:m\.)?wikipedia\.org/wiki/([^#?\s]+)", t)
    if m:
        got = _wiki_title(f"{m.group(1)}.wikipedia.org", unquote(m.group(2)).replace("_", " "))
        if got:
            return got
    m = re.search(r"wikidata\.org/(?:wiki|entity)/(Q\d+)", t)
    if m:
        j = _get("https://www.wikidata.org/w/api.php", {"action": "wbgetentities", "ids": m.group(1), "format": "json",
                                                          "props": "claims|labels", "languages": "ru|en"}).json()
        e = (j.get("entities") or {}).get(m.group(1)) or {}
        try:
            v = e["claims"]["P625"][0]["mainsnak"]["datavalue"]["value"]
            lab = e.get("labels") or {}
            return {"name": (lab.get("ru") or lab.get("en") or {}).get("value", m.group(1)), "lat": v["latitude"],
                    "lon": v["longitude"], "thumb": None, "src": "Wikidata"}
        except (KeyError, IndexError, TypeError):
            pass
    m = re.search(r"commons\.wikimedia\.org/wiki/((?:File|Файл|Category):[^#?\s]+)", t)
    if m:
        title = unquote(m.group(1)).replace("_", " ")
        j = _get("https://commons.wikimedia.org/w/api.php", {
            "action": "query", "format": "json", "formatversion": "2", "titles": title, "prop": "coordinates|imageinfo",
            "iiprop": "url", "iiurlwidth": 900}).json()
        for p in (j.get("query") or {}).get("pages") or []:
            co = (p.get("coordinates") or [None])[0]
            if co:
                ii = (p.get("imageinfo") or [{}])[0]
                return {"name": wiki_search.clean_title(p.get("title", "")), "lat": co["lat"], "lon": co["lon"],
                        "thumb": ii.get("thumburl"), "src": "Commons"}
    m = re.search(r"openstreetmap\.org/(node|way|relation)/(\d+)", t)
    if m:
        got = _osm_object(m.group(1), m.group(2), overpass_url)
        if got:
            return got
    c = parse_coords(t)
    if c:
        return {"name": f"{c[0]:.5f}, {c[1]:.5f}", "lat": c[0], "lon": c[1], "thumb": None, "src": "координаты"}
    if not re.match(r"https?://", t):
        return _wiki_search(t)
    return None


# ----------------------------------------------------------- сравнение ----
def _save(url, tag):
    """Скачивает картинку в кэш; None при ошибке."""
    DIR.mkdir(parents=True, exist_ok=True)
    f = DIR / (hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()[:20] + ".jpg")
    if f.exists() and f.stat().st_size > 500:
        return str(f)
    try:
        r = requests.get(url, headers=UA, timeout=25)
        r.raise_for_status()
        f.write_bytes(r.content)
        return str(f)
    except Exception as e:  # noqa: BLE001
        log.debug("%s: картинка не скачалась: %s", tag, str(e)[:100])
        return None


class _Embedder:
    """MegaLoc, а если он недоступен — вектор GeoCLIP (как в поиске по Mapillary)."""

    def __init__(self, cfg, get_locator, say):
        from . import matcher, netcfg

        self.m = None
        if matcher.available():
            say("Загружаю нейросеть сравнения MegaLoc…", 0.04)
            if matcher.load(cfg.get("device", "cpu"), cfg.get("threads", 0), netcfg.model_dir(cfg), None):
                self.m = matcher
        self.loc = None if self.m else get_locator()
        if self.loc is not None and not self.loc.loaded:
            self.loc.load()
        self.name = "MegaLoc" if self.m else "GeoCLIP"

    def emb(self, path):
        try:
            if self.m:
                return self.m.encode(path)
            return self.loc._encode_image(path)
        except Exception as e:  # noqa: BLE001
            log.debug("вектор не посчитан для %s: %s", path, str(e)[:100])
            return None


def _rank(embedder, photo, items, tag, progress, lo, hi, cancel, key="file", refine=8):
    """Сходство с каждым снимком, затем SIFT у лучших. Возвращает items по убыванию (inliers, sim)."""
    ref = embedder.emb(photo)
    if ref is None:
        raise RuntimeError("Не удалось посчитать вектор вашего фото.")
    for i, it in enumerate(items):
        if cancel and cancel.is_set():
            raise Cancelled()
        e = embedder.emb(it[key])
        it["sim"] = float(np.dot(ref, e)) if e is not None else -1.0
        progress(f"{tag}: сравниваю {i + 1} из {len(items)}", lo + (hi - lo) * 0.7 * (i + 1) / len(items))
    items.sort(key=lambda x: -x["sim"])
    for i, it in enumerate(items[:refine]):
        if cancel and cancel.is_set():
            raise Cancelled()
        it["inliers"] = mapillary.sift_inliers(photo, it[key])
        progress(f"{tag}: уточняю {i + 1} из {min(refine, len(items))}", lo + (hi - lo) * (0.7 + 0.3 * (i + 1) / min(refine, len(items))))
    items.sort(key=lambda x: (-(x.get("inliers") or 0), -x["sim"]))
    return items


def _verdict(it):
    n = it.get("inliers")
    if n is not None and n >= mapillary.MIN_SAME:
        return "то же место", 0.95
    if n is not None and n >= mapillary.MIN_LIKELY:
        return "вероятно то же", 0.7
    return "похоже, но не подтверждено", 0.3


def _dist_m(a, b):
    import math
    return math.hypot((a[0] - b[0]) * 110574, (a[1] - b[1]) * 111320 * math.cos(math.radians(a[0])))


def locate(photo, center, radius_km, link, cfg, get_locator, progress=None, cancel=None):
    """{'building': {...}, 'verdict', 'conf', 'camera': {...}|None, 'refs': [...], 'secs'}"""
    progress = progress or (lambda m, f=None: None)
    t0 = time.time()
    embedder = _Embedder(cfg, get_locator, progress)
    url = cfg.get("overpass_url", "https://overpass-api.de/api/interpreter")

    # ---- 1. здание ----
    target, ev = None, None
    if (link or "").strip():
        progress("Разбираю ссылку…", 0.1)
        target = resolve(link, url)
        if not target:
            raise RuntimeError("Не получилось понять ссылку: нужна статья Википедии, Wikidata, Commons, объект OpenStreetMap, "
                               "ссылка Google Maps с координатами или «широта, долгота».")
        if target.get("thumb"):
            f = _save(target["thumb"], "здание")
            if f:
                one = _rank(embedder, photo, [{"file": f, "name": target["name"]}], "Здание", progress, 0.12, 0.2, cancel, refine=1)
                ev = one[0]
    else:
        if not center:
            raise RuntimeError("Нужен центр поиска (город или точка из анализа) либо ссылка на здание.")
        progress("Ищу достопримечательности рядом…", 0.1)
        from . import landmarks

        cands = landmarks._wiki_places(center[0], center[1], min(radius_km, 10) * 1000, cancel, limit=50, thumb=800)
        if not cands:
            raise RuntimeError("Рядом с центром нет статей Википедии с фото. Увеличьте радиус или дайте ссылку на здание.")
        for i, c in enumerate(cands):
            if cancel and cancel.is_set():
                raise Cancelled()
            c["file"] = _save(c["thumb"], c["name"])
            progress(f"Скачиваю фото достопримечательностей: {i + 1} из {len(cands)}", 0.12 + 0.12 * (i + 1) / len(cands))
        cands = [c for c in cands if c.get("file")]
        if not cands:
            raise RuntimeError("Фото достопримечательностей не скачались: проверьте интернет.")
        ranked = _rank(embedder, photo, cands, "Здание", progress, 0.24, 0.45, cancel)
        ev = ranked[0]
        target = {"name": ev["name"], "lat": ev["lat"], "lon": ev["lon"], "thumb": ev["thumb"], "src": "Википедия"}
    verdict, conf = _verdict(ev) if ev else ("по ссылке (фото не сверялось)", 0.5)
    if ev and not link and conf < 0.6:
        # не нашли: честно говорим, что здание не узнано
        return {"building": None, "verdict": "здание не узнано", "conf": 0.0, "camera": None, "refs": [],
                "tried": [{"name": c["name"], "sim": c["sim"], "inliers": c.get("inliers")} for c in ranked[:3]],
                "engine": embedder.name, "secs": time.time() - t0}
    building = {**target, "image": ev.get("file") if ev else None, "sim": ev.get("sim") if ev else None,
                "inliers": ev.get("inliers") if ev else None}

    # ---- 2. откуда снято ----
    progress("Ищу снимки вокруг здания…", 0.5)
    refs = []
    try:
        for it in wiki_search.commons_near(target["lat"], target["lon"], 400, 60):
            f = _save(it["img"], "commons")
            if f:
                refs.append({"file": f, "lat": it["lat"], "lon": it["lon"], "title": it["title"], "src": "Wikimedia Commons",
                             "page": it.get("page", "")})
    except Exception as e:  # noqa: BLE001
        log.warning("Commons: %s", (str(e).splitlines() or [""])[0][:120])
    token = cfg.get("mapillary_token")
    if token:
        try:
            items = mapillary.download(mapillary.search_images(token, target["lat"], target["lon"], 250, 80))
            for it in items:
                refs.append({"file": it["file"], "lat": it["lat"], "lon": it["lon"], "title": f"Mapillary {it['id']}",
                             "src": "Mapillary", "compass": it.get("compass")})
        except Exception as e:  # noqa: BLE001
            log.warning("Mapillary: %s", (str(e).splitlines() or [""])[0][:120])
    camera, top = None, []
    if refs:
        ranked = _rank(embedder, photo, refs, "Снимки вокруг", progress, 0.6, 0.95, cancel, refine=10)
        top = ranked[:3]
        best = ranked[0]
        v, c = _verdict(best)
        if c >= 0.7:
            camera = {"lat": best["lat"], "lon": best["lon"], "verdict": v, "inliers": best.get("inliers"),
                      "sim": best["sim"], "src": best["src"], "title": best["title"], "image": best["file"],
                      "dist_to_building": round(_dist_m((best["lat"], best["lon"]), (target["lat"], target["lon"])))}
    progress("Готово", 1.0)
    return {"building": building, "verdict": verdict, "conf": conf, "camera": camera,
            "refs": [{"lat": r["lat"], "lon": r["lon"], "src": r["src"], "sim": r["sim"], "inliers": r.get("inliers"),
                      "image": r["file"], "title": r["title"]} for r in top],
            "engine": embedder.name, "n_refs": len(refs), "secs": time.time() - t0}
