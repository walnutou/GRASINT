"""Сводка по объектам ЖД, найденным rail_detect. Без координат и без обещаний уклона."""
from __future__ import annotations

COUNT_ORDER = [
    ("rail", "рельсы"),
    ("track-signal", "ЖД-светофоры"),
    ("switch", "стрелки"),
    ("switch-indicator", "указатели стрелок"),
    ("track-sign", "путевые знаки"),
    ("crossing", "переезды"),
    ("platform", "платформы"),
    ("pole", "опоры"),
]


def curve_from_detections(detections, width, height):
    """Приблизительный изгиб по центрам найденных рельсов (две нитки сводятся в середину)."""
    from . import road_geom

    rails = [d for d in (detections or []) if str(d.get("label")) == "rail"]
    if len(rails) < 4:
        return None
    pts = []
    for d in rails:
        x0, y0, x1, y1 = d.get("box") or (0, 0, 0, 0)
        pts.append(((x0 + x1) / 2.0, (y0 + y1) / 2.0))
    pts.sort(key=lambda p: -p[1])
    bands = 8
    ymin = min(p[1] for p in pts)
    ymax = max(p[1] for p in pts)
    if ymax - ymin < height * 0.05:
        return None
    mids = []
    for i in range(bands):
        lo = ymin + (ymax - ymin) * i / bands
        hi = ymin + (ymax - ymin) * (i + 1) / bands
        row = [p for p in pts if lo <= p[1] <= hi]
        if not row:
            continue
        row.sort(key=lambda p: p[0])
        mids.append(((row[0][0] + row[-1][0]) / 2.0, (row[0][1] + row[-1][1]) / 2.0))
    if len(mids) < 3:
        return None
    mids.reverse()  # от ближней точки к дальней
    res = road_geom.curve_from_points(mids)
    res["source"] = "детекция"
    res["used"] = len(rails)
    return res


def summarize(detections):
    counts = {}
    for d in detections or []:
        label = str(d.get("label") or "")
        counts[label] = counts.get(label, 0) + 1
    parts = [f"{ru}: {counts.get(key, 0)}" for key, ru in COUNT_ORDER if counts.get(key)]
    return {
        "counts": counts,
        "summary": " · ".join(parts) if parts else "объекты не найдены",
        "signals": counts.get("track-signal", 0),
        "switches": counts.get("switch", 0),
        "rails": counts.get("rail", 0),
    }
