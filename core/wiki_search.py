"""Поиск по координатам: фото с геометками на Wikimedia Commons и картинки статей Википедии рядом с точкой.

В отличие от Google и Яндекса, это не поиск по фото: мы спрашиваем «какие снимки и статьи есть вокруг этой точки» и
сравниваем их с вашим фото. Зато у каждой находки уже есть точные координаты и страница-источник (файл на Commons или
статья). Запросы идут через общий безопасный загрузчик (`web_search._fetch`: проверка адреса, прокси, офлайн-режим).
"""
import json
import math
import re
import threading
import time
from urllib.parse import urlencode

from . import logbus

log = logbus.get("wiki")

_BAD_MIME = ("image/svg+xml", "image/tiff", "image/x-xcf")


_API_LOCK = threading.Lock()
_API_LAST = [0.0]


def _api(host: str, params: dict) -> dict:
    """Запрос к API Wikimedia: не чаще ~3 запросов в секунду на всех и повтор с ожиданием при 429/503
    (иначе при обходе десятков городов сервер отвечает «Too Many Requests» и города выглядят «без фото»)."""
    from .web_search import WebSearchError, _fetch

    url = f"https://{host}/w/api.php?" + urlencode(dict(params, format="json", formatversion="2"))
    last = None
    for attempt in range(4):
        with _API_LOCK:
            wait = 0.35 - (time.time() - _API_LAST[0])
            if wait > 0:
                time.sleep(wait)
            _API_LAST[0] = time.time()
        try:
            data = _fetch(url, 2_000_000)[0]
            return json.loads(data.decode("utf-8", "replace"))
        except WebSearchError as e:
            last = e
            if not any(code in str(e) for code in ("429", "503")):
                raise
        time.sleep(2.0 * (attempt + 1))
    raise last


def clean_title(t: str) -> str:
    """«File:Амурская_область,г.Благовещенск,ул.Ленина,122.JPG» → «Амурская область, г.Благовещенск, ул.Ленина, 122»."""
    t = re.sub(r"^(?:File|Файл):", "", t or "", flags=re.I)
    t = re.sub(r"\.(?:jpe?g|png|webp|gif|tiff?)$", "", t, flags=re.I).replace("_", " ")
    return re.sub(r"\s*,\s*", ", ", t).strip()


def commons_near(lat: float, lon: float, radius: int = 1500, limit: int = 40) -> list:
    """Файлы Wikimedia Commons с координатами рядом с точкой: [{img, page, lat, lon, title}]."""
    j = _api("commons.wikimedia.org", {
        "action": "query", "generator": "geosearch", "ggscoord": f"{lat}|{lon}",
        "ggsradius": int(min(max(radius, 10), 10000)), "ggslimit": limit, "ggsnamespace": 6,
        "prop": "imageinfo|coordinates", "iiprop": "url|mime", "iiurlwidth": 500, "colimit": limit})
    out = []
    for p in (j.get("query") or {}).get("pages") or []:
        ii = (p.get("imageinfo") or [{}])[0]
        co = (p.get("coordinates") or [{}])[0]
        mime = str(ii.get("mime", ""))
        thumb = ii.get("thumburl") or ii.get("url")
        if not thumb or not mime.startswith("image/") or mime in _BAD_MIME or "lat" not in co:
            continue
        out.append({"img": thumb, "page": ii.get("descriptionurl") or "", "lat": co["lat"], "lon": co["lon"],
                    "title": clean_title(p.get("title", "")), "src": "Wikimedia Commons"})
    return out


def wikipedia_near(lat: float, lon: float, radius: int = 2000, limit: int = 30, lang: str = "ru") -> list:
    """Статьи Википедии с картинкой рядом с точкой: [{img, page, lat, lon, title}]."""
    j = _api(f"{lang}.wikipedia.org", {
        "action": "query", "generator": "geosearch", "ggscoord": f"{lat}|{lon}",
        "ggsradius": int(min(max(radius, 10), 10000)), "ggslimit": limit,
        "prop": "coordinates|pageimages|info", "piprop": "thumbnail", "pithumbsize": 500, "inprop": "url", "colimit": limit})
    out = []
    for p in (j.get("query") or {}).get("pages") or []:
        th = (p.get("thumbnail") or {}).get("source")
        co = (p.get("coordinates") or [{}])[0]
        if th and "lat" in co:
            out.append({"img": th, "page": p.get("fullurl", ""), "lat": co["lat"], "lon": co["lon"],
                        "title": p.get("title", ""), "src": "Википедия", "article": True})
    return out


def nearby(anchors: list, say=None) -> tuple:
    """anchors: [{lat, lon, radius, label}]. Возвращает (items, notes): объединённый список без повторов и заметки
    (заметка бывает только если сервер не ответил — «нет фото» и «ошибка» различаются)."""
    say = say or (lambda m, f=None: None)
    seen, items, notes = set(), [], []
    for k, a in enumerate(anchors):
        say(f"Википедия/Commons: ищу рядом с точкой {k + 1}/{len(anchors)}…", 0.3)
        got, failed = 0, 0
        for fn in (commons_near, wikipedia_near):
            try:
                for it in fn(a["lat"], a["lon"], a.get("radius", 1500)):
                    if it["img"] not in seen:
                        seen.add(it["img"])
                        items.append(it)
                        got += 1
            except Exception as e:  # noqa: BLE001
                failed += 1
                log.warning("%s: %s", fn.__name__, (str(e).splitlines() or [""])[0][:120])
        log.info("рядом с %.4f, %.4f (%s): найдено %d", a["lat"], a["lon"], a.get("label", ""), got)
        if failed == 2 and not got:
            notes.append(f"Википедия/Commons не ответили для «{a.get('label') or 'точки'}» — повторите позже.")
    return items, notes


def far_enough(a: tuple, b: tuple, meters: float = 300) -> bool:
    """True, если точки a и b (lat, lon) дальше друг от друга, чем meters."""
    dy = (a[0] - b[0]) * 111_000
    dx = (a[1] - b[1]) * 111_000 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy) > meters
