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
    # Tk ставит иконку как bitmap без альфы — Windows 11 рисует её на серой
    # подложке. Ставим HICON прямо из .ico: там альфа есть, подложки нет.
    try:
        import ctypes

        user32 = ctypes.windll.user32
        win.update_idletasks()
        hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        path = str(ASSETS / "grasint.ico")
        for which, size in ((0, 16), (1, 32)):
            handle = user32.LoadImageW(None, path, 1, size, size, 0x10)
            if handle:
                user32.SendMessageW(hwnd, 0x0080, which, handle)
    except Exception:  # noqa: BLE001
        pass
