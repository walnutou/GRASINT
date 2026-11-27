"""Страница «ExifTool»: всё, что нашли в метаданных. Данные берутся из сохранённого состояния,
поэтому остаются доступны после завершения анализа и после перезапуска (через «Историю»)."""
import customtkinter as ctk

from core import osm
from . import theme as T
from .theme import C, PAD


class ExifPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        T.title(self.body, "Метаданные ExifTool")
        self.engine = T.muted(self.body, "", 12)
        self.engine.pack(anchor="w", padx=PAD, pady=(0, 10))
        self.dyn = ctk.CTkFrame(self.body, fg_color="transparent", height=0)
        self.dyn.pack(fill="x")

        raw = T.card(self.body)
        raw.pack(fill="x", padx=PAD, pady=(0, 24))
        top = ctk.CTkFrame(raw, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(14, 8))
        T.label(top, "Все теги", 14, weight="bold").pack(side="left")
        self.count = T.muted(top, "", 12)
        self.count.pack(side="left", padx=10)
        self.q = T.entry(top, 240, placeholder_text="поиск по тегам…")
        self.q.pack(side="right")
        self.q.bind("<KeyRelease>", lambda e: self._filter())
        self.raw_box = T.textbox(raw, 340)
        self.raw_box.pack(fill="x", padx=18, pady=(0, 16))
        T.set_text(self.raw_box, "")
        self._lines = []

    def reset(self):
        self.q.delete(0, "end")
        self._lines = []
        self._filter()

    def _filter(self):
        q = self.q.get().strip().lower()
        shown = [l for l in self._lines if q in l.lower()] if q else self._lines
        T.set_text(self.raw_box, "\n".join(shown))
        self.count.configure(text=f"{len(shown)} из {len(self._lines)}")

    def render(self):
        for w in self.dyn.winfo_children():
            w.destroy()
        st = self.app.sess
        ex = (st or {}).get("exif")
        name = (st or {}).get("name")
        pe = getattr(self.app, "photo_exif", None)
        if pe and (not ex or (st or {}).get("file") != pe.get("path")):
            ex = pe.get("data")
            name = pe.get("name")
        if not ex:
            self.engine.configure(text="Нет данных — загрузите фото на вкладке «Анализ».")
            self._lines = []
            self._filter()
            return
        tool = str(ex.get("tool") or "none")
        eng = {"exiftool": f"ExifTool {ex.get('version', '')}",
               "pillow": "Pillow (запасной режим — установите ExifTool)",
               "none": "не удалось прочитать"}.get(tool, tool)
        self.engine.configure(text=f"Файл: {name}   ·   Источник: {eng}")

        # ---- GPS ----
        g = ex.get("gps")
        c = T.card(self.dyn)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        if g:
            T.label(c, "GPS найден", 13, C["ok"], weight="bold").pack(anchor="w", padx=18, pady=(14, 0))
            T.label(c, f"{g['lat']:.6f}, {g['lon']:.6f}", 26, mono=True).pack(anchor="w", padx=18, pady=(2, 4))
            meta = []
            if g.get("alt") is not None:
                meta.append(f"высота {g['alt']:.0f} м")
            if g.get("direction") is not None:
                meta.append(f"направление съёмки {g['direction']:.0f}°")
            if g.get("hpe") is not None:
                meta.append(f"точность ±{g['hpe']:.0f} м")
            if g.get("timestamp_utc"):
                meta.append(f"время GPS {g['timestamp_utc']}")
            if meta:
                T.muted(c, "  ·  ".join(meta), 12, wraplength=780).pack(anchor="w", padx=18)
            row = ctk.CTkFrame(c, fg_color="transparent")
            row.pack(anchor="w", padx=18, pady=(12, 16))
            lat, lon = g["lat"], g["lon"]
            T.button(row, "Копировать", lambda: self.app.copy(f"{lat:.6f}, {lon:.6f}"), width=100).pack(side="left", padx=(0, 8))
            T.button(row, "OpenStreetMap", lambda: T.open_url(osm.osm_url(lat, lon)), width=130).pack(side="left", padx=(0, 8))
            T.button(row, "Google Maps", lambda: T.open_url(osm.gmaps_url(lat, lon)), width=120).pack(side="left", padx=(0, 8))
            T.button(row, "Взять как точку", lambda: self.app.confirm_point(lat, lon, "GPS из метаданных", go=True),
                     "primary", width=140).pack(side="left")
        else:
            T.label(c, "GPS не найден", 15, C["warn"], weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
            T.muted(c, "Координат в метаданных нет — работает нейросеть (шаг 1).", 12).pack(anchor="w", padx=18, pady=(0, 14))

        # ---- сводка ----
        if ex.get("summary"):
            sc = T.card(self.dyn)
            sc.pack(fill="x", padx=PAD, pady=(0, 12))
            T.kv_rows(sc, ex["summary"])

        # ---- текстовые подсказки о месте ----
        if ex.get("place_tags"):
            pc = T.card(self.dyn)
            pc.pack(fill="x", padx=PAD, pady=(0, 12))
            T.label(pc, "Текстовые подсказки о месте", 13, weight="bold").pack(anchor="w", padx=18, pady=(14, 0))
            T.kv_rows(pc, ex["place_tags"])

        # ---- заметки ----
        if ex.get("notes"):
            nc = T.card(self.dyn)
            nc.pack(fill="x", padx=PAD, pady=(0, 12))
            T.label(nc, "Выводы", 13, weight="bold").pack(anchor="w", padx=18, pady=(14, 4))
            for n in ex["notes"]:
                T.muted(nc, "•  " + n, 12, wraplength=780).pack(anchor="w", padx=18, pady=1)
            ctk.CTkFrame(nc, height=10, fg_color="transparent").pack()

        self._lines = [f"{k} = {v}" for k, v in sorted(ex.get("raw", {}).items())]
        self._filter()
