"""Публичные камеры рядом с точкой и проверка: видит ли камера то же, что на вашем снимке.

Источники — только открытые каталоги:
  • OSM: объекты со ссылкой на публичную камеру (теги contact:webcam / webcam) и камеры на карте (man_made=surveillance
    с пометкой public/webcam) — без картинки, но с местом;
  • Windy Webcams API (бесплатный ключ, api.windy.com/keys): публичные камеры и их свежий кадр.
Незащищённые чужие камеры и «поисковики открытых камер» не используются.
Плюс открытые снимки мест из Wikimedia Commons (не камеры, но по ним тоже видно, то ли это место).

Сравнение кадра камеры с вашим снимком — те же два метода, что для Mapillary: сходство эмбеддингов StreetCLIP и
совпадение ключевых точек SIFT. Погода и время суток на кадре и на снимке разные, поэтому «не нашлось» не значит
«камеры нет», а «найдено» — повод открыть ссылку и проверить глазами.
"""
import re

import numpy as np
import requests

from . import logbus, mapillary, overpass
from .paths import CACHE_DIR

log = logbus.get("webcams")
CAM_DIR = CACHE_DIR / "webcams"
CAM_DIR.mkdir(exist_ok=True)
WINDY = "https://api.windy.com/webcams/api/v3/webcams"
STRONG = ("камера видит то же место", "вероятно то же место", "снимок показывает то же место")
IMG_RX = re.compile(r"\.(jpe?g|png|webp)(\?|$)", re.I)


class WebcamError(RuntimeError):
    pass


def osm_cameras(lat, lon, radius_m, url):
    a = f"(around:{int(radius_m)},{lat:.6f},{lon:.6f})"
    q = ("[out:json][timeout:60];(" f'nwr["contact:webcam"]{a};nwr["webcam"]{a};'
         f'node["man_made"="surveillance"]["surveillance"="public"]{a};'
         f'node["man_made"="surveillance"]["surveillance:type"="webcam"]{a};);out center tags 200;')
    els = overpass.fetch(q, url, attempts=2, timeout=90)
    out = []
    for el in els:
        c = overpass._center(el)
        if not c:
            continue
        t = el.get("tags", {})
        link = t.get("contact:webcam") or t.get("webcam") or ""
        out.append({"source": "OSM", "id": f"osm{(el.get('type') or 'x')[0]}{el.get('id')}",
                    "title": t.get("name") or ("публичная камера (ссылка в OSM)" if link else "камера на карте OSM"),
                    "lat": c[0], "lon": c[1], "dist_m": round(mapillary._dist_m(lat, lon, c[0], c[1])),
                    "link": link, "image": link if IMG_RX.search(link) else ""})
    log.info("OSM: камер рядом %d", len(out))
    return out


def windy_cameras(key, lat, lon, radius_km):
    if not key:
        return []
    r = requests.get(WINDY, params={"nearby": f"{lat:.5f},{lon:.5f},{int(min(max(radius_km, 1), 250))}",
                                    "include": "images,location,urls", "limit": 50, "lang": "en"},
                     headers={"x-windy-api-key": key}, timeout=30)
    if r.status_code in (401, 403):
        raise WebcamError("Windy отклонил ключ — проверьте ключ Windy Webcams в Настройках.")
    r.raise_for_status()
    out = []
    for w in r.json().get("webcams", []):
        loc = w.get("location") or {}
        if loc.get("latitude") is None or loc.get("longitude") is None:
            continue
        cur = (w.get("images") or {}).get("current") or {}
        out.append({"source": "Windy", "id": f"windy{w.get('webcamId')}", "title": w.get("title") or "камера Windy",
                    "lat": loc["latitude"], "lon": loc["longitude"],
                    "dist_m": round(mapillary._dist_m(lat, lon, loc["latitude"], loc["longitude"])),
                    "link": (w.get("urls") or {}).get("detail") or "", "image": cur.get("preview") or cur.get("thumbnail") or ""})
    log.info("Windy: камер рядом %d", len(out))
    return out


COMMONS = "https://commons.wikimedia.org/w/api.php"


def commons_photos(lat, lon, radius_m, limit=30):
    """Фото с координатами из Wikimedia Commons (открытый каталог, ключ не нужен): это не камеры, а снимки мест —
    они показывают, как место выглядело, и позволяют сверить вид с вашим фото."""
    r = requests.get(COMMONS, params={
        "action": "query", "format": "json", "generator": "geosearch", "ggscoord": f"{lat:.6f}|{lon:.6f}",
        "ggsradius": int(min(max(radius_m, 10), 10000)), "ggslimit": limit, "ggsnamespace": 6,
        "prop": "imageinfo|coordinates", "iiprop": "url", "iiurlwidth": 800, "colimit": 1},
        headers={"User-Agent": "GRASINT/1.0 (personal research tool)"}, timeout=30)
    r.raise_for_status()
    out = []
    for p in (r.json().get("query") or {}).get("pages", {}).values():
        ii = (p.get("imageinfo") or [{}])[0]
        co = (p.get("coordinates") or [{}])[0]
        url = ii.get("thumburl") or ii.get("url") or ""
        if not url or co.get("lat") is None or not IMG_RX.search(url):
            continue
        out.append({"source": "Wikimedia Commons", "id": f"wm{p.get('pageid')}", "kind": "photo",
                    "title": (p.get("title") or "фото").replace("File:", "")[:70], "lat": co["lat"], "lon": co["lon"],
                    "dist_m": round(mapillary._dist_m(lat, lon, co["lat"], co["lon"])),
                    "link": ii.get("descriptionurl") or url, "image": url})
    log.info("Commons: фото рядом %d", len(out))
    return out


