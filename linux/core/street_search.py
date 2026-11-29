"""Поиск похожих снимков Mapillary в стиле Netryx Astra V2 (урезанный).

Netryx: MegaLoc retrieval → MASt3R dense matching → spatial consensus.
Здесь: MegaLoc retrieval → SIFT/RANSAC (лёгкая замена MASt3R) → spatial consensus 50 м.
Кандидатов меньше, чем 500: по умолчанию до 40. MASt3R можно добавить позже.
"""
import time

import numpy as np

from . import logbus, mapillary, matcher, netcfg

log = logbus.get("street")

MAX_CANDIDATES = 60
REFINE_TOP = 10
CONSENSUS_M = 50.0


def _sim(a, b):
    return float(np.dot(a, b))


def _encode_megaloc(path):
    return matcher.encode(path)


def _encode_locator(locator, path):
    return locator._encode_image(path)


def _load_megaloc(cfg):
    if not matcher.available():
        return False
    dev = (cfg or {}).get("device", "cpu")
    ok = matcher.load(device=dev, model_dir=netcfg.model_dir(cfg) if cfg else None)
    if not ok and dev != "cpu":
        matcher.reset()
        ok = matcher.load(device="cpu", model_dir=netcfg.model_dir(cfg) if cfg else None)
    return ok


def _consensus(items, radius_m=CONSENSUS_M):
    """Группы снимков в радиусе 50 м; возвращает порядок по силе кластера."""
    clusters = []
    for it in sorted(items, key=lambda x: -(x.get("sim") or 0)):
        best = None
        for c in clusters:
            if mapillary._dist_m(c["lat"], c["lon"], it["lat"], it["lon"]) <= radius_m:
                best = c
                break
        if best is None:
            best = {"lat": it["lat"], "lon": it["lon"], "items": []}
            clusters.append(best)
        best["items"].append(it)
        n = len(best["items"])
        best["lat"] = sum(x["lat"] for x in best["items"]) / n
        best["lon"] = sum(x["lon"] for x in best["items"]) / n
    for c in clusters:
        score = 0.0
        for x in c["items"]:
            inl = max(0, x.get("inliers", 0))
            score += max(0.0, x.get("sim", 0.0)) + min(1.0, inl / 80.0) * 0.6
        c["score"] = score
        c["size"] = len(c["items"])
    clusters.sort(key=lambda c: -c["score"])
    rank = {id(c): i for i, c in enumerate(clusters)}
    for c in clusters:
        for x in c["items"]:
            x["cluster"] = rank[id(c)] + 1
            x["cluster_size"] = c["size"]
            x["cluster_score"] = round(c["score"], 3)
    return items, clusters


def find_similar(token, lat, lon, radius_m, limit, locator, photo_path, cfg=None, on_progress=None,
                 refine_top=REFINE_TOP):
    def prog(msg, frac=0.0):
        if on_progress:
            on_progress(msg, frac)

    limit = max(10, min(int(limit), MAX_CANDIDATES))
    prog(f"Запрашиваю Mapillary (до {limit} снимков)…", 0.02)
    items = mapillary.search_images(token, lat, lon, radius_m, limit)
    if not items:
        return []
    items = mapillary.download(items, on_progress=prog)
    if not items:
        return []

    use_mega = _load_megaloc(cfg)
    prog("MegaLoc: считаю дескриптор запроса…" if use_mega else "Считаю эмбеддинг запроса…", 0.42)
    if use_mega:
        ref = _encode_megaloc(photo_path)
    else:
        if not locator.loaded:
            prog("Загружаю GeoCLIP…", 0.4)
            locator.load()
        ref = _encode_locator(locator, photo_path)
    if ref is None:
        raise RuntimeError("Не удалось получить дескриптор запроса")

    t0 = time.time()
    for i, it in enumerate(items):
        try:
            emb = _encode_megaloc(it["file"]) if use_mega else _encode_locator(locator, it["file"])
            it["sim"] = _sim(ref, emb) if emb is not None else -1.0
        except Exception as e:  # noqa: BLE001
            log.debug("снимок %s пропущен: %s", it["id"], e)
            it["sim"] = -1.0
        prog(f"Сравниваю: {i + 1}/{len(items)}", 0.42 + 0.38 * (i + 1) / len(items))
    items.sort(key=lambda x: -x["sim"])
    log.info("Mapillary: дескрипторы за %.1f с, лучший %.3f, модель %s", time.time() - t0,
             items[0]["sim"], "MegaLoc" if use_mega else "GeoCLIP")

    for i, it in enumerate(items[:min(refine_top, len(items))]):
        it["inliers"] = mapillary.sift_inliers(photo_path, it["file"])
        prog(f"Уточняю: {i + 1}/{min(refine_top, len(items))}", 0.82 + 0.12 * (i + 1) / min(refine_top, len(items)))

    items, clusters = _consensus(items)
    # сначала кластеры с наибольшей суммарной поддержкой, внутри — по SIFT/сходству
    items.sort(key=lambda x: (x.get("cluster", 999), -(x.get("inliers", -1) >= mapillary.MIN_LIKELY),
                              -x.get("inliers", -1) if x.get("inliers", -1) >= mapillary.MIN_LIKELY else 0,
                              -x.get("sim", 0)))
    for it in items:
        it["verdict"] = mapillary.verdict(it)
    log.info("Mapillary: кластеров %d, топ %s", len(clusters),
             ", ".join(f"#{c['size']}@{c['score']:.1f}" for c in clusters[:3]))
    prog("Готово", 1.0)
    return items
