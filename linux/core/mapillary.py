"""Автопоиск похожих уличных снимков Mapillary вокруг точки (шаг 2, полуавтомат).

1. API Mapillary v4 отдаёт снимки в квадрате вокруг точки (нужен бесплатный токен разработчика).
2. Миниатюры скачиваются в cache/mapillary/.
3. Снимки ранжируются по сходству эмбеддингов CLIP (та же модель StreetCLIP, что и на шаге 1).
4. Лучшие кандидаты уточняются сопоставлением ключевых точек SIFT + RANSAC: много общих точек — почти наверняка
   то же самое место с похожего ракурса.
Эмбеддинги хорошо отличают «похожую улицу», а SIFT — «ту же самую». Ни то ни другое не заменяет ваш глаз.
"""
import math
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests

from . import logbus
from .paths import CACHE_DIR

log = logbus.get("mapillary")

API = "https://graph.mapillary.com/images"
MIN_LIKELY, MIN_SAME = 22, 40   # порог числа согласованных точек SIFT (на случайных парах бывает до ~15)
THUMB_DIR = CACHE_DIR / "mapillary"
THUMB_DIR.mkdir(exist_ok=True)


class MapillaryError(RuntimeError):
    pass


def _dist_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(a))


def bbox(lat, lon, radius_m):
    dlat = radius_m / 111320
    dlon = radius_m / (111320 * max(math.cos(math.radians(lat)), 0.05))
    return lon - dlon, lat - dlat, lon + dlon, lat + dlat


_LAST_OK = [None]     # (снимков, радиус), с которыми Mapillary уже отвечал успешно: следующий запрос начинаем с них


def search_images(token: str, lat: float, lon: float, radius_m: int = 300, limit: int = 100, timeout: int = 30):
    if not token:
        raise MapillaryError("Не указан токен Mapillary (Настройки → Mapillary).")
    radius_m = min(int(radius_m), 1500)  # API ограничивает размер области запроса
    limit = max(1, min(int(limit), 500))
    # Mapillary иногда отвечает 500/502/503/504, если в области много снимков: пробуем реже и меньше
    attempts = [(limit, radius_m), (min(limit, 100), radius_m), (min(limit, 50), min(radius_m, 800)),
                (min(limit, 30), min(radius_m, 400))]
    if _LAST_OK[0]:                                     # в прошлый раз большие запросы упали с 500 — начинаем с рабочего размера
        ok_lim, ok_rad = _LAST_OK[0]
        attempts = [(min(limit, ok_lim), min(radius_m, ok_rad))] + attempts
    r = None
    for i, (lim, rad) in enumerate(attempts):
        if i:
            log.warning("Mapillary ответил %s — повторяю с меньшей областью (%d снимков, %d м)", r.status_code, lim, rad)
            time.sleep(1.5 * i)
        params = {
            "limit": lim, "bbox": ",".join(f"{x:.6f}" for x in bbox(lat, lon, rad)),
            "fields": "id,thumb_1024_url,computed_geometry,compass_angle,captured_at,is_pano",
        }
        log.info("Mapillary: снимки в радиусе %d м вокруг %.5f, %.5f (limit %d)", rad, lat, lon, lim)
        try:
            r = requests.get(API, params=params, timeout=timeout,
                             headers={"Authorization": f"OAuth {token}"})  # токен в заголовке, не в адресе: так он не попадёт в логи
        except requests.RequestException as e:
            raise MapillaryError(f"Нет связи с Mapillary: {e.__class__.__name__}") from e
        radius_m = rad
        if r.status_code not in (429, 500, 502, 503, 504):
            if r.status_code == 200:
                _LAST_OK[0] = (lim, rad)
            break
    else:
        raise MapillaryError(f"Сервер Mapillary сейчас не справляется (ошибка {r.status_code}). Уменьшите радиус и число "
                             "снимков или повторите через несколько минут.")
    if r.status_code in (400, 401, 403):
        raise MapillaryError(f"Mapillary отклонил запрос ({r.status_code}): проверьте токен и размер области.")
    if r.status_code != 200:
        raise MapillaryError(f"Mapillary ответил ошибкой {r.status_code}.")
    items = []
    for d in r.json().get("data", []):
        try:
            lo, la = d["computed_geometry"]["coordinates"]
            if not d.get("thumb_1024_url"):
                continue
            dist = _dist_m(lat, lon, la, lo)
            if dist > radius_m * 1.05:
                continue
            items.append({"id": str(d["id"]), "lat": la, "lon": lo, "dist_m": round(dist), "compass": d.get("compass_angle"),
                          "captured_at": d.get("captured_at"), "pano": bool(d.get("is_pano")), "thumb": d["thumb_1024_url"]})
        except (KeyError, TypeError, ValueError):
            continue
    log.info("Mapillary: подходящих снимков %d", len(items))
    return items


