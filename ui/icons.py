"""Монохромные line-иконки (Adwaita/Breeze, PNG 48x48) с кэшем CTkImage."""
from __future__ import annotations

from pathlib import Path

import customtkinter as ctk
from PIL import Image

ICON_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons"
_CACHE: dict[tuple[str, int, str], ctk.CTkImage] = {}


def tinted(path: Path, color: str) -> Image.Image:
    im = Image.open(path).convert("RGBA")
    alpha = im.split()[3]
    r, g, b = (int(color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    solid = Image.new("RGBA", im.size, (r, g, b, 255))
    solid.putalpha(alpha)
    return solid


def icon(name: str, size: int = 20, color: str = "#A9BBCB") -> ctk.CTkImage | None:
    key = (name, size, color)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    path = ICON_DIR / f"{name}.png"
    if not path.is_file():
        return None
    try:
        im = tinted(path, color)
        img = ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))
    except Exception:  # noqa: BLE001
        return None
    _CACHE[key] = img
    return img
