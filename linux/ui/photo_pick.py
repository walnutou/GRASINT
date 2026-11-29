"""Небольшой выбор фото для отдельного блока: своё фото → общее фото вкладки Street → фото из Analysis."""
import time
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image, ImageOps

from core.paths import CACHE_DIR
from . import theme as T
from .theme import C

_IMG_SUFFIX = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}


def clipboard_image(app):
    """Путь к картинке из буфера обмена (сохраняет её во временный файл) или None; причину показывает тостом."""
    try:
        from PIL import ImageGrab

        data = ImageGrab.grabclipboard()
    except Exception as e:  # noqa: BLE001
        app.toast(f"Буфер обмена недоступен: {e}")
        return None
    if isinstance(data, list):
        files = [f for f in data if Path(f).suffix.lower() in _IMG_SUFFIX and Path(f).is_file()]
        if not files:
            app.toast("В буфере нет изображений")
            return None
        return str(files[0])
    if data is None:
        app.toast("В буфере обмена нет картинки")
        return None
    f = CACHE_DIR / f"clipboard_block_{time.strftime('%Y%m%d_%H%M%S')}.png"
    try:
        data.save(f)
    except Exception as e:  # noqa: BLE001
        app.toast(f"Не удалось сохранить: {e}")
        return None
    return str(f)

_THUMBS = {}          # (путь, время изменения) → миниатюра: перерисовки страницы не должны каждый раз читать фото с диска


def _thumb(path):
    try:
        key = (path, Path(path).stat().st_mtime_ns)
    except OSError:
        return None
    if key not in _THUMBS:
        if len(_THUMBS) > 24:
            _THUMBS.pop(next(iter(_THUMBS)))
        try:
            with Image.open(path) as im:
                im.draft("RGB", (320, 240))                 # JPEG читается уменьшенным — в разы быстрее
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((84, 56))
                _THUMBS[key] = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
        except Exception:  # noqa: BLE001
            _THUMBS[key] = None
    return _THUMBS[key]


class PhotoPick(ctk.CTkFrame):
    """Строка: миниатюра, имя файла и кнопки «Выбрать фото…» / «Как на Analysis».
    .path — выбранное в этом блоке фото или None. Если None, берётся общее фото Street (app.shared_photo — последнее
    выбранное в любом блоке), а если и его нет — фото из Analysis."""

    def __init__(self, master, app, on_change=None):
        super().__init__(master, fg_color=C["card2"], corner_radius=2)
        self.app, self.on_change, self.path = app, on_change, None
        self._shown = object()                              # что сейчас нарисовано: перерисовываем только при изменении
        self.thumb = ctk.CTkLabel(self, text="", width=84, height=56, fg_color="transparent")
        self.thumb.pack(side="left", padx=(10, 8), pady=8)
        self.thumb.bind("<Button-1>", lambda _e: self._click())         # клик: есть фото — на весь экран, нет — выбрать
        mid = ctk.CTkFrame(self, fg_color="transparent")
        mid.pack(side="left", fill="x", expand=True)
        self.title = T.label(mid, "", 13, weight="bold")
        self.title.pack(anchor="w")
        self.sub = T.muted(mid, "", 11)
        self.sub.pack(anchor="w")
        for w in (mid, self.title, self.sub):
            w.bind("<Button-1>", lambda _e: self._click())
        self.reset_btn = T.button(self, "Как на Analysis", self.reset, "quiet", width=130, height=28)
        T.button(self, "Выбрать фото…", self.pick, "ghost", width=140, height=28).pack(side="right", padx=(4, 10))
        self._reset_visible = False
        self.paste_handler = self.paste_image       # Ctrl+V с указателем мыши над этим блоком вставляет картинку сюда
        self.drop_handler = self.drop_file          # файл, брошенный на этот блок, становится его фото
        self.refresh()

    def effective(self):
        """(путь, откуда): своё фото блока, общее фото Street, фото из Analysis или (None, '')."""
        if self.path and Path(self.path).is_file():
            return self.path, "своё фото"
        self.path = None
        sh = getattr(self.app, "shared_photo", None)
        if sh and Path(sh).is_file():
            return sh, "общее фото Street"
        f = (self.app.sess or {}).get("file")
        if f and Path(f).is_file():
            return f, "фото из Analysis"
        return None, ""

    def override(self):
        """Фото, которое надо использовать вместо фото из сессии Analysis (своё или общее Street), иначе None."""
        path, src = self.effective()
        return path if src in ("своё фото", "общее фото Street") else None

    def pick(self):
        f = filedialog.askopenfilename(title="Фото для этого блока",
                                       filetypes=[("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp"), ("Все файлы", "*.*")])
        if not f:
            return
        try:
            with Image.open(f) as im:
                im.verify()
        except Exception:  # noqa: BLE001
            return self.app.toast("Не удалось открыть файл как изображение")
        self.path = f                       # только для этого блока: остальные свои фото не меняют
        self._changed()

    def paste_image(self):
        f = clipboard_image(self.app)
        if not f:
            return
        self.path = f                       # вставка — только в этот блок
        self._changed()

    def _click(self):
        if self.effective()[0]:
            self.open_full()
        else:
            self.pick()

    def drop_file(self, path):
        self.path = path
        self._changed()

    def _cursor(self, name):
        try:
            self.thumb.configure(cursor=name)
        except Exception:  # noqa: BLE001
            pass

    def open_full(self):
        path, _src = self.effective()
        if not path:
            return
        try:
            from .image_viewer import ImageViewer

            ImageViewer(self.winfo_toplevel(), path)
        except Exception as e:  # noqa: BLE001
            self.app.toast(f"Не удалось открыть фото: {e}")

    def reset(self):
        self.path = None
        self._changed()

    def _changed(self):
        self.refresh()
        if self.on_change:
            self.on_change()

    def refresh(self):
        path, src = self.effective()
        state = (path, src, bool(self.path))
        if state == self._shown:                            # ничего не изменилось — не трогаем виджеты (иначе страница лагает)
            return
        self._shown = state
        if path:
            img = _thumb(path)
            self.thumb.configure(image=img, text="" if img else "—")
            self._cursor("hand2")
            self.title.configure(text=Path(path).name)
            self.sub.configure(text="Источник: " + src)
        else:
            self.thumb.configure(image=None, text="")
            self._cursor("")
            self.title.configure(text="Перетащите изображение сюда")
            self.sub.configure(text="или нажмите, чтобы выбрать  ·  Ctrl+V — вставить из буфера")
        want = bool(self.path)
        if want and not self._reset_visible:
            self.reset_btn.pack(side="right", padx=4)
            self._reset_visible = True
        elif not want and self._reset_visible:
            self.reset_btn.pack_forget()
            self._reset_visible = False