def download(items, workers: int = 6, on_progress=None):
    errs = []

    def one(it):
        f = THUMB_DIR / f"{it['id']}.jpg"
        if not f.exists():
            try:
                r = requests.get(it["thumb"], timeout=30)
                r.raise_for_status()
                f.write_bytes(r.content)
            except Exception as e:  # noqa: BLE001
                errs.append(e)
                log.debug("миниатюра %s не скачалась: %s", it["id"], str(e)[:120])
                return
        it["file"] = str(f)

    done = 0
    with ThreadPoolExecutor(workers) as ex:
        for _ in ex.map(one, items):
            done += 1
            if on_progress and done % 5 == 0:
                on_progress(f"Скачиваю миниатюры: {done}/{len(items)}", 0.1 + 0.3 * done / len(items))
    got = [it for it in items if it.get("file")]
    log.info("Mapillary: скачано миниатюр %d из %d", len(got), len(items))
    if items and not got:
        from urllib.parse import urlparse

        host = urlparse(items[0]["thumb"]).hostname or "сервер картинок Mapillary"
        conn = sum(isinstance(e, requests.ConnectionError) for e in errs)
        why = "соединение отклоняется" if conn >= len(errs) / 2 else "сервер отвечает ошибкой"
        raise MapillaryError(
            f"Mapillary нашёл снимков: {len(items)}, но их картинки не скачиваются: {host} (хранилище Meta) недоступен из вашей "
            f"сети — {why}. Включите VPN или укажите прокси в config.json (\"proxy\": \"http://127.0.0.1:порт\") и повторите.")
    return got


def _gray(path, max_side=800):
    import cv2

    data = np.fromfile(str(path), dtype=np.uint8)  # fromfile: работает с кириллицей в путях на Windows
    img = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    s = max_side / max(img.shape)
    return cv2.resize(img, None, fx=s, fy=s) if s < 1 else img


def sift_inliers(path_a, path_b) -> int:
    """Число совпавших ключевых точек, согласованных одной гомографией. -1 — OpenCV не установлен."""
    try:
        import cv2
    except ImportError:
        return -1
    a, b = _gray(path_a), _gray(path_b)
    if a is None or b is None:
        return 0
    sift = cv2.SIFT_create(nfeatures=2000)
    ka, da = sift.detectAndCompute(a, None)
    kb, db = sift.detectAndCompute(b, None)
    if da is None or db is None or len(ka) < 8 or len(kb) < 8:
        return 0
    good = [p[0] for p in cv2.BFMatcher().knnMatch(da, db, k=2) if len(p) == 2 and p[0].distance < 0.7 * p[1].distance]
    if len(good) < 8:
        return 0
    src = np.float32([ka[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kb[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    _h, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
    return int(mask.sum()) if mask is not None else 0


def verdict(it) -> str:
    n = it.get("inliers", -1)
    if n >= MIN_SAME:
        return "то же место"
    if n >= MIN_LIKELY:
        return "вероятно то же"
    return "похожая улица"


def find_similar(token, lat, lon, radius_m, limit, locator, photo_path, on_progress=None, refine_top=15):
    def prog(msg, frac=0.0):
        if on_progress:
            on_progress(msg, frac)

    prog("Запрашиваю список снимков…", 0.02)
    items = search_images(token, lat, lon, radius_m, limit)
    if not items:
        return []
    items = download(items, on_progress=prog)
    if not items:
        return []
    if not locator.loaded:
        prog("Загружаю модель…", 0.4)
        locator.load()
    ref = locator._encode_image(photo_path)
    t0 = time.time()
    for i, it in enumerate(items):
        try:
            it["sim"] = float(np.dot(ref, locator._encode_image(it["file"])))
        except Exception as e:  # noqa: BLE001
            log.debug("снимок %s пропущен: %s", it["id"], e)
            it["sim"] = -1.0
        prog(f"Сравниваю снимки: {i + 1}/{len(items)}", 0.4 + 0.45 * (i + 1) / len(items))
    items.sort(key=lambda x: -x["sim"])
    log.info("эмбеддинги посчитаны за %.1f с; лучшая схожесть %.3f", time.time() - t0, items[0]["sim"])

    for i, it in enumerate(items[:refine_top]):
        it["inliers"] = sift_inliers(photo_path, it["file"])
        prog(f"Уточняю лучших: {i + 1}/{min(refine_top, len(items))}", 0.85 + 0.15 * (i + 1) / min(refine_top, len(items)))
    items.sort(key=lambda x: (-(x.get("inliers", -1) >= MIN_LIKELY), -x.get("inliers", -1) if x.get("inliers", -1) >= MIN_LIKELY else 0, -x["sim"]))
    for it in items[:5]:
        log.info("кандидат %s: схожесть %.3f, SIFT %s, %d м, курс %s", it["id"], it["sim"], it.get("inliers", "—"),
                 it["dist_m"], it.get("compass"))
    for it in items:
        it["verdict"] = verdict(it)
    return items
