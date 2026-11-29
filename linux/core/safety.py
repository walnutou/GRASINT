"""Ограничения на недоверенные файлы: слишком большие файлы и «бомбы» из пикселей не открываются."""
from pathlib import Path

from PIL import Image

MAX_BYTES = 80 * 1024 * 1024        # файл больше — отклоняем (обычное фото весит до 20–30 МБ)
MAX_PIXELS = 150_000_000            # ~12000×12000; больше — риск съесть всю память при открытии
MAX_DOWNLOAD = 8 * 1024 * 1024      # фото, скачанное из интернета (эталоны, камеры): не больше 8 МБ

Image.MAX_IMAGE_PIXELS = MAX_PIXELS  # Pillow сам откажется открывать явные «бомбы»


def check_image(path):
    """(ok, сообщение). Смотрит только заголовок: картинку целиком не декодирует."""
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError as e:
        return False, f"«{p.name}» не читается: {e.strerror or e}"
    if size > MAX_BYTES:
        return False, f"«{p.name}» слишком большой ({size // 1048576} МБ, предел {MAX_BYTES // 1048576} МБ)."
    try:
        with Image.open(p) as im:
            w, h = im.size
    except Exception:  # noqa: BLE001  — повреждённые файлы отсеет validate_image
        return True, ""
    if w * h > MAX_PIXELS:
        return False, f"«{p.name}» слишком большое по размеру ({w}×{h} пикселей, предел {MAX_PIXELS // 1_000_000} млн)."
    return True, ""


def small_enough(resp, limit=MAX_DOWNLOAD) -> bool:
    """Ответ сервера не больше limit байт (по заголовку и по факту)."""
    try:
        if int(resp.headers.get("Content-Length", 0)) > limit:
            return False
    except (TypeError, ValueError):
        pass
    return len(resp.content) <= limit
