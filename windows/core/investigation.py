"""Мульти-фото расследование: несколько снимков → общие кандидаты места.

Не заменяет одиночный анализ: для каждого фото вызывается тот же pipeline (EXIF → GeoCLIP),
а затем кандидаты разных фото складываются в общие кластеры. GPS-точки весят больше, чем
гипотезы нейросети.
"""
import math
from pathlib import Path

from . import logbus, pipeline

log = logbus.get("investigation")


def _dist_km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def _weighted_centroid(points):
    sw = sum(w for _, _, w, _, _ in points) or 1.0
    lat = sum(p[0] * w for p, _, w, _, _ in points) / sw
    lon = sum(p[1] * w for p, _, w, _, _ in points) / sw
    return lat, lon


def analyze(paths, cfg, get_locator, gaz_fn=None, progress=None, cancel=None):
    """Анализирует фото по одному. Возвращает список state (как в одиночном анализе)."""
    out = []
    quick = dict(cfg)
    quick.update({"skip_extras": True, "auto_overpass": False, "ocr_enabled": False})
    say = progress or (lambda m, f=None: None)
    for i, path in enumerate(paths):
        if cancel is not None and cancel.is_set():
            break
        say(f"Анализирую {i + 1}/{len(paths)}: {Path(path).name}", i / max(1, len(paths)))
        try:
            st = pipeline.new_state(path)
            pipeline.run_auto(st, quick, get_locator, lambda *_: None, gaz_fn=gaz_fn)
            out.append(st)
        except Exception as e:  # noqa: BLE001
            log.exception("фото не проанализировано: %s", path)
            st = pipeline.new_state(path)
            pipeline.set_step(st, 0, "fail", f"Ошибка: {e}", None)
            out.append(st)
    return out


def _candidate_points(states):
    pts = []
    for idx, st in enumerate(states):
        pt = st.get("point") or {}
        if pt.get("lat") is not None:
            # GPS/ручная точка надёжнее гипотезы; ручная — ещё чуть выше
            w = 6.0 if pt.get("source") == "exif" else 4.0
            pts.append(((float(pt["lat"]), float(pt["lon"])), st.get("name") or f"фото {idx + 1}",
                        w, "GPS/точка", idx))
        clip = (st.get("clip") or {}).get("places") or []
        for rank, p in enumerate(clip[:10]):
            try:
                prob = float(p.get("p") or 0.0)
                lat, lon = float(p["lat"]), float(p["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            # первые гипотезы важнее; разные фото складываются
            pts.append(((lat, lon), st.get("name") or f"фото {idx + 1}",
                        prob * (0.55 ** rank), p.get("city") or "GeoCLIP", idx))
    return pts


def consensus(states, radius_km=75.0, get_gaz=None, limit=8):
    """Кластеры кандидатов. Возвращает список от лучшего к худшему."""
    pts = _candidate_points(states)
    clusters = []
    for p, name, w, source, idx in sorted(pts, key=lambda x: -x[2]):
        best = None
        for c in clusters:
            if _dist_km((c["lat"], c["lon"]), p) <= radius_km:
                best = c
                break
        if best is None:
            best = {"points": [], "photos": set(), "sources": set(), "lat": p[0], "lon": p[1]}
            clusters.append(best)
        best["points"].append((p, name, w, source, idx))
        best["photos"].add(idx)
        best["sources"].add(source)
        best["lat"], best["lon"] = _weighted_centroid(best["points"])
    out = []
    for c in clusters:
        n = len(c["points"])
        score = sum(x[2] for x in c["points"])
        lat, lon = c["lat"], c["lon"]
        label = ""
        if get_gaz is not None:
            try:
                near = get_gaz().nearest(lat, lon)
                label = f"{near.get('name', '')}, {near.get('iso', '')}".strip(", ")
            except Exception:  # noqa: BLE001
                label = ""
        out.append({
            "lat": round(lat, 5), "lon": round(lon, 5), "label": label,
            "score": round(score, 3), "photos": len(c["photos"]),
            "members": sorted(c["photos"]),
            "sources": sorted(c["sources"]), "count": n,
            "spread_km": round(max(_dist_km((lat, lon), x[0]) for x in c["points"]), 1) if n > 1 else 0.0,
        })
    out.sort(key=lambda x: (-x["photos"], -x["score"]))
    return out[:limit]


def shared_ocr(states, min_photos=2):
    """Токены, встретившиеся хотя бы на min_photos снимках."""
    seen = {}
    for i, st in enumerate(states):
        for tok in ((st.get("ocr") or {}).get("tokens") or []):
            seen.setdefault(tok, set()).add(i)
    return sorted((t for t, ph in seen.items() if len(ph) >= min_photos), key=lambda t: -len(seen[t]))