def _download(it):
    f = CAM_DIR / f"{it['id']}.jpg"
    try:
        r = requests.get(it["image"], timeout=30, headers={"User-Agent": "GRASINT/1.0"})
        r.raise_for_status()
        if "image" not in r.headers.get("Content-Type", "image"):
            return None
        f.write_bytes(r.content)
        return str(f)
    except Exception as e:  # noqa: BLE001
        log.debug("кадр %s не скачался: %s", it["id"], e)
        return None


def verdict(sim, inliers) -> str:
    if inliers >= mapillary.MIN_SAME or (inliers >= mapillary.MIN_LIKELY and sim >= 0.8):
        return STRONG[0]
    if inliers >= mapillary.MIN_LIKELY:
        return STRONG[1]
    return "другой вид"


def check(photo, lat, lon, radius_km, windy_key, overpass_url, locator, street="", on_progress=None, commons=True,
          max_compare=40):
    """Ищет камеры и сравнивает их кадры со снимком. Возвращает словарь результата (годится для истории)."""
    def prog(m, f=0.0):
        if on_progress:
            on_progress(m, f)

    notes, items = [], []
    prog("Ищу камеры в OSM…", 0.05)
    try:
        items += osm_cameras(lat, lon, radius_km * 1000, overpass_url)
    except overpass.OverpassError as e:
        notes.append(f"OSM не ответил ({e})")
    prog("Ищу камеры в каталоге Windy…", 0.2)
    if windy_key:
        try:
            items += windy_cameras(windy_key, lat, lon, radius_km)
        except WebcamError:
            raise
        except requests.RequestException as e:
            notes.append(f"Windy не ответил ({e.__class__.__name__})")
    else:
        notes.append("ключ Windy Webcams не указан — искали только в OSM (Настройки → Автоматизация)")
    if commons:
        prog("Ищу снимки места в Wikimedia Commons…", 0.3)
        try:
            items += commons_photos(lat, lon, min(radius_km, 10) * 1000)
        except requests.RequestException as e:
            notes.append(f"Commons не ответил ({e.__class__.__name__})")
    items.sort(key=lambda x: x["dist_m"])

    with_img = [it for it in items if it["image"]][:max_compare]  # сверка тяжёлая: не больше max_compare кадров
    if with_img:
        if not locator.loaded:
            prog("Загружаю модель…", 0.3)
            locator.load()
        ref = locator.image_embedding(photo)
        for i, it in enumerate(with_img):
            prog(f"Сравниваю кадр камеры: {i + 1}/{len(with_img)}", 0.35 + 0.6 * i / len(with_img))
            it["file"] = _download(it)
            if not it["file"]:
                it["verdict"], it["sim"], it["inliers"] = "кадр не получен", None, None
                continue
            try:
                it["sim"] = float(np.dot(ref, locator._encode_image(it["file"])))
            except Exception as e:  # noqa: BLE001
                log.debug("кадр %s не обработан: %s", it["id"], e)
                it["sim"] = -1.0
            it["inliers"] = mapillary.sift_inliers(photo, it["file"])
            it["verdict"] = verdict(it["sim"], it["inliers"])
            if it.get("kind") == "photo" and it["verdict"] == STRONG[0]:
                it["verdict"] = STRONG[2]
    for it in items:
        it.setdefault("verdict", "кадра нет — только место")
    # снимки места из Commons показываем, только если они совпали с вашим: «другой вид · схожесть 0%» — не результат
    n_photos = sum(1 for it in items if it.get("kind") == "photo")
    items = [it for it in items if it.get("kind") != "photo" or it["verdict"] in STRONG]
    n_photos -= sum(1 for it in items if it.get("kind") == "photo")      # сколько отброшено как несовпавшие
    items.sort(key=lambda x: (x["verdict"] not in STRONG, -(x.get("inliers") or 0), x["dist_m"]))

    strong = [it for it in items if it["verdict"] in STRONG]
    cam = next((it for it in strong if it.get("kind") != "photo"), None)
    pic = next((it for it in strong if it.get("kind") == "photo"), None)
    found = cam or pic
    st = street or "улица не определена (включите определение адреса в Настройках)"
    if cam:
        summary = (f"Публичная камера найдена: {cam['title']} ({cam['source']}, {cam['dist_m']} м от точки) — "
                   f"{cam['verdict']}. Откройте ссылку и сравните вид глазами.")
    elif pic:
        summary = (f"Публичная камера не найдена, но в {pic['source']} есть снимок этого места: {pic['title']} "
                   f"({pic['dist_m']} м от точки) — {pic['verdict']}. Предполагаемая улица: {st}.")
    elif items:
        summary = (f"Публичная камера не найдена: рядом найдено камер: {len(items)}, но ни одна не видит то же, что на снимке. "
                   f"Предполагаемая улица: {st}.")
    else:
        extra = f" Снимков места в Commons рядом: {n_photos}, но ни один не совпал с вашим — не показываю." if n_photos > 0 else ""
        summary = f"Публичных камер рядом нет.{extra} Предполагаемая улица: {st}."
    prog("Готово", 1.0)
    return {"lat": lat, "lon": lon, "radius_km": radius_km, "items": items, "found": bool(found), "summary": summary,
            "notes": notes, "street": street}
