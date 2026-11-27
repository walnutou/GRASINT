"""Выделение здания на фото: рамка мышью → кроп → поиск по фрагменту.

Нужно, когда в кадре много всего, а интересует одно здание. Кроп сохраняется
в кэш и уходит в обычный анализ: GeoCLIP видит только фрагмент и не
отвлекается на фон.
"""
from __future__ import annotations

import hashlib
import math
import time
import tkinter as tk
from pathlib import Path

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from . import theme as T
from .floating import InWindow

CACHE = Path.home() / ".cache" / "GRASINT" / "crops"


class CropTool(InWindow):
    def __init__(self, app, image_path, on_done, title=None):
        super().__init__(app)
        self.app, self.on_done, self.src_path = app, on_done, Path(image_path)
        self.img = ImageOps.exif_transpose(Image.open(self.src_path)).convert("RGB")
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self._tk = None
        self._start = None
        self._rect = None          # (x0, y0, x1, y1) в координатах холста
        self._pan = None

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 4))
        T.label(top, title or "Выделите здание", 15, weight="bold").pack(anchor="w")
        T.muted(top, "Проведите рамку вокруг здания. Колесо — масштаб, правая кнопка "
                     "с движением — сдвиг. В анализ уйдёт только фрагмент.", 12,
                wraplength=900).pack(anchor="w")

        self.cv = tk.Canvas(self, bg="#07080b", highlightthickness=0, cursor="crosshair")
        self.cv.pack(fill="both", expand=True, padx=16, pady=6)
        self.cv.bind("<Configure>", lambda e: self._fit() if not self._tk else self._redraw())
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._drag)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<MouseWheel>", lambda e: self._zoom(1.2 if e.delta > 0 else 1 / 1.2))
        self.cv.bind("<Button-4>", lambda e: self._zoom(1.2))
        self.cv.bind("<Button-5>", lambda e: self._zoom(1 / 1.2))
        self.cv.bind("<ButtonPress-3>", lambda e: setattr(self, "_pan", (e.x, e.y, self.ox, self.oy)))
        self.cv.bind("<B3-Motion>", self._pan_move)

        bot = ctk.CTkFrame(self, fg_color="transparent")
        bot.pack(fill="x", padx=16, pady=(4, 14))
        self.go = T.button(bot, "Найти по фрагменту", self._apply, "primary", width=200)
        self.go.pack(side="left")
        self.go.configure(state="disabled")
        T.button(bot, "Сбросить", self._reset, "quiet", width=100).pack(side="left", padx=8)
        T.button(bot, "Отмена", self.destroy, "ghost", width=100).pack(side="right")
        self.info = T.muted(bot, "рамка не выбрана", 11)
        self.info.pack(side="left", padx=10)
        self.after(250, self.lift)

    # ---------------------------------------------------------- геометрия
    def _fit(self):
        w, h = max(self.cv.winfo_width(), 200), max(self.cv.winfo_height(), 200)
        self.scale = min(w / self.img.width, h / self.img.height)
        self.ox = (w - self.img.width * self.scale) / 2
        self.oy = (h - self.img.height * self.scale) / 2
        self._redraw()

    def _to_img(self, cx, cy):
        return (cx - self.ox) / self.scale, (cy - self.oy) / self.scale

    def _redraw(self):
        cv = self.cv
        cv.delete("all")
        w, h = max(cv.winfo_width(), 50), max(cv.winfo_height(), 50)
        x0, y0 = self._to_img(0, 0)
        x1, y1 = self._to_img(w, h)
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(self.img.width, math.ceil(x1)), min(self.img.height, math.ceil(y1))
        if x1 > x0 and y1 > y0:
            crop = self.img.crop((x0, y0, x1, y1))
            size = (max(1, int((x1 - x0) * self.scale)), max(1, int((y1 - y0) * self.scale)))
            self._tk = ImageTk.PhotoImage(crop.resize(size, Image.BILINEAR if self.scale < 1 else Image.NEAREST))
            px, py = x0 * self.scale + self.ox, y0 * self.scale + self.oy
            cv.create_image(px, py, image=self._tk, anchor="nw")
        if self._rect:
            a, b, c, d = self._rect
            cv.create_rectangle(a, b, c, d, outline="#4ade80", width=2, dash=(5, 3))

    def _press(self, e):
        self._start = (e.x, e.y)
        self._rect = None
        self.go.configure(state="disabled")

    def _drag(self, e):
        if not self._start:
            return
        x0, y0 = self._start
        self._rect = (min(x0, e.x), min(y0, e.y), max(x0, e.x), max(y0, e.y))
        self._redraw()

    def _release(self, e):
        if not self._start:
            return
        x0, y0 = self._start
        self._start = None
        if math.hypot(e.x - x0, e.y - y0) < 12:
            self._rect = None
            self.go.configure(state="disabled")
            self.info.configure(text="рамка слишком маленькая")
            return self._redraw()
        self._rect = (min(x0, e.x), min(y0, e.y), max(x0, e.x), max(y0, e.y))
        a, b, c, d = self._rect
        iw, ih = abs(c - a) / self.scale, abs(d - b) / self.scale
        self.info.configure(text=f"фрагмент {int(iw)}×{int(ih)} px")
        self.go.configure(state="normal")
        self._redraw()

    def _zoom(self, f):
        if not self._rect and not self._tk:
            return
        cx, cy = self.cv.winfo_width() / 2, self.cv.winfo_height() / 2
        ix, iy = self._to_img(cx, cy)
        self.scale = max(0.05, min(8.0, self.scale * f))
        self.ox = cx - ix * self.scale
        self.oy = cy - iy * self.scale
        self._rect = None
        self.go.configure(state="disabled")
        self._redraw()

    def _pan_move(self, e):
        if not self._pan:
            return
        x, y, ox, oy = self._pan
        self.ox, self.oy = ox + (e.x - x), oy + (e.y - y)
        self._rect = None
        self.go.configure(state="disabled")
        self._redraw()

    def _reset(self):
        self._rect = None
        self._tk = None
        self.go.configure(state="disabled")
        self.info.configure(text="рамка не выбрана")
        self._fit()

    def _apply(self):
        if not self._rect:
            return
        a, b, c, d = self._rect
        x0, y0 = self._to_img(a, b)
        x1, y1 = self._to_img(c, d)
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(self.img.width, int(x1)), min(self.img.height, int(y1))
        if x1 - x0 < 24 or y1 - y0 < 24:
            return self.info.configure(text="слишком маленький фрагмент")
        crop = self.img.crop((x0, y0, x1, y1))
        CACHE.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(f"{self.src_path}|{x0},{y0},{x1},{y1}|{time.time_ns()}".encode(), usedforsecurity=False).hexdigest()[:16]
        out = CACHE / f"{self.src_path.stem}_crop_{key}.jpg"
        crop.save(out, quality=92)
        self.on_done(str(out))
        self.destroy()
