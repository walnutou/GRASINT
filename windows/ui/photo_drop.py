"""Крупный блок с фото для страницы: показывает фото из Analysis (или своё), 1 клик — на весь экран,
2 клика подряд — выбрать другое, Ctrl+V с мышью над блоком — вставить из буфера, можно перетащить файл."""
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image, ImageOps

from . import theme as T
from .image_viewer import ImageViewer
from .photo_pick import clipboard_image
from .theme import C

_CACHE = {}          # (путь, время изменения, размер) → CTkImage: перерисовка страницы не читает фото заново


def _preview(path, size):
    try:
        key = (path, Path(path).stat().st_mtime_ns, size)
    except OSError:
        return None
    if key not in _CACHE:
        if len(_CACHE) > 16:
            _CACHE.pop(next(iter(_CACHE)))
        try:
            with Image.open(path) as im0:
                im0.draft("RGB", (size[0] * 2, size[1] * 2))
                im = ImageOps.exif_transpose(im0).convert("RGB")
            im.thumbnail(size)
            _CACHE[key] = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
        except Exception:  # noqa: BLE001
            _CACHE[key] = None
    return _CACHE[key]


class PhotoDrop(ctk.CTkFrame):
    def __init__(self, master, app, on_change=None, size=(380, 140), height=236):
        super().__init__(master, fg_color="transparent", height=0)
        self.app, self.on_change, self.size = app, on_change, size
        self.path = None                      # фото, выбранное здесь; None — берётся фото из Analysis
        self._shown = object()
        self._timer, self._press = None, None
        self.paste_handler = self.paste_image         # Ctrl+V с мышью над блоком (App._paste ищет этот атрибут вверх по виджетам)
        self.drop_handler = self.set_photo            # файл, брошенный на блок

        self.drop = ctk.CTkFrame(self, height=height, fg_color=C["card2"], corner_radius=2,
                                 border_width=2, border_color=C["line"])
        self.drop.pack(fill="x")
        self.drop.pack_propagate(False)
        self.inner = ctk.CTkFrame(self.drop, fg_color="transparent")
        self.inner.place(relx=0.5, rely=0.5, anchor="center")
        self.prev = ctk.CTkLabel(self.inner, text="", fg_color="transparent")
        self.title = T.label(self.inner, "", 15, weight="bold", anchor="center",
                             wraplength=max(120, size[0] - 24))
        self.title.pack()
        self.hint = T.muted(self.inner, "", 12, anchor="center", justify="center",
                            wraplength=max(120, size[0] - 24))
        self.hint.pack(pady=(4, 0))
        for w in (self.drop, self.inner, self.prev, self.title, self.hint):
            w.bind("<ButtonPress-1>", self._on_press)
            w.bind("<ButtonRelease-1>", self._on_release)
            w.bind("<Double-Button-1>", self._on_double)
            try:
                w.configure(cursor="hand2")
            except Exception:  # noqa: BLE001
                pass
        row = ctk.CTkFrame(self, fg_color="transparent", height=0)
        row.pack(fill="x", pady=(4, 0))
        self.src = T.muted(row, "", 11)
        self.src.pack(side="left")
        self.reset_btn = T.button(row, "Как на Analysis", self.reset, "quiet", width=140, height=24)
        # Кнопка на случай, если Ctrl+V «не долетает» (фокус, раскладка):
        # всегда можно вставить картинку из буфера одним кликом.
        self.paste_btn = T.button(row, "Вставить", self.paste_image, "quiet", width=100, height=24)
        self.paste_btn.pack(side="right", padx=(0, 8))
        self.refresh()

    # ---- какое фото показываем ----
    def effective(self):
        if self.path and Path(self.path).is_file():
            return self.path, "своё фото"
        self.path = None
        f = (self.app.sess or {}).get("file")
        if f and Path(f).is_file():
            return f, "фото из Analysis"
        return None, ""

    def refresh(self):
        path, src = self.effective()
        state = (path, src)
        if state == self._shown:
            return
        self._shown = state
        if path:
            img = _preview(path, self.size)
            self.prev.configure(image=img, text="" if img else "не удалось показать")
            if not self.prev.winfo_manager():
                self.prev.pack(before=self.title)
            self.title.configure(text=Path(path).name)
            self.hint.configure(text="1 клик — открыть на весь экран  ·  2 клика подряд — выбрать другое фото\n"
                                     "Ctrl+V с мышью над блоком — вставить из буфера")
            self.src.configure(text="Источник: " + src)
        else:
            self.prev.pack_forget()
            self.title.configure(text="Нет фото")
            self.hint.configure(text="Загрузите фото на вкладке Analysis или нажмите сюда, чтобы выбрать  ·  "
                                     "Ctrl+V — вставить из буфера")
            self.src.configure(text="")
        if path:
            try:
                self.app.note_photo(path)
            except Exception:  # noqa: BLE001
                pass
        if self.path:
            self.reset_btn.pack(side="right")
        else:
            self.reset_btn.pack_forget()

    # ---- действия ----
    def set_photo(self, path):
        self.path = path
        self.refresh()
        if self.on_change:
            self.on_change()

    def reset(self):
        self.set_photo(None)

    def pick(self):
        f = filedialog.askopenfilename(title="Фото (например, снимок дома)",
                                       filetypes=[("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp"), ("Все файлы", "*.*")])
        if not f:
            return
        try:
            with Image.open(f) as im:
                im.verify()
        except Exception:  # noqa: BLE001
            return self.app.toast("Не удалось открыть файл как изображение")
        self.set_photo(f)

    def paste_image(self):
        f = clipboard_image(self.app)
        if f:
            self.set_photo(f)

    def open_full(self):
        self._timer = None
        path = self.effective()[0]
        if not path:
            return self.pick()
        try:
            ImageViewer(self.winfo_toplevel(), path)
        except Exception as e:  # noqa: BLE001
            self.app.toast(f"Не удалось открыть фото: {e}")

    # ---- 1 клик — просмотр, 2 клика — выбор другого ----
    def _on_press(self, e):
        self._press = (e.x_root, e.y_root)
        # клик по блоку должен отдавать клавиатурный фокус окну:
        # иначе Ctrl+V уходит «в никуда», пока не щёлкнешь по полю ввода
        try:
            self.winfo_toplevel().focus_force()
        except Exception:  # noqa: BLE001
            pass

    def _on_release(self, e):
        if self._press is None:
            return
        dx, dy = e.x_root - self._press[0], e.y_root - self._press[1]
        self._press = None
        if abs(dx) > 4 or abs(dy) > 4:
            return
        if self._timer is not None:
            self.after_cancel(self._timer)
        self._timer = self.after(250, self.open_full)          # ждём: вдруг это двойной клик

    def _on_double(self, _e):
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self.pick()
