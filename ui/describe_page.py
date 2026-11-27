"""Страница «Что на фото»: поиск объекта по названию в OSM и подбор кварталов по признакам.

Два способа найти место:
  1. по названию с вывески/карты — где вообще есть объект с таким именем;
  2. по признакам здания и окружения — какие кварталы похожи на снимок.
"""
import threading

import customtkinter as ctk

from core import features, geocode, osm, sun_scan
from . import inputs
from . import theme as T
from .city_chip import CityChip
from .dropdown_overlay import DropdownOverlay
from .photo_drop import PhotoDrop
from .theme import C, PAD

SUN_COLOR = {"ok": C["ok"], "warn": C["warn"], "fail": C["bad"], "none": C["idle"]}
PAGE_SIZE = 10  # сколько кварталов показываем сразу; остальные — по кнопке


class DescribePage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        b = self.body
        T.title(b, "Что на фото")

        # ---- фото: то, что на Analysis (или своё: 1 клик — смотреть, 2 клика — выбрать другое, Ctrl+V — вставить) ----
        c = T.card(b)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Фото", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 6))
        self.photo = PhotoDrop(c, self.app)
        self.photo.pack(fill="x", padx=18, pady=(0, 14))
        c.paste_handler = self.photo.paste_image

        # ---- OCR: надписи на фото (перенесено со «Улицы») ----
        oc = T.card(b)
        oc.pack(fill="x", padx=PAD, pady=(0, 12))
        oh = ctk.CTkFrame(oc, fg_color="transparent")
        oh.pack(fill="x", padx=18, pady=(14, 2))
        T.label(oh, "Надписи на фото", 14, weight="bold").pack(side="left")
        self.ocr_btn = T.button(oh, "Распознать надписи", self._run_ocr, "ghost", width=190)
        self.ocr_btn.pack(side="right")
        T.muted(oc, "Отдельный OCR: распознаёт текст, но не участвует в поиске зданий ниже.",
                11, wraplength=780, justify="left").pack(anchor="w", padx=18, pady=(0, 2))
        self.ocr_info = T.muted(oc, "Надписи ещё не распознавались.", 12, wraplength=780, justify="left")
        self.ocr_info.pack(anchor="w", padx=18, pady=(4, 12))

        # ---- поиск объекта по названию ----
        nc = T.card(b)
        nc.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(nc, "Найти объект по названию", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        T.muted(nc, "Название с вывески, карты или из OCR: программа ищет его в OpenStreetMap вокруг "
                    "точки на фото или указанного города.", 11, wraplength=780, justify="left").pack(
            anchor="w", padx=18, pady=(0, 8))
        nr = ctk.CTkFrame(nc, fg_color="transparent")
        nr.pack(fill="x", padx=18)
        col = ctk.CTkFrame(nr, fg_color="transparent")
        col.pack(side="left", padx=(0, 10))
        T.muted(col, "Название (необязательно)", 11).pack(anchor="w")
        self.osm_name = T.entry(col, 260, placeholder_text="например: Calle Mayor")
        self.osm_name.pack(anchor="w")
        col = ctk.CTkFrame(nr, fg_color="transparent")
        col.pack(side="left", padx=(0, 10))
        T.muted(col, "Шаблон", 11).pack(anchor="w")
        self.osm_preset = ctk.StringVar(value=list(osm.PRESETS)[0])
        self.osm_preset_btn = T.button(col, self.osm_preset.get(), self._osm_pick_preset, "ghost", width=220)
        self.osm_preset_btn.pack(anchor="w")
        col = ctk.CTkFrame(nr, fg_color="transparent")
        col.pack(side="left")
        self.osm_rad_l = T.muted(col, "Радиус: 500 м", 11)
        self.osm_rad_l.pack(anchor="w")
        self.osm_rad = T.slider(col, 100, 3000, 29, self._osm_rad_changed, 180)
        self.osm_rad.set(500)
        self.osm_rad.pack(pady=6)
        nr2 = ctk.CTkFrame(nc, fg_color="transparent")
        nr2.pack(fill="x", padx=18, pady=(10, 4))
        self.osm_find_btn = T.button(nr2, "Найти здесь", self._osm_find, "primary", width=130)
        self.osm_find_btn.pack(side="left", padx=(0, 8))
        T.button(nr2, "Открыть в Overpass Turbo", lambda: self._osm_turbo(), width=200).pack(side="left")
        self.osm_status = T.muted(nr2, "", 12)
        self.osm_status.pack(side="left", padx=12)
        self.osm_results = ctk.CTkFrame(nc, fg_color="transparent", height=0)
        self.osm_results.pack(fill="x", padx=18, pady=(4, 16))

        self.net_box = ctk.CTkFrame(b, fg_color="transparent")
        self.net_box.pack(fill="x")

        # ---- здания ----
        T.label(self.net_box, "1. Признаки здания", 18, weight="bold").pack(
            anchor="w", padx=PAD, pady=(6, 4))
        c = T.card(self.net_box)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Здания", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 8))
        g = ctk.CTkFrame(c, fg_color="transparent")
        g.pack(anchor="w", padx=18, pady=(0, 14))
        self.levels = ctk.StringVar()
        self.material = ctk.StringVar(value="Не знаю")
        self.roof = ctk.StringVar(value="Не знаю")
        self.area = ctk.StringVar(value="Не знаю")

        for col in range(2):
            g.grid_columnconfigure(col, weight=1)

        def cell(row, col, text, widget):
            f = ctk.CTkFrame(g, fg_color="transparent")
            f.grid(row=row, column=col, sticky="ew", padx=(0, 14), pady=(0, 8))
            T.muted(f, text, 11).pack(anchor="w")
            widget(f).pack(anchor="w", fill="x")

        def levels_entry(f):
            e = T.entry(f, 190, textvariable=self.levels, placeholder_text="например 5")
            inputs.floors(e)
            return e

        cell(0, 0, "Сколько этажей? (5, 4-6 или 9+)", levels_entry)
        cell(0, 1, "Из чего дом?", lambda f: T.option_menu(f, list(features.MATERIALS), self.material, width=230))
        cell(1, 0, "Крыша", lambda f: T.option_menu(f, list(features.ROOFS), self.roof, width=170))
        cell(1, 1, "Что за застройка", lambda f: T.option_menu(f, list(features.AREAS), self.area, width=260))
        self.tol = ctk.StringVar(value=str(self.app.cfg.get("levels_tol", 1)))
        tf = ctk.CTkFrame(g, fg_color="transparent")
        tf.grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        T.option_menu(tf, ["0", "1", "2", "3", "4"], self.tol, width=90).pack(anchor="w")
        self.tol.trace_add("write", lambda *_: self._save_tol())

        # ---- что рядом ----
        T.label(self.net_box, "2. Что видно рядом", 18, weight="bold").pack(
            anchor="w", padx=PAD, pady=(6, 4))
        c = T.card(self.net_box)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Что видно рядом (в пределах ~90 м от дома)", 14, weight="bold").pack(anchor="w", padx=18,
                                                                                         pady=(14, 8))
        grid = ctk.CTkFrame(c, fg_color="transparent")
        grid.pack(anchor="w", padx=18, pady=(0, 8))
        self.near = {}
        for i, (key, (title, _)) in enumerate(features.NEARBY.items()):
            var = ctk.BooleanVar(value=False)
            self.near[key] = var
            ctk.CTkCheckBox(grid, text=title, variable=var, font=T.font(13), text_color=C["text"],
                            fg_color=C["accent"], hover_color=C["accent_h"], border_color=C["line"],
                            checkmark_color="#0b0d12").grid(row=i // 4, column=i % 4, sticky="w", padx=(0, 22),
                                                            pady=4)
        self.custom = ctk.StringVar()
        T.entry(c, 600, textvariable=self.custom,
                placeholder_text="например: больница, Lotte Mart, школа №5").pack(anchor="w", padx=18, pady=(0, 14))

        # ---- где искать ----
        T.label(self.net_box, "3. Где искать эти здания", 18, weight="bold").pack(
            anchor="w", padx=PAD, pady=(6, 4))
        c = T.card(self.net_box)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Область поиска", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        T.muted(c, "Использует этажность, материал, крышу и объекты рядом из блоков 1–2. "
                    "Надписи на фото выше — отдельный OCR и на этот поиск не влияют.",
                11, wraplength=760, justify="left").pack(anchor="w", padx=18, pady=(0, 2))
        self.where = T.muted(c, "", 12, wraplength=760, justify="left")
        self.where.pack(anchor="w", padx=18)
        r = ctk.CTkFrame(c, fg_color="transparent")
        r.pack(anchor="w", padx=18, pady=(8, 14))
        top = ctk.CTkFrame(r, fg_color="transparent")
        top.pack(anchor="w")
        self.radius_lbl = T.label(top, "", 13, weight="bold")
        self.radius_lbl.pack(side="left", padx=(0, 18))
        self.city_chip = CityChip(top, self.app)
        self.city_chip.pack(side="left")
        self.relax_lbl = T.muted(r, "", 12)
        self.relax_lbl.pack(anchor="w", pady=(4, 0))

        # ---- режим поиска ----
        c = T.card(self.net_box)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Режим поиска", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 4))
        self.strict = ctk.BooleanVar(value=bool(self.app.cfg.get("search_strict", False)))

        def _toggle_strict():
            self.app.cfg["search_strict"] = bool(self.strict.get())
            self.app.save_cfg()
            self.strict_lbl.configure(
                text=("Строго: показываются только дома, где совпали ВСЕ отмеченные признаки. "
                      "Список короче, но если хотя бы один признак указан неверно — не найдётся ничего.")
                if self.strict.get() else
                "Обычный: дом проходит, если совпало хотя бы что-то. Список шире, но в нём есть лишнее.")

        ctk.CTkCheckBox(c, text="Только полные совпадения (жёстко)", variable=self.strict,
                        command=_toggle_strict, font=T.font(13), text_color=C["text"],
                        fg_color=C["accent"], hover_color=C["accent_h"], border_color=C["line"],
                        checkmark_color="#0b0d12").pack(anchor="w", padx=18, pady=(0, 4))
        self.strict_lbl = T.muted(c, "", 11, wraplength=780, justify="left")
        self.strict_lbl.pack(anchor="w", padx=18, pady=(0, 14))
        _toggle_strict()

        # Проверка солнцем здесь не нужна: внутри одного города солнце почти одинаково для всех мест. Она на вкладке «Sun & Shadow».

        # ---- кнопки ----
        row = ctk.CTkFrame(self.net_box, fg_color="transparent")
        row.pack(anchor="w", padx=PAD, pady=(0, 6))
        self.go_btn = T.button(row, "Найти места", self._start, "primary", width=160)
        self.go_btn.pack(side="left", padx=(0, 8))
        T.button(row, "Сбросить", self._reset, width=110).pack(side="left", padx=(0, 8))
        self.cmp_btn = T.button(row, "Сравнить города", lambda: self._start(compare=True), width=170)
        self.cmp_btn.pack(side="left")
        self.cancel_btn = T.button(row, "Отмена", self._cancel, "danger", width=100)
        self.status = T.muted(b, "", 12, wraplength=800, justify="left")
        self.status.pack(anchor="w", padx=PAD, pady=(0, 6))
        self.cmp_box = ctk.CTkFrame(b, fg_color="transparent", height=0)
        self.cmp_box.pack(fill="x", padx=PAD, pady=(0, 8))
        self.sun_banner = ctk.CTkFrame(b, fg_color="transparent", height=0)
        self.sun_banner.pack(fill="x", padx=PAD, pady=(0, 8))
        self.results = ctk.CTkFrame(b, fg_color="transparent", height=0)
        self.results.pack(fill="x", padx=PAD, pady=(0, 24))
        self.more_btn = T.button(b, "Показать ещё", self._show_more, "ghost", width=200)
        self._job = None
        self._gen = 0
        self._last = None
        self._shown = 0
        self._rows = []

    # ---- поиск по названию в OSM ----
    def _osm_pick_preset(self):
        def done(v):
            self.osm_preset.set(v)
            self.osm_preset_btn.configure(text=v)
        self.app.show_overlay(DropdownOverlay, values=list(osm.ALL_PRESETS), variable=self.osm_preset,
                              command=done, title="Шаблон поиска",
                              subtitle="Первые — объекты вокруг точки. С «Маршрут…» ищется устройство места: "
                                       "нужное значение впишите в поле «Название».")

    def _osm_rad_changed(self, v):
        self.osm_rad_l.configure(text=f"Радиус: {int(v)} м")

    def _osm_center(self):
        st = self.app.sess or {}
        pt = st.get("point") or {}
        if pt.get("lat") is not None:
            return float(pt["lat"]), float(pt["lon"])
        name = (self.city_chip.var.get() or "").strip() or str(self.app.pre.get("city") or "").strip()
        if not name:
            raise ValueError("Укажите город в строке «Город» или сначала проанализируйте фото")
        c = geocode.find_city(name, self.app.get_gaz())
        if not c:
            raise ValueError(f"Город «{name}» не найден в справочнике")
        return float(c["lat"]), float(c["lon"])

    def _osm_query(self, la, lo):
        if osm.is_struct(self.osm_preset.get()):
            return osm.struct_query(self.osm_preset.get(), self.osm_name.get().strip(), la, lo, int(self.osm_rad.get()))
        return osm.build_query(la, lo, int(self.osm_rad.get()), self.osm_name.get(), self.osm_preset.get())

    def _osm_turbo(self):
        try:
            la, lo = self._osm_center()
        except ValueError as e:
            self.osm_status.configure(text=str(e), text_color=C["bad"])
            return
        T.open_url(osm.overpass_turbo_url(self._osm_query(la, lo), la, lo))

    def _osm_find(self):
        try:
            la, lo = self._osm_center()
        except ValueError as e:
            self.osm_status.configure(text=str(e), text_color=C["bad"])
            return
        self.osm_find_btn.configure(state="disabled")
        self.osm_status.configure(text="запрос…", text_color=C["mute"])
        q, url = self._osm_query(la, lo), self.app.cfg["overpass_url"]
        preset, text, radius = self.osm_preset.get(), self.osm_name.get().strip(), int(self.osm_rad.get())

        def work():
            try:
                if osm.is_struct(preset):
                    res = osm.run_struct(preset, text, la, lo, radius, url)
                else:
                    res = osm.run_overpass(q, (la, lo), url)
                self.app.events.put(("call", lambda r=res: self._osm_show(r)))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("Overpass: ошибка запроса")
                self.app.events.put(("call", lambda m=str(e): self._osm_error(m)))

        threading.Thread(target=work, daemon=True).start()

    def _osm_error(self, msg):
        self.osm_find_btn.configure(state="normal")
        self.osm_status.configure(text="ошибка: " + msg[:90], text_color=C["bad"])

    def _osm_show(self, res):
        self.osm_find_btn.configure(state="normal")
        self.osm_status.configure(text=f"найдено: {len(res)}", text_color=C["mute"])
        for w in self.osm_results.winfo_children():
            w.destroy()
        if not res:
            hint = osm.STRUCT.get(self.osm_preset.get(), ("", ""))[1]
            T.muted(self.osm_results, "Ничего не найдено — в OSM это место может быть не размечено. "
                                      "Увеличьте радиус" + (f" и проверьте «Название»: {hint}." if hint else "."),
                    12, wraplength=720, justify="left").pack(anchor="w", pady=6)
        for it in res[:25]:
            r = ctk.CTkFrame(self.osm_results, fg_color=C["card2"], corner_radius=8)
            r.pack(fill="x", pady=2)
            r.grid_columnconfigure(0, weight=1)
            T.label(r, it["label"], 13, weight="bold").grid(row=0, column=0, sticky="w", padx=12, pady=(6, 0))
            T.muted(r, f"{it['kind']}  ·  {it['dist_m']} м  ·  {it['lat']:.5f}, {it['lon']:.5f}", 11).grid(
                row=1, column=0, sticky="w", padx=12, pady=(0, 6))
            T.button(r, "На карту", lambda x=it: self._osm_use(x), "ghost", width=100, height=28).grid(
                row=0, column=1, rowspan=2, padx=10)

    def _osm_use(self, it):
        if not self.app.sess:
            self.osm_status.configure(text="Сначала выберите фото или город", text_color=C["bad"])
            return
        self.app.confirm_point(it["lat"], it["lon"], it["label"], go=False)
        self.app.goto("map")

    # ---- данные ----
    def _point(self):
        st = self.app.sess
        return (st or {}).get("point")

    def render(self):
        self.app.pages["sun"].ensure_prefill()
        cfg = self.app.cfg
        self.radius_lbl.configure(text=f"Радиус поиска: {cfg.get('search_radius_km', 5)} км")
        self.relax_lbl.configure(text=f"Расширять автоматически, если ничего нет: {'да' if cfg.get('auto_relax', True) else 'нет'}"
                                      "   (радиус и показ города меняются в Настройках → «Поиск и проверка»)")
        self.city_chip.update_chip()
        self.photo.refresh()
        self._render_ocr()
        pt = self._point()
        if not pt:
            self.where.configure(text="Точки пока нет. Сначала загрузите фото на вкладке «Анализ»: GeoCLIP "
                                  "даст координаты, и поиск пойдёт вокруг них. Или задайте точку вручную на «Карте».")
        else:
            src = {"geoclip": "координаты GeoCLIP (это регион, не улица!)",
                   "exif": "GPS из метаданных", "manual": "точка, выбранная вручную",
                   "city": "центр города, который вы указали (это не улица!)",
                   "landmark": "узнанный ориентир (здание), точное место"}.get(pt.get("source"), "")
            self.where.configure(text=f"{pt.get('label') or 'Точка'}  ·  {pt['lat']:.5f}, {pt['lon']:.5f}  ·  {src}")

    def apply_pre(self, pre):
        for k in (pre.get("surface"), pre.get("vegetation")):
            if k in self.near:
                self.near[k].set(True)

    def _reset(self):
        self.levels.set("")
        for v in (self.material, self.roof, self.area):
            v.set("Не знаю")
        for v in self.near.values():
            v.set(False)
        self.custom.set("")
        for w in self.cmp_box.winfo_children():
            w.destroy()
        self.status.configure(text="", text_color=C["mute"])
        self._last = None
        self._clear()

    def reset(self):
        self._gen += 1
        if self._job:
            self._job["cancel"].set()
        self._job = None
        self.cancel_btn.pack_forget()
        self.go_btn.configure(state="normal")
        self.cmp_btn.configure(state="normal")
        self.photo.path = None             # новое фото на Analysis: своё фото этой страницы больше не нужно
        self.photo.refresh()
        self._reset()

    def _cancel(self):
        job = self._job
        if not job:
            return
        job["cancel"].set()               # поток остановится на ближайшей проверке; запрос к OSM, который уже идёт, дожидаться не будем
        self._gen += 1                    # результат отменённого поиска больше не показывается
        self._job = None
        self.cancel_btn.pack_forget()
        self.go_btn.configure(state="normal")
        self.cmp_btn.configure(state="normal")
        self.status.configure(text="Поиск остановлен.", text_color=C["mute"])

    def _clear(self):
        for w in self.results.winfo_children() + self.sun_banner.winfo_children():
            w.destroy()
        self.more_btn.pack_forget()
        self._shown = 0
        self._rows = []

    # ---- поиск ----
    def _save_tol(self):
        try:
            self.app.cfg["levels_tol"] = int(self.tol.get())
            self.app.save_cfg()
        except (ValueError, OSError):
            pass

    def _read_form(self):
        try:
            return features.prepare_form({
                "levels": self.levels.get(), "material": self.material.get(), "roof": self.roof.get(),
                "area": self.area.get(), "near": {k: v.get() for k, v in self.near.items()},
                "custom": self.custom.get(), "tol": self.tol.get() or 1,
                "radius_km": float(self.app.cfg.get("search_radius_km", 5)),
                "strict": bool(self.strict.get()),
                "regions": list(self.app.pre.get("regions") or []),
                "area_pre": self.app.pre.get("area"),
                "tz_mode": self.app.pre.get("tz_mode", "soft"),
            })
        except features.FeatureError as e:
            self.status.configure(text=str(e), text_color=C["bad"])
            return None

    def ocr_progress(self, msg, frac):
        try:
            if frac is None:
                return
            self.ocr_info.configure(text=f"{msg}  ·  {int(frac * 100)}%", text_color=C["mute"])
        except Exception:  # noqa: BLE001
            pass

    def _run_ocr(self):
        photo = self.photo.path or (self.app.sess or {}).get("file")
        if not photo:
            self.app.toast("Сначала выберите фото")
            return
        self.ocr_btn.configure(state="disabled")
        self.ocr_info.configure(text="Распознаю надписи…", text_color=C["mute"])
        self.app.run_ocr(photo=photo, at=None, on_done=self.render)

    def _render_ocr(self):
        o = (self.app.extra_local or {}).get("ocr")
        if o is None:
            return
        if o.get("error"):
            self.ocr_info.configure(text="OCR недоступен: " + str(o["error"]), text_color=C["warn"])
        else:
            items = o.get("items") or []
            text = f"Распознано надписей: {len(items)}."
            if items:
                text += "  " + "  ·  ".join(f"«{i['text']}» {int(i['conf'] * 100)}%" for i in items[:12])
            self.ocr_info.configure(text=text, text_color=C["mute"])
        self.ocr_btn.configure(state="normal")

    def _start(self, compare=False):
        pt = self._point()
        if not pt:
            self.status.configure(text="Сначала получите точку (вкладка «Анализ» или «Карта»).", text_color=C["bad"])
            return
        if self._job:
            return
        places = []
        if compare:
            places = ((self.app.sess or {}).get("clip") or {}).get("places", [])[:int(self.app.cfg.get("compare_n", 5))]
            if len(places) < 2:
                self.status.configure(text="Для сравнения нужны хотя бы две гипотезы нейросети (вкладка «Анализ»).",
                                      text_color=C["bad"])
                return
        form = self._read_form()
        if form is None:
            return
        cfg_url = self.app.cfg.get("overpass_url", "https://overpass-api.de/api/interpreter")
        self._clear()
        for w in self.cmp_box.winfo_children():
            w.destroy()
        self.go_btn.configure(state="disabled")
        self.cmp_btn.configure(state="disabled")
        self.status.configure(text="Ищу…", text_color=C["mute"])
        job = {"done": False, "msg": "Ищу…", "res": None, "err": None, "pt": dict(pt), "gen": self._gen,
               "cancel": threading.Event(), "compare": compare}
        self._job = job
        self.cancel_btn.pack(side="left", padx=(8, 0))
        relax = bool(self.app.cfg.get("auto_relax", True)) and not bool(self.strict.get())

        def work():
            try:
                if compare:
                    job["res"] = features.compare_cities(places, form, cfg_url, on_progress=lambda m: job.update(msg=m),
                                                         cancel=job["cancel"])
                else:
                    job["res"] = features.search_relaxed(pt["lat"], pt["lon"], form, cfg_url,
                                                         on_progress=lambda m: job.update(msg=m), relax=relax,
                                                         cancel=job["cancel"])
            except features.FeatureError as e:
                job["err"] = str(e)
            except Exception as e:  # noqa: BLE001
                job["err"] = f"Не удалось выполнить запрос к OSM: {e}"
                self.app.log.warning("поиск по признакам: %s", e)
            job["done"] = True

        threading.Thread(target=work, daemon=True).start()
        self.after(300, lambda: self._poll(job))

    def _poll(self, job):
        if job is not self._job or job["gen"] != self._gen:
            return
        if not job["done"]:
            self.status.configure(text=job["msg"])
            self.after(300, lambda: self._poll(job))
            return
        self._job = None
        self.cancel_btn.pack_forget()
        self.go_btn.configure(state="normal")
        self.cmp_btn.configure(state="normal")
        if job["err"]:
            stopped = job["err"].startswith("Поиск остановлен")
            self.status.configure(text=job["err"], text_color=C["mute"] if stopped else C["bad"])
            return
        if job.get("compare"):
            self._show_compare(job["res"])
            return
        self._show(job["res"], job["pt"])

    def _show_compare(self, rows):
        for w in self.cmp_box.winfo_children():
            w.destroy()
        c = T.card(self.cmp_box)
        c.pack(fill="x")
        T.label(c, "Сравнение городов по вашим признакам", 14, weight="bold").pack(anchor="w", padx=16, pady=(12, 0))
        T.muted(c, "Подсказка, где искать дальше, а не доказательство.",
                12, wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(2, 8))
        any_hit = any(r["best"] > 0 for r in rows)
        self.status.configure(text=("Лучше всех подходит: " + f"{rows[0]['city']}, {rows[0]['country']}" if any_hit
                                    else "Ни в одном из городов не нашлось домов с такими признаками."),
                              text_color=C["text"] if any_hit else C["warn"])
        for i, r in enumerate(rows):
            row = ctk.CTkFrame(c, fg_color=C["card2"] if i == 0 and any_hit else "transparent", corner_radius=2)
            row.pack(fill="x", padx=12, pady=2)
            row.grid_columnconfigure(0, weight=1)
            if r["err"]:
                info, col = f"не удалось проверить: {r['err'][:80]}", C["bad"]
            elif r["best"] > 0:
                info, col = (f"кварталов: {r['clusters']}  ·  подходящих домов: {r['houses']}  ·  "
                             f"лучшее совпадение: {r['best']:g}"), C["ok"]
            else:
                info, col = f"совпадений нет (домов с этажностью в OSM: {r['buildings']})", C["mute"]
            T.label(row, f"{r['city']}, {r['country']}", 13, weight="bold").grid(row=0, column=0, sticky="w", padx=10, pady=(8, 0))
            T.label(row, info, 12, col, wraplength=560).grid(row=1, column=0, sticky="w", padx=10, pady=(0, 8))
            T.button(row, "Искать здесь", lambda x=r: self._use_city(x), "quiet", width=120, height=28).grid(
                row=0, column=1, rowspan=2, padx=10)
        ctk.CTkFrame(c, height=8, fg_color="transparent").pack()

    def _use_city(self, r):
        if self._job:
            return
        places = ((self.app.sess or {}).get("clip") or {}).get("places", [])
        idx = next((i for i, p in enumerate(places) if p["city"] == r["city"] and p["country"] == r["country"]), None)
        if idx is not None:
            self.app.select_hypothesis(idx)
        else:
            self.app.confirm_point(r["lat"], r["lon"], f"{r['city']}, {r['country']}", go=False)
        self._start()

    def _show(self, res, pt):
        res["clusters"] = features.boost_by_ocr(res["clusters"], (self.app.sess or {}).get("ocr"))
        self._last = (res, pt)
        self._rows = res["clusters"]
        self._render_results()

    def _tz_of(self, lat, lon):
        gaz = self.app.gaz or self.app.get_gaz()
        return gaz.timezone_at(lat, lon)

    def _render_results(self):
        self._clear()
        if not self._last:
            return
        res, pt = self._last
        cl = res["clusters"]
        if not cl:
            msg = (f"Ничего не нашлось (домов с этажностью в радиусе: {res['buildings']})."
                   if res["buildings"] else
                   f"В радиусе нет домов с указанной этажностью (домов с этажностью в OSM: {res['buildings']}).")
            msg += (" Включён жёсткий режим: если хотя бы один признак указан неверно, совпадений не будет. "
                    "Снимите галочку «Только полные совпадения» или ослабьте признаки."
                    if res.get("strict") else
                    " Попробуйте увеличить радиус, расширить этажность (например 4-6) или убрать часть отметок «рядом».")
            self.status.configure(text=msg, text_color=C["warn"])
            return
        extra = " Выборка обрезана — сузьте радиус." if res.get("truncated") else ""
        if res.get("skipped_parts"):
            extra += (f" Не просмотрено участков области: {res['skipped_parts']} (сервер не отдал или вышло время) — "
                      "список может быть неполным; ближние к точке участки просмотрены первыми.")
        if res.get("relaxed"):
            extra += " Точный поиск ничего не дал, поэтому: " + ", ".join(res["relaxed"]) + "."
        if res.get("strict"):
            extra += " Включён жёсткий режим: в списке только полные совпадения."
        cfg = self.app.cfg
        hide_bad = cfg.get("hide_bad", True)
        rows, summ, note = cl, None, ""
        span_km = 0.0
        for a_ in cl[:60]:                  # самое дальнее место от первого: если всё в одном городе, солнце везде одинаковое
            span_km = max(span_km, features._hav(cl[0]["lat"], cl[0]["lon"], a_["lat"], a_["lon"]) / 1000)
        if cfg.get("scan_on", True) and span_km >= 30:
            sv = self.app.pages["sun"].v
            try:
                inp = sun_scan.parse_inputs(sv["date"].get(), sv["time"].get(), sv["h"].get(), sv["l"].get(),
                                            sv["bear"].get(), sv["tel"].get(), sv["taz"].get())
                scanned = sun_scan.scan(cl, inp, self._tz_of, sv["tz"].get() or "UTC")
                summ = sun_scan.summarize(scanned)
                if inp["ratio"] is None and inp["bearing"] is None:
                    summ["kind"] = "nodata"
                rows = sun_scan.order(scanned, hide_bad and summ["kind"] != "nodata")
                if summ["kind"] == "notfound" and not hide_bad:
                    rows = sun_scan.order(scanned, False)
            except sun_scan.ScanInputError as e:
                note = f"  Проверка солнцем не выполнена: {e}"
        self._rows = rows
        self.status.configure(
            text=f"Подходящих домов: {res['houses']}, кварталов: {len(cl)}. "
                 f"Отсортировано по числу совпавших признаков.{extra}{note}",
            text_color=C["text"])
        if summ:
            self._banner(summ, rows)
        self._render_page()

    def _render_page(self):
        """Показывает ещё PAGE_SIZE карточек (сначала — первые)."""
        end = min(self._shown + PAGE_SIZE, len(self._rows))
        for i in range(self._shown, end):
            self._card(i + 1, self._rows[i])
        self._shown = end
        if self._shown < len(self._rows):
            if not self.more_btn.winfo_manager():
                self.more_btn.pack(anchor="w", padx=PAD, pady=(4, 24))
            self.more_btn.configure(text=f"Показать ещё ({len(self._rows) - self._shown})")
        else:
            self.more_btn.pack_forget()

    def _show_more(self):
        self._render_page()

    def _banner(self, summ, rows):
        kind = summ["kind"]
        c = T.card(self.sun_banner)
        c.pack(fill="x")
        if kind == "found":
            head, color = f"Сходится с SunCalc: {summ['matched']} из {summ['total']} мест", C["ok"]
            sub = ("«Сходится» — солнце в это время стоит так, что тень на фото возможна. Внутри одного города положение "
                   "солнца почти одинаково, поэтому проверка отсеивает неподходящие города и время, а не кварталы между собой.")
        elif kind == "notfound":
            head, color = "Результаты не найдены", C["bad"]
            sub = (f"Ни одно из {summ['total']} мест не сходится с тенью на фото при этой дате и времени. Проверьте дату, "
                   "время и длину тени, или поменяйте точку поиска (возможно, это другой город). "
                   "Показать и несходящиеся места можно в Настройках → «Поиск и проверка».")
        elif kind == "nodata":
            head, color = "SunCalc нечем проверить", C["warn"]
            sub = "Укажите высоту предмета и длину его тени (или азимут тени) — тогда места будут проверены автоматически."
        else:
            return
        T.label(c, head, 16, color, weight="bold").pack(anchor="w", padx=16, pady=(12, 2))
        T.muted(c, sub, 12, wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(0, 12))

    def _card(self, i, r):
        c = T.card(self.results)
        c.pack(fill="x", pady=(0, 8))
        name = ", ".join(r["streets"]) if r["streets"] else f"квартал {r['lat']:.4f}, {r['lon']:.4f}"
        T.label(c, f"{i}. {name}", 14, weight="bold", wraplength=760).pack(anchor="w", padx=16, pady=(12, 0))
        T.muted(c, f"совпало признаков: {r.get('matched', len(r.get('why', [])))}  ·  подходящих домов: {r['count']}  ·  "
                   f"{r['dist_m'] / 1000:.1f} км от точки поиска", 12, wraplength=760, justify="left").pack(anchor="w", padx=16)
        T.muted(c, f"совпало: {', '.join(r['why']) or '—'}", 12, wraplength=760, justify="left").pack(anchor="w", padx=16)
        sn = r.get("sun")
        if sn:
            alt = f"  ·  солнце: {sn['alt']:.0f}° над горизонтом, азимут {sn['az']:.0f}°" if sn.get("alt") is not None else ""
            T.label(c, f"☀ SunCalc: {sun_scan.LABEL[sn['status']]}{alt}", 12, SUN_COLOR[sn["status"]],
                    weight="bold").pack(anchor="w", padx=16, pady=(2, 0))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(anchor="w", padx=16, pady=(8, 12))
        lat, lon = r["lat"], r["lon"]
        T.button(row, "На карте", lambda: T.open_url(osm.osm_url(lat, lon, 17)), width=100).pack(side="left", padx=(0, 6))
        T.button(row, "Street View", lambda: T.open_url(osm.streetview_url(lat, lon)), width=110).pack(side="left", padx=(0, 6))
        T.button(row, "Mapillary", lambda: T.open_url(osm.mapillary_url(lat, lon)), width=100).pack(side="left", padx=(0, 6))
        cam_msg = T.muted(c, "", 12, wraplength=760, justify="left")        # показывается, только когда есть что написать
        cam_btn = T.button(row, "Камеры тут", lambda: self._cams(lat, lon, r["streets"][0] if r["streets"] else "", cam_btn, cam_msg),
                           width=110)
        cam_btn.pack(side="left")

    def _cams(self, lat, lon, street, btn, msg):
        btn.configure(state="disabled")
        msg.configure(text="Ищу камеры…", text_color=C["mute"])
        if not msg.winfo_manager():
            msg.pack(anchor="w", padx=16, pady=(0, 10))

        def prog(m, f):
            if msg.winfo_exists():
                msg.configure(text=m)

        def done(err):
            if not msg.winfo_exists():
                return
            btn.configure(state="normal")
            wc = (self.app.sess or {}).get("webcams")
            if err:
                msg.configure(text=err, text_color=C["bad"])
            elif wc:
                msg.configure(text=wc["summary"], text_color=C["ok"] if wc.get("found") else C["warn"])

        self.app.run_webcams(1, prog, done, at=(lat, lon, street))
