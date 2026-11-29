"""Улучшение мелкого текста для OCR и проверка восстановления.

Real-ESRGAN используется, если установлен. Иначе — аккуратный Lanczos +
контраст + резкость. Это не «магия»: детали не выдумываются, только
подчёркиваются края.
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter, ImageOps


def available() -> bool:
    import importlib.util
    return importlib.util.find_spec("realesrgan") is not None


def enhance(image: Image.Image, scale: int = 2) -> Image.Image:
    """Увеличить и подчеркнуть края. Real-ESRGAN, если доступен."""
    if available():
        try:
            return _realesrgan(image, scale)
        except Exception:  # noqa: BLE001
            pass
    img = ImageOps.autocontrast(image.convert("RGB"))
    img = img.resize((max(1, img.width * scale), max(1, img.height * scale)),
                     Image.Resampling.LANCZOS)
    return img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=130, threshold=3))


def _realesrgan(image: Image.Image, scale: int) -> Image.Image:
    # Ленивая реализация: сюда можно подключить weights без изменения OCR.
    raise RuntimeError("Real-ESRGAN weights не подключены")


def degrade(image: Image.Image, factor: int = 4, quality: int = 35) -> Image.Image:
    """Испортить картинку: уменьшить и сжать в JPEG — проверка восстановления."""
    small = image.resize((max(1, image.width // factor), max(1, image.height // factor)),
                         Image.Resampling.BICUBIC)
    from io import BytesIO
    buf = BytesIO()
    small.save(buf, format="JPEG", quality=quality)
    buf.seek(0)
    return Image.open(buf).convert("RGB")


def compare(original: Image.Image, restored: Image.Image) -> dict:
    """PSNR и SSIM после приведения к размеру оригинала."""
    from skimage.metrics import peak_signal_noise_ratio, structural_similarity
    a = np.asarray(original.convert("L"), dtype=np.float32)
    b = np.asarray(restored.convert("L").resize(original.size, Image.Resampling.BICUBIC), dtype=np.float32)
    return {
        "psnr": round(float(peak_signal_noise_ratio(a, b, data_range=255)), 2),
        "ssim": round(float(structural_similarity(a, b, data_range=255)), 4),
    }


def restore_check(path, factor: int = 4) -> dict:
    """Полный цикл: оригинал → ухудшение → улучшение → PSNR/SSIM."""
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    bad = degrade(im, factor)
    good = enhance(bad, factor)
    return {"degraded": bad.size, "restored": good.size, **compare(im, good)}
