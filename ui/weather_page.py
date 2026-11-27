"""Страница «Погода»: одна кнопка — погода, температура, ветер, сезон и время суток."""
import threading

import customtkinter as ctk

from core import logbus, weather_photo
from . import theme as T
from .photo_drop import PhotoDrop
from .theme import PAD

log = logbus.get("ui")


class WeatherPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        self.cancel = None
        self.running = False
        self._result = None
        self._run_path = None

        T.title(self.body, "Погода по фото",
                sub="Одна кнопка: погода, температура, ветер, время года и время суток. "
                    "Это оценка по снимку, а не метеостанция.")

        # ---- фото ----
        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Фото", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        self.pick = PhotoDrop(c, self.app, self._photo_changed)
        self.pick.pack(fill="x", padx=18, pady=(8, 6))
        c.paste_handler = self.pick.paste_image
        self.seen = T.muted(c, "", 12, wraplength=780)
        self.seen.pack(anchor="w", padx=18, pady=(0, 14))

        # ---- одна кнопка ----
        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(16, 8))
        self.go = T.button(row, "Определить погоду", self._run, "primary", width=240, height=42)
        self.go.pack(side="left")
        self.stop = T.button(row, "Стоп", self._stop, "ghost", width=90, height=42)
        self.stop.pack(side="left", padx=8)
        self.stop.configure(state="disabled")
        self.prog = T.progress(c, 520)
        self.prog.set(0)
        self.prog.pack(anchor="w", padx=18, pady=(4, 2))
        self.status = T.muted(c, "Выберите фото и нажмите кнопку.", 12, wraplength=780)
        self.status.pack(anchor="w", padx=18, pady=(0, 14))

        # ---- результаты ----
        self.results = ctk.CTkFrame(self.body, fg_color="transparent")
        self.results.pack(fill="x", padx=PAD, pady=(0, 12))

        # ---- ограничения ----
        note = T.card(self.body)
        note.pack(fill="x", padx=PAD, pady=(0, 24))
        T.label(note, "Что важно знать", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 4))
        T.muted(note, "Температура и ветер по одной фотографии определяются только приблизительно: "
                      "показывается диапазон и уверенность. Если в EXIF есть координаты и время, "
                      "температура уточняется по архиву Open-Meteo. Без явных признаков (снег, листва, "
                      "волны, флаг, дым) ответ будет «не определить» — это честнее, чем выдуманное число.",
                 12, wraplength=800).pack(anchor="w", padx=18, pady=(0, 14))

        self._show_empty()

    # ---------------------------------------------------------------- фото ----
    def _photo_changed(self):
        if self.running:
            if self.cancel is not None:
                self.cancel.set()
            self._run_path = None
        self._result = None
        self._show_empty()
        path = self.pick.effective()[0]
        self.seen.configure(text=f"Фото: {path}" if path else "Фото не выбрано")

    def render(self):
        self.pick.refresh()
        path = self.pick.effective()[0]
        if path:
            self.seen.configure(text=f"Фото: {path}")
        if not self.running and self._result is None:
            self._show_empty()

    def reset(self):
        if self.cancel is not None:
            self.cancel.set()
        self._run_path = None
        self.pick.reset()
        self._result = None
        self._show_empty()
        self.status.configure(text="Выберите фото и нажмите кнопку.")
        self.prog.set(0)

    # ---------------------------------------------------------------- запуск ----
    def _run(self):
        if self.running:
            return
        path = self.pick.effective()[0]
        if not path:
            self.app.toast("Сначала выберите фото")
            return
        st = self.app.sess
        exif = st.get("exif") if st and st.get("file") == path else None
        cancel = threading.Event()
        self.cancel = cancel
        self.running = True
        self._run_path = path
        self._result = None
        self.go.configure(state="disabled")
        self.stop.configure(state="normal")
        self.prog.set(0)
        self.status.configure(text="Начинаю…")
        for w in self.results.winfo_children():
            w.destroy()
        threading.Thread(target=self._work, args=(path, exif, cancel), daemon=True).start()

    def _stop(self):
        if self.cancel is not None:
            self.cancel.set()
        self.status.configure(text="Останавливаю…")

    def _work(self, path, exif, cancel):
        def say(msg, frac=None):
            self.app.events.put(("call", lambda m=msg, f=frac: self._progress(m, f)))

        try:
            res = weather_photo.analyze(path, exif=exif, cfg=self.app.cfg, progress=say, cancel=cancel)
        except weather_photo.Cancelled:
            self.app.events.put(("call", self._cancelled))
        except Exception as e:  # noqa: BLE001
            log.exception("погода по фото")
            self.app.events.put(("call", lambda e=e: self._failed(str(e))))
        else:
            self.app.events.put(("call", lambda r=res, p=path: self._done(r, p)))

    def _progress(self, msg, frac):
        self.status.configure(text=msg)
        if frac is not None:
            self.prog.set(max(0.0, min(1.0, float(frac))))

    def _finish(self):
        self.running = False
        self.cancel = None
        self.go.configure(state="normal")
        self.stop.configure(state="disabled")

    def _cancelled(self):
        self._finish()
        self.status.configure(text="Остановлено.")

    def _failed(self, text):
        self._finish()
        self.status.configure(text=f"Не получилось: {text[:300]}")
        self.app.toast("Ошибка определения погоды — подробности в «Логах»")

    def _done(self, res, path):
        self._finish()
        if path != self._run_path:
            return
        self._result = res
        pval = ((res or {}).get("weather") or {}).get("p")
        try:
            self.app.remember_photo(path, weather=res)
        except Exception:  # noqa: BLE001
            log.exception("не запомнил погоду для графа")
        self.prog.set(1.0)
        self.status.configure(text="Готово.")
        self._show(res)

    # ---------------------------------------------------------------- вывод ----
    def _clear(self):
        for w in self.results.winfo_children():
            w.destroy()

    def _show_empty(self):
        self._clear()
        c = T.card(self.results)
        c.pack(fill="x")
        T.muted(c, "Результат появится здесь. Нажмите «Определить погоду».", 13).pack(
            anchor="w", padx=18, pady=18)

    def _card(self, parent, title, value, sub="", p=None):
        c = T.card(parent)
        T.muted(c, title, 11).pack(anchor="w", padx=18, pady=(12, 0))
        T.label(c, value, 20, weight="bold").pack(anchor="w", padx=18, pady=(0, 2))
        line = sub
        if p is not None:
            line = (line + "  ·  " if line else "") + f"уверенность {p * 100:.0f}%"
        if line:
            T.muted(c, line, 12, wraplength=330).pack(anchor="w", padx=18, pady=(0, 12))
        else:
            T.muted(c, " ", 12).pack(anchor="w", padx=18, pady=(0, 10))
        return c

    def _show(self, r):
        self._clear()
        grid = ctk.CTkFrame(self.results, fg_color="transparent")
        grid.pack(fill="x")
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=1)

        w = r["weather"]
        temp = r["temperature"]
        wind = r["wind"]
        season = r["season"]
        day = r["daytime"]

        self._card(grid, "Погода", w["label"], "", w["p"]).grid(
            row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 10))
        t_text = weather_photo.band5_text(temp["low"], temp["high"])
        t_sub = (f"точная оценка {temp['low']:+.0f}…{temp['high']:+.0f} °C · "
                 f"{temp['label']} · {temp['source']}")
        self._card(grid, "Температура", t_text, t_sub, temp.get("p")).grid(
            row=0, column=1, sticky="nsew", padx=(6, 0), pady=(0, 10))

        if wind.get("defined"):
            wind_text = f"{wind['beaufort_low']}–{wind['beaufort_high']} Бф · {wind['ms_low']:g}–{wind['ms_high']:g} м/с"
            wind_sub = f"{wind['label']} · {wind['source']}"
        else:
            wind_text = "не определить"
            wind_sub = f"мало признаков · {wind['source']}"

        self._card(grid, "Ветер", wind_text, wind_sub, wind.get("p")).grid(
            row=1, column=0, sticky="nsew", padx=(0, 6), pady=(0, 10))
        self._card(grid, "Время года", season["label"], season["source"], season["p"]).grid(
            row=1, column=1, sticky="nsew", padx=(6, 0), pady=(0, 10))
        self._card(grid, "Время суток", day["label"], day["source"], day.get("p")).grid(
            row=2, column=0, sticky="nsew", padx=(0, 6), pady=(0, 10))
        if r["weather"].get("options"):
            opts = [o for o in weather_photo.plausible_options(
                        r["weather"]["options"], temp["low"], temp["high"])
                    if o.get("label") != w.get("label")]
            alt = ", ".join(f"{o['label']} {o['p'] * 100:.0f}%" for o in opts[:3])
            self._card(grid, "Другие варианты погоды", alt or "—", "", None).grid(
                row=2, column=1, sticky="nsew", padx=(6, 0), pady=(0, 10))

        # ---- признаки ----
        cues = T.card(self.results)
        cues.pack(fill="x", pady=(0, 10))
        T.label(cues, "Почему так", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 4))
        box = ctk.CTkFrame(cues, fg_color="transparent")
        box.pack(fill="x", padx=18, pady=(0, 12))
        box.grid_columnconfigure(0, weight=1)
        for i, (k, v) in enumerate(r.get("cues") or []):
            T.muted(box, k, 12).grid(row=i, column=0, sticky="w", pady=1)
            T.label(box, v, 12, mono=True).grid(row=i, column=1, sticky="e", pady=1)

        # ---- примечания ----
        if r.get("notes"):
            nt = T.card(self.results)
            nt.pack(fill="x")
            T.label(nt, "Ограничения", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 4))
            for line in r["notes"]:
                T.muted(nt, "• " + line, 12, wraplength=800).pack(anchor="w", padx=18, pady=(0, 2))
            T.muted(nt, " ", 8).pack(anchor="w")
