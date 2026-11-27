"""Разметка одинаковых элементов на фото (опоры моста, столбы, колонны).
Клик — поставить отметку, правый клик по отметке или «Отменить» — убрать. «Найти автоматически» запускает нейросеть,
отметки потом можно поправить. Результат (точки и размер фото) уходит в блок «Здание»."""
import math
import threading
import tkinter as tk

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from . import theme as T
from .floating import InWindow
from .theme import C


class MarkTool(InWindow):
    def __init__(self, app, image_path, on_done, auto_fn, marks=None, line=False, title=None, hint=None, nmin=None,
                 keep_order=False):
        super().__init__(app)
        self.app, self.on_done, self.auto_fn, self.path = app, on_done, auto_fn, image_path
        self.line = line
        self.keep_order = keep_order
        self.nmin = nmin or (3 if line else 5)
        self.pts = [tuple(p) for p in (marks or [])]
        self.img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self._tk = None
        self._drag = None
        self._pan = None
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 6))
        T.label(top, title or ("Проведите линию гор" if line else "Отметьте одинаковые элементы"), 15, weight="bold").pack(anchor="w")
        T.muted(top, hint or "Кликайте точки вдоль верхнего края гор на фоне неба слева направо (3 и больше). Берите только там, где "
                     "гора видна целиком до неба, дома и деревья обходите. Правый клик по точке удаляет её, колесо — масштаб."
                if line else "Опоры моста, столбы, колонны, фонари: по одной точке на каждый, у основания или по центру, "
                     "все в одном ряду. Нужно от 5, лучше 8–15. Правый клик по точке удаляет её, колесо — масштаб, "
                     "правая кнопка с движением — сдвиг.", 12, wraplength=900).pack(anchor="w")
        self.cv = tk.Canvas(self, bg="#07080b", highlightthickness=0, cursor="crosshair")
        self.cv.pack(fill="both", expand=True, padx=16, pady=6)
        self.cv.bind("<Configure>", lambda e: self._fit() if not self._tk else self._redraw())
        self.cv.bind("<Button-1>", lambda e: setattr(self, "_drag", (e.x, e.y)))
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<MouseWheel>", lambda e: self._zoom(e, 1.2 if e.delta > 0 else 1 / 1.2))
        self.cv.bind("<Button-4>", lambda e: self._zoom(e, 1.2))
        self.cv.bind("<Button-5>", lambda e: self._zoom(e, 1 / 1.2))
        self.cv.bind("<Button-3>", self._right)
        self.cv.bind("<B3-Motion>", self._pan_move)
        self.cv.bind("<ButtonRelease-3>", self._right_up)
        bot = ctk.CTkFrame(self, fg_color="transparent")
        bot.pack(fill="x", padx=16, pady=(4, 14))
        self.info = T.muted(bot, "", 13)
        self.info.pack(side="left")
        self.ok = T.button(bot, "Готово", self._apply, "primary", width=120, state="disabled")
        self.ok.pack(side="right")
        T.button(bot, "Закрыть", self.destroy, "ghost", width=100).pack(side="right", padx=8)
        T.button(bot, "Сбросить", self._reset, width=100).pack(side="right")
        T.button(bot, "Отменить", self._undo, "quiet", width=100).pack(side="right", padx=8)
        self.auto_btn = T.button(bot, "Найти автоматически (ИИ)", self._auto, width=230)
        self.auto_btn.pack(side="right", padx=8)
        self._upd()
        self.after(250, self.lift)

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
        if self.line and len(self.pts) > 1:
            cl = [c for p in sorted(self.pts) for c in self._to_cv(*p)]
            cv.create_line(*cl, fill="#4ade80", width=2)
        many = len(self.pts) > 40                 # сотни значков с подписями тормозят: рисуем только точки
        for i, (x, y) in enumerate(sorted(self.pts)):
            cx, cy = self._to_cv(x, y)
            if many:
                if i % 4 == 0:
                    cv.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, outline="#4ade80", width=2)
                continue
            cv.create_line(cx, cy - 14, cx, cy + 14, fill="#4ade80", width=2)
            cv.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, outline="#4ade80", width=2)
            cv.create_text(cx + 10, cy - 14, text=str(i + 1), fill="#4ade80", font=T.font(12, "bold"))

    def _release(self, e):
        if not self._drag or math.hypot(e.x - self._drag[0], e.y - self._drag[1]) > 4:
            return
        x, y = self._to_img(e.x, e.y)
        if 0 <= x <= self.img.width and 0 <= y <= self.img.height:
            self.pts.append((x, y))
            self._redraw()
            self._upd()

    def _right(self, e):
        self._pan = (e.x, e.y, self.ox, self.oy, False)

    def _pan_move(self, e):
        if self._pan:
            x, y, ox, oy, moved = self._pan
            if moved or math.hypot(e.x - x, e.y - y) > 4:
                self._pan = (x, y, ox, oy, True)
                self.ox, self.oy = ox + e.x - x, oy + e.y - y
                self._redraw()

    def _right_up(self, e):
        if self._pan and not self._pan[4] and self.pts:      # правый клик без сдвига: удалить ближайшую отметку
            def d(p):
                cx, cy = self._to_cv(*p)
                return math.hypot(cx - e.x, cy - e.y)
            best = min(self.pts, key=d)
            if d(best) < 24:
                self.pts.remove(best)
                self._redraw()
                self._upd()
        self._pan = None

    def _zoom(self, e, f):
        new = min(max(self.scale * f, 0.05), 20)
        f = new / self.scale
        self.ox = e.x - (e.x - self.ox) * f
        self.oy = e.y - (e.y - self.oy) * f
        self.scale = new
        self._redraw()

    def _upd(self):
        n = len(self.pts)
        self.info.configure(text=f"Отмечено: {n}" + ("" if n >= self.nmin else f" (нужно не меньше {self.nmin})"),
                            text_color=C["text"] if n >= self.nmin else C["mute"])
        self.ok.configure(state="normal" if n >= self.nmin else "disabled")

    def _undo(self):
        if self.pts:
            self.pts.pop()
            self._redraw()
            self._upd()

    def _reset(self):
        self.pts.clear()
        self._redraw()
        self._upd()

    def _auto(self):
        self.auto_btn.configure(state="disabled", text="Нейросеть работает…")

        def work():
            try:
                res, err = self.auto_fn(self.path), None
            except Exception as e:  # noqa: BLE001
                res, err = None, (str(e).splitlines() or [e.__class__.__name__])[0][:200]
            self.app.events.put(("call", lambda: self._auto_done(res, err)))
        threading.Thread(target=work, daemon=True).start()

    def _auto_done(self, res, err):
        try:
            self.auto_btn.configure(state="normal", text="Найти автоматически (ИИ)")
            if err:
                return self.info.configure(text=err, text_color=C["bad"])
            marks = res["marks"]
            if len(marks) < 3:
                return self.info.configure(text="Нейросеть не нашла " + ("горы на фоне неба" if self.line else "ряд одинаковых элементов") + ": отметьте вручную.",
                                           text_color=C["warn"])
            self.pts = [tuple(p) for p in marks]
            self._redraw()
            self._upd()
            self.info.configure(text=f"Нейросеть нашла точек: {len(marks)}. Проверьте: лишние уберите правым кликом, "
                                     f"пропущенные добавьте.", text_color=C["text"])
        except tk.TclError:
            pass

    def _apply(self):
        if len(self.pts) >= self.nmin:
            pts = list(self.pts) if self.keep_order else sorted(self.pts)
            self.on_done(pts, self.img.width, self.img.height)
            self.destroy()
