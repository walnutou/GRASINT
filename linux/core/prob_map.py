"""Карта вероятностей: кандидаты на одной схеме, размер круга — балл.

Это не геодезическая основа и не замена карте: схема нужна, чтобы сразу
увидеть, кучкуются ли гипотезы в одном районе или разбросаны по миру.
Никаких тайлов и сети — только SVG, который встраивается в отчёт-дело.
"""
from __future__ import annotations

import html
import math


def _fit(places: list[dict]) -> tuple[float, float, float, float]:
    lats = [float(p["lat"]) for p in places if p.get("lat") is not None]
    lons = [float(p["lon"]) for p in places if p.get("lon") is not None]
    if not lats or not lons:
        return -60.0, 80.0, -180.0, 180.0
    lat0, lat1 = min(lats), max(lats)
    lon0, lon1 = min(lons), max(lons)
    pad_lat = max(4.0, (lat1 - lat0) * 0.25)
    pad_lon = max(4.0, (lon1 - lon0) * 0.25)
    lat0, lat1 = max(-85.0, lat0 - pad_lat), min(85.0, lat1 + pad_lat)
    lon0, lon1 = max(-180.0, lon0 - pad_lon), min(180.0, lon1 + pad_lon)
    if lat1 - lat0 < 8:
        mid = (lat0 + lat1) / 2
        lat0, lat1 = mid - 4, mid + 4
    if lon1 - lon0 < 8:
        mid = (lon0 + lon1) / 2
        lon0, lon1 = mid - 4, mid + 4
    return lat0, lat1, lon0, lon1


def svg(places: list[dict], width: int = 900, height: int = 460) -> str:
    e = html.escape
    pts = [p for p in places or [] if p.get("lat") is not None and p.get("lon") is not None]
    if not pts:
        return ""
    lat0, lat1, lon0, lon1 = _fit(pts)
    pad = 34
    iw, ih = width - pad * 2, height - pad * 2

    def X(lon):
        return pad + (float(lon) - lon0) / (lon1 - lon0) * iw

    def Y(lat):
        return pad + (lat1 - float(lat)) / (lat1 - lat0) * ih

    top = max([float(p.get("score") or p.get("p") or 0) for p in pts] or [1.0]) or 1.0
    out = [f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}' "
           f"viewBox='0 0 {width} {height}' font-family='DejaVu Sans, Segoe UI, sans-serif'>",
           f"<rect width='{width}' height='{height}' fill='#101722' rx='10'/>"]
    # сетка
    step = 10 if (lat1 - lat0) > 30 or (lon1 - lon0) > 30 else 2
    lat = math.floor(lat0 / step) * step
    while lat <= lat1:
        y = Y(lat)
        out.append(f"<line x1='{pad}' y1='{y:.1f}' x2='{width - pad}' y2='{y:.1f}' "
                   f"stroke='#243044' stroke-width='0.7'/>")
        out.append(f"<text x='{pad - 6}' y='{y + 3:.1f}' font-size='9' fill='#68758c' "
                   f"text-anchor='end'>{lat:.0f}°</text>")
        lat += step
    lon = math.floor(lon0 / step) * step
    while lon <= lon1:
        x = X(lon)
        out.append(f"<line x1='{x:.1f}' y1='{pad}' x2='{x:.1f}' y2='{height - pad}' "
                   f"stroke='#243044' stroke-width='0.7'/>")
        out.append(f"<text x='{x:.1f}' y='{pad - 6}' font-size='9' fill='#68758c' "
                   f"text-anchor='middle'>{lon:.0f}°</text>")
        lon += step
    # кандидаты: рисуем от слабых к сильным, чтобы топ был сверху
    for p in sorted(pts, key=lambda x: float(x.get("score") or x.get("p") or 0)):
        score = float(p.get("score") or p.get("p") or 0)
        r = 4 + 14 * (max(0.0, score) / top) ** 0.5
        x, y = X(p["lon"]), Y(p["lat"])
        color = "#4ade80" if score >= top * 0.6 else "#e0cf7a" if score >= top * 0.3 else "#8d98ad"
        out.append(f"<circle cx='{x:.1f}' cy='{y:.1f}' r='{r:.1f}' fill='{color}' "
                   f"fill-opacity='0.28' stroke='{color}' stroke-width='1.3'/>")
        out.append(f"<circle cx='{x:.1f}' cy='{y:.1f}' r='1.8' fill='{color}'/>")
    for p in sorted(pts, key=lambda x: -float(x.get("score") or x.get("p") or 0))[:5]:
        x, y = X(p["lon"]), Y(p["lat"])
        name = p.get("city") or p.get("label") or f"{float(p['lat']):.1f}, {float(p['lon']):.1f}"
        out.append(f"<text x='{x + 9:.1f}' y='{y - 7:.1f}' font-size='11' fill='#e6ebf5'>"
                   f"{e(str(name)[:34])}</text>")
    out.append(f"<text x='{pad}' y='{height - 10}' font-size='9' fill='#68758c'>"
               f"Схема по гипотезам GRASINT · круг = балл · не геодезическая основа</text>")
    out.append("</svg>")
    return "\n".join(out)
