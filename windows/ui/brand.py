"""Логотип GRASINT: картинка для боковой панели и значок окна. Если файлов нет, интерфейс остаётся с текстовым названием."""
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"


def _image(im, width):
    import customtkinter as ctk
    return ctk.CTkImage(light_image=im, dark_image=im,
                        size=(width, max(1, int(width * im.height / im.width))))


def logo(width=150):
    """CTkImage логотипа (белый на прозрачном) или None."""
    try:
        from PIL import Image
        im = Image.open(ASSETS / "grasint_logo.png").convert("RGBA")
        return _image(im, width)
    except Exception:  # noqa: BLE001
        return None


def emblem(width=120):
    """Только круговая эмблема без нижней надписи GRASINT."""
    try:
        from PIL import Image
        im = Image.open(ASSETS / "grasint_logo.png").convert("RGBA")
        im = im.crop((0, 0, im.width, int(im.height * 0.84)))
        return _image(im, width)
    except Exception:  # noqa: BLE001
        return None


def apply_icon(win):
    """Значок окна (панель задач, заголовок)."""
    try:
        import tkinter as tk
        win._grasint_icon = tk.PhotoImage(file=str(ASSETS / "grasint_icon.png"))
        win.iconphoto(True, win._grasint_icon)
    except Exception:  # noqa: BLE001
        pass
    # Windows: .ico содержит размеры 16–256 px, поэтому в панели задач
    # и в Alt+Tab значок остаётся резким, а не мыльным из одного PNG.
    try:
        win.iconbitmap(str(ASSETS / "grasint.ico"))
    except Exception:  # noqa: BLE001
        pass
