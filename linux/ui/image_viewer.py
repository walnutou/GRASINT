"""Просмотрщик изображения поверх окна программы (не отдельное окно): зум колесом, панорамирование правой кнопкой.
Открывается двойным щелчком где угодно, закрывается по Esc или кнопкой «Закрыть»."""
import math
import tkinter as tk

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from . import theme as T
from .floating import InWindow
from .theme import C


class ImageViewer(InWindow):
    def __init__(self, master, image_path, title=None):
        super().__init__(master)
        self.title(title or str(image_path).split("/")[-1])
        self.geometry("1100x780")
        self.minsize(600, 400)
        self.configure(fg_color=C["bg"])

        self.img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self._tk = None
        self._pan = None

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(10, 4))
        T.muted(top, "Колесо — масштаб, правая кнопка — сдвиг, Esc — закрыть",
                11).pack(side="left")
        T.button(top, "Закрыть", self.destroy, "ghost", width=100, height=28).pack(side="right")

        self.cv = tk.Canvas(self, bg="#07080b", highlightthickness=0)
        self.cv.pack(fill="both", expand=True, padx=14, pady=(4, 14))
        self.cv.bind("<Configure>", lambda e: self._fit() if not self._tk else self._redraw())
        self.cv.bind("<MouseWheel>", self._wheel)
        self.cv.bind("<Button-4>", lambda e: self._zoom(e, 1.2))
        self.cv.bind("<Button-5>", lambda e: self._zoom(e, 1 / 1.2))
        self.cv.bind("<Button-3>", self._pan_start)
        self.cv.bind("<B3-Motion>", self._pan_move)
        self.bind("<Escape>", lambda e: self.destroy())
        self.after(200, self.lift)

    # ---- преобразования координат ----
    def _to_cv(self, x, y):
        return x * self.scale + self.ox, y * self.scale + self.oy

    def _to_img(self, cx, cy):
        return (cx - self.ox) / self.scale, (cy - self.oy) / self.scale

    def _fit(self):
        w, h = max(self.cv.winfo_width(), 200), max(self.cv.winfo_height(), 200)
        self.scale = min(w / self.img.width, h / self.img.height)
        self.ox = (w - self.img.width * self.scale) / 2
        self.oy = (h - self.img.height * self.scale) / 2
        self._redraw()

    def _redraw(self):
        cv = self.cv
        cv.delete("all")
        w, h = max(cv.winfo_width(), 50), max(cv.winfo_height(), 50)
        # видимая часть исходного изображения (чтобы не создавать огромную картинку при большом зуме)
        x0, y0 = self._to_img(0, 0)
        x1, y1 = self._to_img(w, h)
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(self.img.width, math.ceil(x1)), min(self.img.height, math.ceil(y1))
        if x1 > x0 and y1 > y0:
            crop = self.img.crop((x0, y0, x1, y1))
            size = (max(1, int((x1 - x0) * self.scale)), max(1, int((y1 - y0) * self.scale)))
            resample = Image.BILINEAR if self.scale < 1 else Image.NEAREST
            self._tk = ImageTk.PhotoImage(crop.resize(size, resample))
            px, py = self._to_cv(x0, y0)
            cv.create_image(px, py, image=self._tk, anchor="nw")

    # ---- мышь ----
    def _wheel(self, e):
        self._zoom(e, 1.2 if e.delta > 0 else 1 / 1.2)

    def _zoom(self, e, f):
        new = min(max(self.scale * f, 0.05), 20)
        f = new / self.scale
        self.ox = e.x - (e.x - self.ox) * f
        self.oy = e.y - (e.y - self.oy) * f
        self.scale = new
        self._redraw()

    def _pan_start(self, e):
        self._pan = (e.x, e.y, self.ox, self.oy)

    def _pan_move(self, e):
        if not self._pan:
            return
        x, y, ox, oy = self._pan
        self.ox, self.oy = ox + e.x - x, oy + e.y - y
        self._redraw()