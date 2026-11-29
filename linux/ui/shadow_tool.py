"""Измерение тени прямо на фото: три клика — основание предмета, его верх, конец тени.
Результат (высота и длина в пикселях) подставляется на вкладку SunCalc."""
import math
import tkinter as tk

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from . import theme as T
from .floating import InWindow
from .theme import C

STEPS = [
    ("1. Основание предмета", "Щёлкните точку, где вертикальный предмет (столб, стена, человек) касается земли.", "#4ade80"),
    ("2. Верх предмета", "Щёлкните самую верхнюю точку этого же предмета.", "#7c9bff"),
    ("3. Конец тени", "Щёлкните конец его тени на земле (тень идёт от основания).", "#fbbf24"),
]


class ShadowTool(InWindow):
    def __init__(self, app, image_path, on_done, on_geom=None):
        super().__init__(app)
        self.title("Измерить тень на фото")
        self.geometry("980x720")
        self.minsize(720, 520)
        self.configure(fg_color=C["bg"])
        self.on_done = on_done
        self.on_geom = on_geom          # необязательно: получает точки (основание, верх, конец тени) и размер кадра
        self.pts = []  # точки в координатах исходного изображения
        self.img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self._tk = None
        self._drag = None

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 6))
        self.step_title = T.label(top, "", 15, weight="bold")
        self.step_title.pack(anchor="w")
        self.step_hint = T.muted(top, "", 12, wraplength=900)
        self.step_hint.pack(anchor="w")

        self.cv = tk.Canvas(self, bg="#07080b", highlightthickness=0, cursor="crosshair")
        self.cv.pack(fill="both", expand=True, padx=16, pady=6)
        self.cv.bind("<Configure>", lambda e: self._fit() if not self._tk else self._redraw())
        self.cv.bind("<Button-1>", self._press)
        self.cv.bind("<B1-Motion>", self._motion)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<MouseWheel>", self._wheel)
        self.cv.bind("<Button-4>", lambda e: self._zoom(e, 1.2))
        self.cv.bind("<Button-5>", lambda e: self._zoom(e, 1 / 1.2))
        self.cv.bind("<Button-3>", self._pan_start)
        self.cv.bind("<B3-Motion>", self._pan_move)

        bot = ctk.CTkFrame(self, fg_color="transparent")
        bot.pack(fill="x", padx=16, pady=(4, 14))
        self.result = T.muted(bot, "", 13)
        self.result.pack(side="left")
        self.apply_btn = T.button(bot, "Подставить в SunCalc", self._apply, "primary", width=190, state="disabled")
        self.apply_btn.pack(side="right")
        T.button(bot, "Сбросить", self._reset, width=100).pack(side="right", padx=8)
        T.button(bot, "Отменить точку", self._undo, "quiet", width=130).pack(side="right")
        T.muted(self, "Колесо — масштаб, правая кнопка — сдвиг.", 11,
                wraplength=900).pack(anchor="w", padx=16, pady=(0, 10))
        self._update_text()
        self.after(250, self.lift)

    # ---- преобразования ----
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
        # показываем только видимую часть, чтобы при большом масштабе не создавать гигантскую картинку
        x0, y0 = self._to_img(0, 0)
        x1, y1 = self._to_img(w, h)
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(self.img.width, math.ceil(x1)), min(self.img.height, math.ceil(y1))
        if x1 > x0 and y1 > y0:
            crop = self.img.crop((x0, y0, x1, y1))
            size = (max(1, int((x1 - x0) * self.scale)), max(1, int((y1 - y0) * self.scale)))
            self._tk = ImageTk.PhotoImage(crop.resize(size, Image.BILINEAR if self.scale < 1 else Image.NEAREST))
            px, py = self._to_cv(x0, y0)
            cv.create_image(px, py, image=self._tk, anchor="nw")
        cpts = [self._to_cv(*p) for p in self.pts]
        for i in range(len(cpts) - 1):
            cv.create_line(*cpts[i], *cpts[i + 1], fill=STEPS[i + 1][2], width=2)
        if len(cpts) == 3:
            cv.create_line(*cpts[0], *cpts[2], fill=STEPS[2][2], width=2)
        for i, (x, y) in enumerate(cpts):
            cv.create_oval(x - 5, y - 5, x + 5, y + 5, outline=STEPS[i][2], width=2)
            cv.create_text(x + 10, y - 10, text=str(i + 1), fill=STEPS[i][2], font=T.font(12, "bold"))

    # ---- мышь ----
    def _press(self, e):
        self._drag = (e.x, e.y)

    def _motion(self, e):
        pass

    def _release(self, e):
        if not self._drag or math.hypot(e.x - self._drag[0], e.y - self._drag[1]) > 4:
            return
        if len(self.pts) >= 3:
            return
        x, y = self._to_img(e.x, e.y)
        if 0 <= x <= self.img.width and 0 <= y <= self.img.height:
            self.pts.append((x, y))
            self._redraw()
            self._update_text()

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
        x, y, ox, oy = self._pan
        self.ox, self.oy = ox + e.x - x, oy + e.y - y
        self._redraw()

    # ---- состояние ----
    def measure(self):
        """(высота, длина) в пикселях или None, если точек меньше трёх."""
        if len(self.pts) < 3:
            return None
        b, t, s = self.pts
        return math.dist(b, t), math.dist(b, s)

    def _update_text(self):
        n = len(self.pts)
        if n < 3:
            t, h, _ = STEPS[n]
            self.step_title.configure(text=t)
            self.step_hint.configure(text=h)
            self.result.configure(text="")
            self.apply_btn.configure(state="disabled")
        else:
            H, L = self.measure()
            self.step_title.configure(text="Готово")
            self.step_hint.configure(text="Проверьте точки; при необходимости отмените последнюю и поставьте заново.")
            if H < 3:
                self.result.configure(text="Предмет слишком мал — точки совпали.", text_color=C["bad"])
                self.apply_btn.configure(state="disabled")
            else:
                self.result.configure(text=f"высота {H:.0f} px  ·  тень {L:.0f} px  ·  тень/высота = {L / H:.2f}",
                                      text_color=C["text"])
                self.apply_btn.configure(state="normal")

    def _undo(self):
        if self.pts:
            self.pts.pop()
            self._redraw()
            self._update_text()

    def _reset(self):
        self.pts.clear()
        self._redraw()
        self._update_text()

    def _apply(self):
        m = self.measure()
        if m and m[0] >= 3:
            if self.on_geom:
                b, t, sh = self.pts
                self.on_geom({"base": b, "top": t, "tip": sh, "W": self.img.width, "H": self.img.height})
            self.on_done(*m)
            self.destroy()
