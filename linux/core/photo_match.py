"""Похожесть двух фото: одинаковый снимок не должен превращаться в два графа.

Буфер обмена сохраняет картинку каждый раз под новым именем, а мессенджеры и
редакторы перекодируют её. Точного совпадения байтов поэтому мало. Считаем
дешёвый отпечаток: разностный хеш структуры + цветовая гистограмма. Если фото
совпадают более чем на 70 % (и близки по пропорциям) — это один и тот же снимок.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageOps

_CACHE = {}


def _dhash(gray):
    """16×16 разностный хеш: 256 бит, устойчив к перекодированию и лёгкому сдвигу."""
    small = gray.resize((17, 16), Image.Resampling.LANCZOS)
    px = small.tobytes()
    bits = 0
    for y in range(16):
        row = y * 17
        for x in range(16):
            bits = (bits << 1) | (1 if px[row + x] > px[row + x + 1] else 0)
    return bits


def _hist(rgb):
    """Гистограмма 4×4×4 = 64 корзины, нормированная."""
    small = rgb.resize((64, 64), Image.Resampling.BILINEAR)
    data = small.tobytes()
    bins = [0] * 64
    for i in range(0, len(data), 3):
        bins[(data[i] >> 6) * 16 + (data[i + 1] >> 6) * 4 + (data[i + 2] >> 6)] += 1
    total = sum(bins) or 1
    return [v / total for v in bins]


def fingerprint(path):
    """Отпечаток фото или None. Кэшируется по пути и времени изменения."""
    try:
        key = str(path)
        st = Path(key).stat()
    except (OSError, TypeError, ValueError):
        return None
    ck = (key, st.st_mtime_ns, st.st_size)
    if ck in _CACHE:
        return _CACHE[ck]
    if len(_CACHE) > 24:
        _CACHE.pop(next(iter(_CACHE)))
    try:
        with Image.open(key) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            w, h = im.size
            sig = {"dhash": _dhash(im.convert("L")), "hist": _hist(im),
                   "aspect": round(w / h, 4) if h else 0.0}
    except Exception:  # noqa: BLE001
        sig = None
    _CACHE[ck] = sig
    return sig


def similarity(a, b):
    """0…1: 0.55·структура + 0.45·цвет."""
    if not a or not b:
        return 0.0
    bits = (int(a["dhash"]) ^ int(b["dhash"])).bit_count()
    structure = 1.0 - bits / 256.0
    hist = sum(min(x, y) for x, y in zip(a["hist"], b["hist"], strict=False))
    return 0.55 * structure + 0.45 * hist


def same_photo(a, b, threshold=0.70):
    """Один и тот же снимок: похож больше чем на 70 % и пропорции близки."""
    if not a or not b:
        return False
    try:
        ratio = a["aspect"] / b["aspect"] if b["aspect"] else 0.0
    except ZeroDivisionError:
        return False
    if not (0.85 <= ratio <= 1.18):
        return False
    bits = (int(a["dhash"]) ^ int(b["dhash"])).bit_count()
    structure = 1.0 - bits / 256.0
    hist = sum(min(x, y) for x, y in zip(a["hist"], b["hist"], strict=False))
    # цвет сам по себе обманывает на тёмных кадрах: структура тоже должна совпасть
    return structure >= 0.70 and hist >= 0.60 and similarity(a, b) >= threshold
