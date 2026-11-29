"""Экспорт графа связей в PNG и SVG.

Граф уже посчитан в core.graph_model.layout: у каждого узла есть x, y, w, h,
kind, title, lines и children. Здесь те же данные рисуются без Tk — файл
получается самостоятельным и открывается где угодно.
"""
from __future__ import annotations

import base64
import html
import io
from pathlib import Path

from . import logbus

log = logbus.get("graph.export")

COLORS = {
    "photo": ("#1f2a44", "#8fb4ff"),
    "section": ("#202635", "#b8c2d8"),
    "country": ("#22301f", "#9fd88f"),
    "region": ("#2a2a1d", "#e0cf7a"),
    "city": ("#2d2131", "#d9a6e8"),
    "token": ("#1d2c2c", "#7fd6d6"),
    "poi": ("#2c241d", "#e2b787"),
    "note": ("#242424", "#b9b9b9"),
}
BG = "#0f1218"
FG = "#e6ebf5"
MUTED = "#8d98ad"


def _wrap(text: str, width_chars: int) -> list[str]:
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 <= width_chars:
            cur = (cur + " " + w).strip()
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _edges(layout: dict) -> list[tuple]:
    out = []

    def walk(node):
        for c in node.get("children") or []:
            out.append((node, c))
            walk(c)

    for tree in layout.get("trees") or [layout.get("root")]:
        if tree:
            walk(tree)
    return out


def _font(size):
    from PIL import ImageFont
    for name in ("DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def png_bytes(layout: dict, scale: float = 1.0, pad: int = 40) -> bytes:
    from PIL import Image, ImageDraw

    nodes = layout.get("nodes") or []
    if not nodes:
        raise ValueError("граф пуст")
    w = int((layout.get("width") or 800) * scale) + pad * 2
    h = int((layout.get("height") or 600) * scale) + pad * 2
    img = Image.new("RGB", (max(w, 200), max(h, 120)), BG)
    d = ImageDraw.Draw(img)
    small, title_f = _font(max(9, int(11 * scale))), _font(max(10, int(13 * scale)))

    def px(x):
        return pad + x * scale

    for parent, child in _edges(layout):
        y0 = px(parent["y"] + parent["h"])
        ym = (y0 + px(child["y"])) / 2
        d.line([px(parent["x"]), y0, px(parent["x"]), ym], fill="#3a465c", width=max(1, int(scale)))
        d.line([px(parent["x"]), ym, px(child["x"]), ym], fill="#3a465c", width=max(1, int(scale)))
        d.line([px(child["x"]), ym, px(child["x"]), px(child["y"])], fill="#3a465c", width=max(1, int(scale)))

    for n in nodes:
        fill, stroke = COLORS.get(n.get("kind"), ("#232935", "#8d98ad"))
        x0, y0 = px(n["x"] - n["w"] / 2), px(n["y"])
        x1, y1 = px(n["x"] + n["w"] / 2), px(n["y"] + n["h"])
        d.rounded_rectangle([x0, y0, x1, y1], radius=max(4, int(8 * scale)),
                            fill=fill, outline=stroke, width=max(1, int(scale)))
        image = n.get("image")
        if image and Path(image).is_file():
            try:
                thumb = Image.open(image).convert("RGB")
                thumb.thumbnail((int(x1 - x0 - 12), int(y1 - y0 - 12)))
                img.paste(thumb, (int(x0 + 6), int(y0 + 6)))
                continue
            except (OSError, ValueError):
                pass
        lines = [str(n.get("title") or "")]
        if n.get("badge"):
            lines.insert(0, str(n["badge"]))
        lines += [str(x) for x in (n.get("lines") or [])]
        ty = y0 + 6
        for i, line in enumerate(lines[:10]):
            font = title_f if i == 0 else small
            color = FG if i == 0 else MUTED
            for part in _wrap(line, max(8, int((n["w"] - 20) / 7))):
                if ty + font.size + 3 > y1:
                    break
                d.text((x0 + 8, ty), part, fill=color, font=font)
                ty += font.size + 3
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def svg_text(layout: dict, pad: int = 40) -> str:
    nodes = layout.get("nodes") or []
    if not nodes:
        raise ValueError("граф пуст")
    w = (layout.get("width") or 800) + pad * 2
    h = (layout.get("height") or 600) + pad * 2
    e = html.escape
    out = [f"<svg xmlns='http://www.w3.org/2000/svg' width='{w:.0f}' height='{h:.0f}' "
           f"viewBox='0 0 {w:.0f} {h:.0f}' font-family='DejaVu Sans, Segoe UI, sans-serif'>",
           f"<rect width='100%' height='100%' fill='{BG}'/>"]
    for parent, child in _edges(layout):
        x1, y1 = parent["x"] + pad, parent["y"] + parent["h"] + pad
        x2, y2 = child["x"] + pad, child["y"] + pad
        ym = (y1 + y2) / 2
        out.append(f"<path d='M{x1:.1f},{y1:.1f} V{ym:.1f} H{x2:.1f} V{y2:.1f}' "
                   f"fill='none' stroke='#3a465c' stroke-width='1.5'/>")
    for n in nodes:
        fill, stroke = COLORS.get(n.get("kind"), ("#232935", "#8d98ad"))
        x0, y0 = n["x"] - n["w"] / 2 + pad, n["y"] + pad
        out.append(f"<rect x='{x0:.1f}' y='{y0:.1f}' width='{n['w']:.1f}' height='{n['h']:.1f}' "
                   f"rx='8' fill='{fill}' stroke='{stroke}' stroke-width='1.2'/>")
        image = n.get("image")
        if image and Path(image).is_file():
            try:
                data = base64.b64encode(Path(image).read_bytes()).decode()
                out.append(f"<image x='{x0 + 6:.1f}' y='{y0 + 6:.1f}' "
                           f"width='{n['w'] - 12:.1f}' height='{n['h'] - 12:.1f}' "
                           f"preserveAspectRatio='xMidYMid meet' href='data:image/jpeg;base64,{data}'/>")
                continue
            except OSError:
                pass
        lines = [str(n.get("title") or "")]
        if n.get("badge"):
            lines.insert(0, str(n["badge"]))
        lines += [str(x) for x in (n.get("lines") or [])]
        ty = y0 + 19
        for i, line in enumerate(lines[:10]):
            size = 13 if i == 0 else 11
            color = FG if i == 0 else MUTED
            weight = "bold" if i == 0 else "normal"
            for part in _wrap(line, max(8, int((n["w"] - 20) / 7))):
                if ty > y0 + n["h"] - 4:
                    break
                out.append(f"<text x='{x0 + 8:.1f}' y='{ty:.1f}' font-size='{size}' "
                           f"font-weight='{weight}' fill='{color}'>{e(part)}</text>")
                ty += size + 3
    out.append("</svg>")
    return "\n".join(out)


def save(layout: dict, path, scale: float = 1.0) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".svg":
        path.write_text(svg_text(layout), encoding="utf-8")
    else:
        path.write_bytes(png_bytes(layout, scale=scale))
    log.info("граф экспортирован: %s", path)
    return path
