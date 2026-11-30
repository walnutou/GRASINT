"""Страница «Анализ»: загрузка файла, баннер с итогом, 4 шага и список гипотез."""
from pathlib import Path

import customtkinter as ctk
from PIL import Image

from core import features, regions, tzfilter, guide, hints, history, pipeline, terrain, weather, convo
from . import inputs
from core import i18n
from . import theme as T
from .dropdown_overlay import DropdownOverlay, ListPickerOverlay
from .image_viewer import ImageViewer
from .region_picker_overlay import RegionPickerOverlay
from .theme import C, PAD


class AnalyzePage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        b = self.body
        hero = ctk.CTkFrame(b, fg_color="transparent")
        hero.pack(fill="x", padx=PAD, pady=(26, 8))
        T.label(hero, "СТРАНА И ГОРОД", 22, weight="bold", mono=True).pack(anchor="w")
        ctk.CTkFrame(hero, height=5, fg_color="transparent").pack()
        steps = ctk.CTkFrame(hero, fg_color="transparent")
        steps.pack(anchor="w")
        for i, name in enumerate(("Метаданные", "Гипотезы", "Карта", "Проверка")):
            chip = ctk.CTkFrame(steps, fg_color=C["surface2"] if i == 0 else C["surface"],
                                corner_radius=8)
            chip.pack(side="left", padx=(0, 8))
            T.label(chip, f"{'●' if i == 0 else '○'} {i18n.tr(name).upper()}", 9,
                    C["accent"] if i == 0 else C["mute"], mono=True).pack(padx=10, pady=5)

        # ---- зона загрузки ----
        self.drop = ctk.CTkFrame(b, height=260, fg_color=C["surface"], corner_radius=12,
                                 border_width=1, border_color=C["line"])
        self.drop.pack(fill="x", padx=PAD, pady=(0, 12))
        self.drop.pack_propagate(False)
        self.inner = ctk.CTkFrame(self.drop, fg_color="transparent")
        self.inner.place(relx=0.5, rely=0.5, anchor="center")
        self.preview = ctk.CTkLabel(self.inner, text="", fg_color="transparent")
        self.drop_title = T.label(self.inner, "Перетащите изображение сюда", 18, weight="bold", anchor="center")
        self.drop_title.pack()
        self.drop_hint = T.muted(self.inner, "Ctrl+V — вставить",
                                 12, anchor="center", justify="center")
        self.drop_hint.pack(pady=(6, 0))
        self.drop_err = T.label(self.inner, "", 12, C["bad"], anchor="center", wraplength=620)
        self.drop_err.pack(pady=(6, 0))
        # Кнопка на случай, если Ctrl+V «не долетает» (фокус/раскладка).
        self.paste_btn = T.button(self.inner, "Вставить из буфера", self._paste_clip,
                                  "ghost", width=200, height=32)
        self.paste_btn.pack(pady=(10, 0))
        self.paste_handler = self._paste_clip
        self.staged = None                    # фото загружено, но поиск ещё не запущен
        self._shown_path = None               # фото, которое сейчас показано в зоне
        self._click_timer, self._press_pos = None, None
        # «Искать» — отдельная строка под зоной загрузки (внутри зоны кнопка обрезалась её высотой)
        self.go_row = ctk.CTkFrame(b, fg_color="transparent")
        self.go_btn = T.button(self.go_row, "Искать", self._go, "primary", width=280, height=44)
        self.go_btn.pack(side="left", fill="x", expand=True)
        self.crop_btn = T.button(self.go_row, "Выделить здание", self._crop_search, "ghost",
                                 width=180, height=44)
        self.crop_btn.pack(side="left", padx=(8, 0))
        for w in (self.drop, self.inner, self.preview, self.drop_title, self.drop_hint, self.drop_err):
            w.bind("<ButtonPress-1>", self._drop_press)
            w.bind("<ButtonRelease-1>", self._drop_release)
            w.bind("<Double-Button-1>", self._drop_double)
            try:
                w.configure(cursor="hand2")
            except Exception:  # noqa: BLE001
                pass

        # ---- что на фото (до анализа) ----
        self.pre_card = T.card(b)
        self.pre_card.pack(fill="x", padx=PAD, pady=(0, 12), before=self.drop)
        th = ctk.CTkFrame(self.pre_card, fg_color="transparent")
        th.pack(fill="x", padx=18, pady=(12, 2))
        T.label(th, "Что известно заранее  (по желанию, до нажатия «Искать»)", 14, weight="bold").pack(side="left")
        T.button(th, "Сбросить", self._pre_clear, "quiet", width=90, height=26).pack(side="right")
        rw = ctk.CTkFrame(self.pre_card, fg_color="transparent")
        rw.pack(anchor="w", padx=18, pady=(8, 0))
        T.button(rw, "Где искать: страна, город, области, круг…", self._pre_where, "ghost", width=340).pack(side="left")
        self.where_lbl = T.muted(rw, "не ограничено", 12, wraplength=420, justify="left")
        self.where_lbl.pack(side="left", padx=10)
        rt = ctk.CTkFrame(self.pre_card, fg_color="transparent")
        rt.pack(anchor="w", padx=18, pady=(8, 0))
        T.muted(rt, "Часовой пояс из метаданных", 11).pack(side="left", padx=(0, 8))
        self.tz_var = ctk.StringVar(value=tzfilter.MODES["soft"])
        T.option_menu(rt, list(tzfilter.MODES.values()), self.tz_var, self._pre_tz, 220).pack(side="left")
        self.tz_lbl = T.muted(self.pre_card, "", 12, wraplength=780, justify="left")
        self.tz_lbl.pack(anchor="w", padx=18, pady=(2, 0))
        r3 = ctk.CTkFrame(self.pre_card, fg_color="transparent")
        r3.pack(anchor="w", padx=18, pady=(8, 14))
        self.surf_row = r3
        T.muted(r3, "Покрытие дороги", 11).grid(row=0, column=0, sticky="w")
        T.muted(r3, "Растительность", 11).grid(row=0, column=1, sticky="w", padx=(14, 0))
        self.surf_var = ctk.StringVar(value="Не знаю")
        T.option_menu(r3, list(features.SURFACES), self.surf_var,
                      lambda v: self.app.set_pre(surface=features.SURFACES[v] or ""), 220).grid(row=1, column=0, sticky="w")
        self.veg_var = ctk.StringVar(value="Не знаю")
        T.option_menu(r3, list(features.VEGETATION), self.veg_var,
                      lambda v: self.app.set_pre(vegetation=features.VEGETATION[v] or ""), 220).grid(row=1, column=1, sticky="w",
                                                                                                      padx=(14, 0))
        self._pre_countries = None

        # ---- подсказки из переписки ----
        conv = T.card(b)
        self.conv_card = conv
        conv.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(conv, "Подсказки из переписки", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))

        cg = ctk.CTkFrame(conv, fg_color="transparent")
        cg.pack(fill="x", padx=18, pady=(0, 4))

        col = ctk.CTkFrame(cg, fg_color="transparent")
        col.grid(row=0, column=0, sticky="nw", padx=(0, 16))
        T.muted(col, "Дата разговора", 11).pack(anchor="w")
        import datetime as _dt
        self.conv_date = ctk.StringVar(value=_dt.date.today().isoformat())
        vcmd = (self.register(lambda s: len(s) <= 10 and all(ch.isdigit() or ch == "-" for ch in s)), "%P")
        T.entry(col, 150, textvariable=self.conv_date, placeholder_text="2026-10-12",
                validate="key", validatecommand=vcmd).pack(anchor="w")      # буквы и прочее вводить нельзя: только цифры и «-»
        inputs.date_mask(self.conv_date)
        self.conv_date.trace_add("write", lambda *_: (self.app.set_pre(conv_date=self.conv_date.get().strip()),
                                                      self._tz_sync()))

        col = ctk.CTkFrame(cg, fg_color="transparent")
        col.grid(row=0, column=1, sticky="nw", padx=(0, 16))
        T.muted(col, "Часовой пояс собеседника", 11).pack(anchor="w")
        self.conv_tz = ctk.StringVar(value="Не знаю")
        self.conv_tz_btn = T.button(col, "Не знаю", self._tz_pick, "ghost", width=190)
        self.conv_tz_btn.pack(anchor="w")
        self.conv_tz_note = T.muted(col, "", 10, wraplength=190)
        self.conv_tz_note.pack(anchor="w")
        self._tz_locked = False
        self.after(300, self._tz_sync)

        col = ctk.CTkFrame(cg, fg_color="transparent")
        col.grid(row=0, column=2, sticky="nw", padx=(0, 16))
        self.conv_temp_col = col
        T.muted(col, "Температура за окном", 11).pack(anchor="w")
        self.conv_temp = ctk.StringVar(value="Не знаю")
        T.option_menu(col, weather.TEMPS, self.conv_temp,
                      lambda v: self.app.set_pre(conv_temp=v), 180).pack(anchor="w")

        col = ctk.CTkFrame(cg, fg_color="transparent")
        col.grid(row=0, column=3, sticky="nw")
        self.conv_weather_col = col
        T.muted(col, "Погода", 11).pack(anchor="w")
        self.conv_weather = ctk.StringVar(value="Не знаю")
        T.option_menu(col, weather.WEATHER, self.conv_weather,
                      lambda v: self.app.set_pre(conv_weather=v), 160).pack(anchor="w")


        # ---- история ----
        hist = ctk.CTkFrame(b, fg_color="transparent")
        self.hist_row = hist
        self._hist_shown = True
        hist.pack(fill="x", padx=PAD, pady=(0, 16))
        T.muted(hist, "История", 12).pack(side="left", padx=(2, 10))
        self.hist_var = ctk.StringVar(value="—")
        self.hist_menu = T.option_menu(hist, ["—"], self.hist_var, width=560)
        self.hist_menu.pack(side="left")
        T.button(hist, "Открыть", self._open_hist, "ghost", width=90).pack(side="left", padx=8)
        self._hist_ids = {}

        # ---- итог ----
        self.banner = T.card(b)
        self.banner.pack(fill="x", padx=PAD, pady=(0, 14))
        self.b_head = T.label(self.banner, "Результат появится здесь", 20, weight="bold")
        self.b_head.pack(anchor="w", padx=20, pady=(18, 2))
        self.b_sub = T.muted(self.banner, "", 13, wraplength=780)
        self.b_sub.pack(anchor="w", padx=20)
        self.b_addr = T.muted(self.banner, "", 12, wraplength=780)
        self.b_addr.pack(anchor="w", padx=20, pady=(2, 0))
        self.b_next = T.label(self.banner, "", 13, C["accent"], wraplength=780, justify="left")
        self.b_next.pack(anchor="w", padx=20, pady=(10, 0))
        row = ctk.CTkFrame(self.banner, fg_color="transparent")
        row.pack(anchor="w", padx=20, pady=(10, 8))
        self.next_btn = T.button(row, "Дальше →", lambda: None, "primary", width=190)
        self._next_page = None
        self.copy_btn = T.button(row, "Копировать координаты", self.app.copy_point, width=190)
        self.copy_btn.pack(side="left")
        self.b_btns = [self.copy_btn]
        row2 = ctk.CTkFrame(self.banner, fg_color="transparent")
        row2.pack(anchor="w", padx=20, pady=(0, 16))
        T.muted(row2, "Экспорт:", 12).pack(side="left", padx=(0, 8))
        self.exp_btns = [T.button(row2, name, lambda k=kind: self.app.export_one(k), "quiet", width=96, height=28)
                         for name, kind in (("Отчёт HTML", "html"), ("KML", "kml"), ("CSV", "csv"))]
        for x in self.exp_btns:
            x.pack(side="left", padx=(0, 4))

        # ---- проверка GPS ----
        self.gps_card = T.card(b)
        self._gps_visible = False
        self.gps_head = T.label(self.gps_card, "", 14, weight="bold")
        self.gps_head.pack(anchor="w", padx=18, pady=(14, 4))
        self.gps_body = ctk.CTkFrame(self.gps_card, fg_color="transparent")
        self.gps_body.pack(fill="x", padx=18)
        self.gps_note = T.muted(self.gps_card, "", 11, wraplength=780)
        self.gps_note.pack(anchor="w", padx=18, pady=(6, 14))

        # ---- где снято по часовому поясу из метаданных (автоматически) ----
        self.tzc = T.card(b)
        self._tzc_visible = False
        self.tzc_head = T.label(self.tzc, "", 14, weight="bold")
        self.tzc_head.pack(anchor="w", padx=18, pady=(14, 4))
        self.tzc_note = T.muted(self.tzc, "", 12, wraplength=780, justify="left")
        self.tzc_note.pack(anchor="w", padx=18)
        self.tzc_row = ctk.CTkFrame(self.tzc, fg_color="transparent")
        self.tzc_row.pack(anchor="w", padx=18, pady=(8, 14))
        self.tzc_btn = T.button(self.tzc_row, "Искать только в этих областях", self._tz_apply, "primary", width=260)
        self.tzc_btn.pack(side="left")
        self.tzc_clear = T.button(self.tzc_row, "Снять ограничение", self._tz_unapply, "quiet", width=160)
        self._tz_codes = []

        # ---- шаги ----
        self.steps_card = T.card(b)
        self.steps_card.pack(fill="x", padx=PAD, pady=(0, 14))
        self.step_ui = []
        targets = {0: ("Метаданные", "exif"), 2: ("Что на фото", "describe"), 3: ("SunCalc", "sun")}
        for i, name in enumerate(pipeline.STEP_TITLES):
            r = ctk.CTkFrame(self.steps_card, fg_color="transparent")
            r.pack(fill="x", padx=18, pady=(14 if i == 0 else 6, 14 if i == 3 else 6))
            r.grid_columnconfigure(1, weight=1)
            dot = T.label(r, "○", 16, C["idle"], width=28)
            dot.grid(row=0, column=0, rowspan=2, sticky="nw")
            T.label(r, f"{i}  ·  {name}", 14, weight="bold").grid(row=0, column=1, sticky="w")
            txt = T.muted(r, "", 12, wraplength=640)
            txt.grid(row=1, column=1, sticky="w")
            if i in targets:
                nm, page = targets[i]
                T.button(r, nm, lambda p=page: app.goto(p), "quiet", width=90, height=28).grid(row=0, column=2, rowspan=2)
            self.step_ui.append((dot, txt))

        # ---- подсказки ----
        self.hint_card = T.card(b)
        T.label(self.hint_card, "Подсказки для нейросети", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 0))
        hr = ctk.CTkFrame(self.hint_card, fg_color="transparent")
        hr.pack(fill="x", padx=18, pady=(0, 6))
        self.side_var = ctk.StringVar(value=hints.SIDES["any"])
        self.script_var = ctk.StringVar(value=hints.SCRIPTS["auto"])
        # Сторона движения — короткий список, оставляем option_menu
        col = ctk.CTkFrame(hr, fg_color="transparent")
        col.pack(side="left", padx=(0, 12))
        T.muted(col, "Сторона движения", 11).pack(anchor="w")
        T.option_menu(col, list(hints.SIDES.values()), self.side_var, width=190).pack(anchor="w")

        # Письменность — длинный список, кнопка открывает оверлей
        col = ctk.CTkFrame(hr, fg_color="transparent")
        col.pack(side="left", padx=(0, 12))
        T.muted(col, "Письменность надписей", 11).pack(anchor="w")
        self.script_btn = T.button(col, self.script_var.get(), self._pick_script, width=290)
        self.script_btn.pack(anchor="w")
        col = ctk.CTkFrame(hr, fg_color="transparent")
        col.pack(side="left", padx=(0, 12))
        T.muted(col, "Страна (если знаете)", 11).pack(anchor="w")
        self.country_var = ctk.StringVar(value="Авто")
        self.country_box = T.button(col, "Авто", self._pick_hint_country, width=210)
        self.country_box.pack(anchor="w")
        self.hint_btn = T.button(hr, "Пересчитать", self._apply_hints, "primary", width=120)
        self.hint_btn.pack(side="left", anchor="s")
        self.hint_note = T.muted(self.hint_card, "", 12, wraplength=780)
        self.hint_note.pack(anchor="w", padx=18, pady=(2, 14))
        self._hint_visible = False

        # ---- гипотезы ----
        self.hyp_card = T.card(b)
        T.label(self.hyp_card, "Гипотезы GeoCLIP", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 0))
        self.hyp_note = T.muted(self.hyp_card, "Проценты — оценка модели, не гарантия. Выбранная точка уходит на вкладку «Карта».",
                                12, wraplength=780)
        self.hyp_note.pack(anchor="w", padx=18, pady=(2, 6))
        self.hyp_countries = T.muted(self.hyp_card, "", 12, wraplength=780)
        self.hyp_countries.pack(anchor="w", padx=18, pady=(0, 2))
        self.hyp_terrain = T.muted(self.hyp_card, "", 12, wraplength=780)
        self.hyp_terrain.pack(anchor="w", padx=18, pady=(0, 2))
        self.hyp_regions = T.muted(self.hyp_card, "", 12, wraplength=780)
        self.hyp_regions.pack(anchor="w", padx=18, pady=(0, 6))
        self.hyp_body = ctk.CTkFrame(self.hyp_card, fg_color="transparent")
        self.hyp_body.pack(fill="x", padx=18, pady=(0, 14))

        self._hyp_visible = False

    # ---- зона загрузки ----
    def stage_photo(self, path):
        """Фото загружено: показываем его и ждём кнопку «Искать» — до этого можно задать область, город и другие условия."""
        self.show_preview(path)
        self.staged = path
        self.drop_hint.configure(text="Условия — по желанию.\n"
                                      "1 клик по фото — открыть на весь экран  ·  2 клика подряд — выбрать другое")
        self.go_row.pack(fill="x", padx=PAD, pady=(0, 12), after=self.drop)

    def _go(self):
        path, self.staged = self.staged, None
        self.go_row.pack_forget()
        if path:
            self.app.begin_analysis(path)

    def _crop_search(self):
        """Выделить здание рамкой и запустить анализ только по фрагменту."""
        path = self._shown_path or self.staged
        if not path or not Path(path).is_file():
            return self.app.toast("Сначала выберите фото")
        from .crop_tool import CropTool

        def done(crop_path):
            self.app.toast("Фрагмент выделен — ищу по нему")
            self.app.begin_analysis(crop_path)

        try:
            CropTool(self.app, path, done)
        except Exception as e:  # noqa: BLE001
            self.app.toast(f"Не удалось открыть выделение: {e}")

    # 1 клик — фото на весь экран, 2 клика подряд — выбрать другое (пока фото нет — один клик выбирает)
    def _drop_press(self, e):
        self._press_pos = (e.x_root, e.y_root)
        # клик по зоне отдаёт клавиатурный фокус окну — иначе Ctrl+V не работает
        try:
            self.winfo_toplevel().focus_force()
        except Exception:  # noqa: BLE001
            pass

    def _paste_clip(self):
        """Вставить картинку из буфера (кнопка и Ctrl+V)."""
        try:
            from .photo_pick import clipboard_image

            f = clipboard_image(self.app)
        except Exception as exc:  # noqa: BLE001
            self.app.toast(f"Не удалось прочитать буфер: {exc}")
            return
        if f:
            self.app.start_files([f])

    def _drop_release(self, e):
        if self._press_pos is None:
            return
        dx, dy = e.x_root - self._press_pos[0], e.y_root - self._press_pos[1]
        self._press_pos = None
        if abs(dx) > 4 or abs(dy) > 4:
            return
        if not (self._shown_path and Path(self._shown_path).is_file()):
            return self.app.pick_file()
        if self._click_timer is not None:
            self.after_cancel(self._click_timer)
        self._click_timer = self.after(250, self._open_full)      # ждём: вдруг это двойной клик

    def _drop_double(self, e):
        if self._click_timer is not None:
            self.after_cancel(self._click_timer)
            self._click_timer = None
        self.app.pick_file()

    def _open_full(self):
        self._click_timer = None
        try:
            ImageViewer(self.winfo_toplevel(), self._shown_path)
        except Exception as e:  # noqa: BLE001
            self.app.toast(f"Не удалось открыть фото: {e}")

    def show_preview(self, path):
        self.staged = None
        self.go_row.pack_forget()
        try:
            self.paste_btn.pack_forget()
        except Exception:  # noqa: BLE001
            pass
        try:
            im = Image.open(path)
            im.thumbnail((420, 130))
            img = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
            self.preview.configure(image=img)
            self.preview.image = img
            self.preview.pack(before=self.drop_title, pady=(0, 8))
            self._shown_path = str(path)
            self.drop_title.configure(text=str(path).replace("\\", "/").split("/")[-1], font=T.font(15, "bold"))
            self.drop_hint.configure(text="1 клик — открыть на весь экран  ·  2 клика подряд — выбрать другое фото\n"
                                          "или перетащите другой файл, чтобы начать заново")
        except Exception:  # noqa: BLE001
            pass

    def flash_error(self, msg, ms=6000):
        self.drop_err.configure(text=msg)
        self.drop.configure(border_color=C["bad"])
        self.after(ms, self._clear_err)

    def _clear_err(self):
        self.drop_err.configure(text="")
        self.drop.configure(border_color=C["line"])

    # ---- длинные списки: оверлей с прокруткой ----
    def _pick_script(self):
        def done(v):
            self.script_var.set(v)
            self.script_btn.configure(text=v)
        self.app.show_overlay(
            DropdownOverlay,
            values=list(hints.SCRIPTS.values()),
            variable=self.script_var,
            command=done,
            title="Письменность надписей",
            subtitle="Если на вывесках виден алфавит — выберите его, это сузит поиск стран.",
        )

    def _pick_hint_country(self):
        gaz = self.app.gaz
        values = ["Авто"] + (sorted(gaz.countries.values()) if gaz is not None else [])

        def done(v):
            self.country_var.set(v)
            self.country_box.configure(text=v)
        self.app.show_overlay(
            ListPickerOverlay,
            values=values,
            variable=self.country_var,
            command=done,
            title="Страна",
            subtitle="Подсказка нейросети: какая это страна. Начните набирать название — список перейдёт к нужной строке.",
        )

    def _pre_tz(self, label):
        self.app.set_pre(tz_mode=next(k for k, v in tzfilter.MODES.items() if v == label))
        self._tz_text()

    def _tz_text(self):
        """Что нашли в метаданных и как это сузит поиск."""
        st = self.app.sess
        if not st or not st.get("exif"):
            self.tz_lbl.configure(text="")
            self.tz_lbl.pack_forget()
            return
        off, src, _local = tzfilter.photo_offset(st["exif"])
        if off is None:
            self.tz_lbl.configure(text="В метаданных нет пояса камеры (OffsetTime) и времени GPS — по одному времени пояс не определить.")
            if not self.tz_lbl.winfo_manager():
                self.tz_lbl.pack(anchor="w", padx=18, pady=(2, 0))
            return
        mode = self.app.pre.get("tz_mode", "soft")
        names = tzfilter.regions_for(self.app.gaz, st["exif"])
        eff = {"off": "не используется", "soft": "города с другим поясом получают малый вес",
               "strict": "города с другим поясом отбрасываются"}[mode]
        self.tz_lbl.configure(text=f"В метаданных {tzfilter.fmt(off)} ({src}). В РФ это: {', '.join(names) or 'нет совпадений'}. "
                                   f"Сейчас: {eff}.")
        if not self.tz_lbl.winfo_manager():
            self.tz_lbl.pack(anchor="w", padx=18, pady=(2, 0))

    def _pre_where(self):
        self.app.show_overlay(
            RegionPickerOverlay,
            pre=self.app.pre,
            on_apply=self._where_done,
        )

    def _where_done(self, codes, area, city="", country=None):
        self.app.set_pre(regions=codes, area=area, city=city, country=country)
        self.where_lbl.configure(text=regions.describe(self.app.pre, self.app.gaz))
        self._tz_sync()

    # ---- часовой пояс собеседника: берётся из области поиска ----
    def _tz_day(self):
        import datetime as _dt
        try:
            return _dt.date.fromisoformat(self.conv_date.get().strip())
        except ValueError:
            return _dt.date.today()

    def _tz_sync(self):
        """Область выбрана и в ней один пояс — он ставится сам и не меняется (Москва — всегда +3, а не «+6»).
        Поясов несколько — выбор только из них. Области нет — любой пояс на выбор."""
        offs = convo.area_offsets(self.app.gaz, self.app.pre, self._tz_day())
        cur = self.conv_tz.get()
        if offs and len(offs) == 1:
            label = convo.fmt_offset(next(iter(offs)))
            self._tz_locked, self._tz_allowed = True, [label]
            cur = label
        elif offs:
            allowed = [convo.fmt_offset(h) for h in sorted(offs)]
            self._tz_locked, self._tz_allowed = False, ["Не знаю"] + allowed
            if cur not in self._tz_allowed:
                cur = "Не знаю"
        else:
            self._tz_locked, self._tz_allowed = False, convo.utc_offsets()
        if cur != self.conv_tz.get():
            self.conv_tz.set(cur)
        if self.app.pre.get("conv_tz") != cur:
            self.app.set_pre(conv_tz=cur)
        self.conv_tz_btn.configure(text=cur, state="disabled" if self._tz_locked else "normal")
        self.conv_tz_note.configure(text="")

    def _tz_pick(self):
        if self._tz_locked:
            return

        def done(v):
            self.conv_tz.set(v)
            self.app.set_pre(conv_tz=v)
            self.conv_tz_btn.configure(text=v)
        self.app.show_overlay(DropdownOverlay, values=self._tz_allowed, variable=self.conv_tz, command=done,
                              title="Часовой пояс собеседника",
                              subtitle="Если область поиска выбрана, пояс берётся из неё сам.")

    def _pre_clear(self):
        self.surf_var.set("Не знаю")
        self.veg_var.set("Не знаю")
        self.app.set_pre(country=None, city="", surface="", vegetation="", regions=[], area=None)
        self.where_lbl.configure(text="не ограничено")
        self.tz_var.set(tzfilter.MODES["soft"])
        self._tz_text()
        import datetime as _dt
        self.conv_date.set(_dt.date.today().isoformat())
        self.conv_tz.set("Не знаю")
        self.conv_temp.set("Не знаю")
        self.conv_weather.set("Не знаю")
        self._tz_sync()
        self.app.set_pre(plant="")

    def _sync_pre(self):
        """Значения берутся из App.pre (не сбрасываются новым фото). Список стран оверлей берёт сам при открытии."""
        gaz = self.app.gaz
        if gaz is not None and self._pre_countries is None:
            self._pre_countries = sorted(gaz.countries.values())
        self.where_lbl.configure(text=regions.describe(self.app.pre, gaz))
        self._tz_sync()

    def _apply_hints(self):
        side = next((k for k, v in hints.SIDES.items() if v == self.side_var.get()), "any")
        script = next((k for k, v in hints.SCRIPTS.items() if v == self.script_var.get()), "auto")
        iso = None
        typed = self.country_var.get().strip()
        if typed and typed.lower() not in ("авто", "auto"):
            gaz = self.app.gaz
            if gaz is not None:
                iso = next((i for i, n in gaz.countries.items() if n.lower() == typed.lower() or i.lower() == typed.lower()), None)
            if iso is None:
                self.flash_error(f"Страна «{typed}» не найдена: выберите из списка (названия по-английски, например Kazakhstan).")
                return
        self.app.set_hints(side, script, iso)

    def _open_hist(self):
        sel = self._hist_ids.get(self.hist_var.get())
        if sel:
            self.app.open_history(sel)

    def reset(self):
        """Новое фото: убрать ошибки, подсказки и выбор пользователя от прошлого."""
        self._clear_err()
        self._hint_key = None
        self.side_var.set(hints.SIDES["any"])
        self.script_var.set(hints.SCRIPTS["auto"])
        self.script_btn.configure(text=hints.SCRIPTS["auto"])
        self.country_var.set("Авто")
        self.country_box.configure(text="Авто")
        self.hist_var.set("—")
        self.preview.pack_forget()
        self.drop_title.configure(text="Перетащите изображение сюда", font=T.font(18, "bold"))
        self.drop_hint.configure(text="Ctrl+V — вставить из буфера\n"
                                      "Принимаются только изображения: JPG · PNG · WEBP · BMP · TIFF")
        try:
            self.paste_btn.pack(pady=(10, 0))
        except Exception:  # noqa: BLE001
            pass
        # «Подсказки из переписки» (дата, пояс, температура, погода) здесь НЕ сбрасываем: их вводят до нажатия «Искать»,
        # и анализ этого же фото должен их учесть. Очищает их только кнопка «Сбросить».
        self.app.set_pre(plant="")

    def _go_next(self):
        if self._next_page:
            self.app.goto(self._next_page)

    def _render_next(self, st):
        text, page, label = guide.next_step(st, self.app.busy)
        self.b_next.configure(text=("➜ " + text) if text else "")
        self._next_page = page
        if page:
            self.next_btn.configure(text=label, command=self._go_next)
            if not self.next_btn.winfo_manager():
                self.next_btn.pack(side="left", padx=(0, 8), before=self.copy_btn)
        elif self.next_btn.winfo_manager():
            self.next_btn.pack_forget()

    def _render_tz(self, st):
        """Карточка «Пояс из метаданных»: сама показывает области РФ, где снимали при таком смещении UTC."""
        exif = (st or {}).get("exif") or {}
        off, src, _local = tzfilter.photo_offset(exif)
        pairs = tzfilter.region_codes_for(self.app.gaz, exif) if off is not None else []
        if off is None or not pairs or not self.app.cfg.get("tz_card", True):
            if self._tzc_visible:
                self.tzc.pack_forget()
                self._tzc_visible = False
            return
        if not self._tzc_visible:
            self.tzc.pack(fill="x", padx=PAD, pady=(0, 14), after=self.banner)
            self._tzc_visible = True
        self._tz_codes = [c for c, _ in pairs]
        names = [regions.RU_REGIONS[c] for c in self._tz_codes]
        self.tzc_head.configure(text=f"Пояс из метаданных: {tzfilter.fmt(off)} — {len(names)} регион(ов) РФ")
        applied = set(self.app.pre.get("regions") or []) == set(self._tz_codes)
        self.tzc_note.configure(
            text=f"Источник: {src}. В РФ при таком смещении на дату съёмки: {', '.join(names)}. "
                 "Область может лежать в двух поясах, а часы камеры могли не переводиться, поэтому это подсказка, не приговор. "
                 + ("Поиск сейчас ограничен этими областями." if applied else
                    "По умолчанию города с другим поясом лишь получают меньший вес (режим «Мягко»)."))
        self.tzc_btn.configure(state="disabled" if (self.app.busy or applied) else "normal")
        if applied:
            self.tzc_clear.pack(side="left", padx=8)
        else:
            self.tzc_clear.pack_forget()

    def _tz_apply(self):
        self.app.set_pre(regions=list(self._tz_codes))
        self.where_lbl.configure(text=regions.describe(self.app.pre, self.app.gaz))

    def _tz_unapply(self):
        self.app.set_pre(regions=[])
        self.where_lbl.configure(text=regions.describe(self.app.pre, self.app.gaz))

    def _render_gps(self, st):
        gc = (st or {}).get("gps_check")
        want = bool(gc) and (st.get("exif") or {}).get("gps") is not None
        if not want:
            if self._gps_visible:
                self.gps_card.pack_forget()
                self._gps_visible = False
            return
        if not self._gps_visible:
            self.gps_card.pack(fill="x", padx=PAD, pady=(0, 14), after=self.banner)
            self._gps_visible = True
        col = {"ok": C["ok"], "warn": C["warn"], "fail": C["bad"]}.get(gc["status"], C["text"])
        self.gps_head.configure(text="Проверка GPS: " + gc["headline"], text_color=col)
        for w in self.gps_body.winfo_children():
            w.destroy()
        mark = {"ok": ("✓", C["ok"]), "warn": ("!", C["warn"]), "fail": ("✗", C["bad"]), "info": ("•", C["idle"])}
        for it in gc["items"]:
            r = ctk.CTkFrame(self.gps_body, fg_color="transparent")
            r.pack(fill="x", pady=2)
            sym, c = mark.get(it["status"], mark["info"])
            T.label(r, sym, 13, c, width=22).pack(side="left", anchor="n")
            T.muted(r, it["text"], 12, wraplength=720, justify="left").pack(side="left", anchor="w")
        self.gps_note.configure(text=gc.get("limit", ""))

    # ---- отрисовка ----
    def render(self):
        app, st = self.app, self.app.sess
        self._sync_pre()
        self._tz_text()
        entries = history.list_entries()
        show_hist = app.cfg.get("keep_history", True) and bool(entries)
        if show_hist and not self._hist_shown:
            self.hist_row.pack(fill="x", padx=PAD, pady=(0, 16), after=self.drop)
            self._hist_shown = True
        elif not show_hist and self._hist_shown:
            self.hist_row.pack_forget()
            self._hist_shown = False
        self._hist_ids = {label: eid for eid, label in entries}
        vals = [label for _, label in entries] or ["— пусто —"]
        self.hist_menu.configure(values=vals)
        if st:
            cur = next((lbl for eid, lbl in entries if eid == st["id"]), None)
            if cur:
                self.hist_var.set(cur)

        steps = (st or {}).get("steps") or []
        for i, (dot, txt) in enumerate(self.step_ui):
            s = steps[i] if i < len(steps) else {"status": "pending", "text": ""}
            sym, col = T.STATUS_STYLE[s["status"]]
            dot.configure(text=sym, text_color=col)
            txt.configure(text=s["text"] or ("ожидает" if s["status"] == "pending" else ""))

        self._render_banner(st)
        self._render_next(st)
        self._render_gps(st)
        self._render_tz(st)
        self._render_hints(st)
        self._render_hyps(st)

    def _render_hints(self, st):
        want = bool(st) and not (st.get("exif") or {}).get("gps") and bool(st.get("clip") or st.get("ocr"))
        if want and not self._hint_visible:
            self.hint_card.pack(fill="x", padx=PAD, pady=(0, 14), after=self.steps_card)
            self._hint_visible = True
        elif not want and self._hint_visible:
            self.hint_card.pack_forget()
            self._hint_visible = False
        if not want:
            return
        h = st.get("hints") or pipeline.DEFAULT_HINTS
        gaz = self.app.gaz
        if gaz is not None and getattr(self, "_country_names", None) is None:
            self._country_names = sorted(gaz.countries.values())
        key = (st["id"], h.get("side"), h.get("script"), h.get("country"))
        if getattr(self, "_hint_key", None) != key:
            self._hint_key = key
            iso = h.get("country")
            name = gaz.countries.get(iso, "Авто") if (gaz is not None and iso) else "Авто"
            self.country_var.set(name)
            self.country_box.configure(text=name)
            self.side_var.set(hints.SIDES.get(h.get("side", "any"), hints.SIDES["any"]))
            sc = hints.SCRIPTS.get(h.get("script", "auto"), hints.SCRIPTS["auto"])
            self.script_var.set(sc)
            self.script_btn.configure(text=sc)
        o = st.get("ocr") or {}
        bits = []
        if o.get("error"):
            bits.append("Надписи не прочитаны: " + o["error"])
        elif o.get("items") is not None and o.get("backend"):
            sc = hints.SCRIPTS.get(o.get("script") or "", "")
            bits.append(f"Надписей распознано: {len(o['items'])}" + (f"  ·  письменность: {sc.lower()}" if sc else ""))
        applied = st.get("hints_applied")
        if applied:
            bits.append("Применено: " + ", ".join(applied["parts"]))
        self.hint_note.configure(text="   ".join(bits))
        self.hint_btn.configure(state="disabled" if self.app.busy else "normal")

    def _render_banner(self, st):
        shown = bool(st)
        for b in self.b_btns + self.exp_btns:
            b.configure(state="normal" if shown else "disabled")
        addr = ((st or {}).get("address") or {}).get("text", "")
        self.b_addr.configure(text=("Адрес: " + addr) if addr else "")
        if not st:
            self.b_head.configure(text="Результат появится здесь")
            self.b_sub.configure(text="")
            return
        pt, sun, ex = st.get("point"), st.get("sun"), st.get("exif") or {}
        coords = f"{pt['lat']:.6f}, {pt['lon']:.6f}" if pt else ""
        running = any(s["status"] == "running" for s in st["steps"])
        if running:
            head, sub = "Анализ…", "Идёт обработка, подробности — на вкладке «Логи»."
        elif ex.get("gps") and (pt or {}).get("source") == "exif":
            gc = st.get("gps_check") or {}
            head = {"ok": "GPS найден и подтверждён проверками", "warn": "GPS найден, но вызывает сомнения",
                    "fail": "GPS найден, но, вероятно, подделан"}.get(gc.get("status"), "GPS найден в метаданных")
            sub = coords
        elif sun and sun.get("status") == "fail":
            head = "Гипотеза не прошла проверку SunCalc"
            sub = "Физика не сходится. Выберите следующую гипотезу ниже или проверьте другую точку."
        elif sun and sun.get("status") == "ok":
            head, sub = "Физика сходится", f"{pt['label']}  ·  {coords}" if pt else ""
        elif pt and pt.get("source") in ("streetclip", "geoclip"):
            p = (st.get("clip") or {}).get("places", [{}])[pt["hyp"] or 0]
            head = f"Гипотеза: {pt['label']}" + (f"  ·  {T.pct(p['p'])}" if p.get("p") is not None else "")
            sub = "Дальше: найдите конкретную улицу на вкладке «Карта», затем проверьте тенью в «SunCalc»."
        elif pt:
            head, sub = pt.get("label") or "Точка выбрана", coords
        elif st["steps"][1]["status"] == "fail":
            head, sub = "GeoCLIP не отработал", st["steps"][1]["text"]
        else:
            head, sub = "Нет данных для определения места", "Подсказок в метаданных нет, а модель не дала гипотез."
        self.b_head.configure(text=head)
        self.b_sub.configure(text=sub)

    def _render_hyps(self, st):
        clip = (st or {}).get("clip")
        if not clip or not clip.get("places"):
            if self._hyp_visible:
                self.hyp_card.pack_forget()
                self._hyp_visible = False
            return
        if not self._hyp_visible:
            self.hyp_card.pack(fill="x", padx=PAD, pady=(0, 14), after=self.steps_card)
            self._hyp_visible = True

        regs = clip.get("regions") or []
        if regs:
            txt = "  ·  ".join(f"{r['region']} {T.pct(r['p'])}" for r in regs[:5])
            self.hyp_countries.configure(text="Области: " + txt)
        else:
            self.hyp_countries.configure(text="")
        tr = terrain.describe(clip.get("terrain"))
        self.hyp_terrain.configure(text=("Рельеф: " + tr if tr else ""))
        self.hyp_regions.configure(text="")

        for w in self.hyp_body.winfo_children():
            w.destroy()

        sel = (st.get("point") or {}).get("hyp")
        rejected = set(st.get("rejected", []))
        for i, p in enumerate(clip["places"][:10]):
            r = ctk.CTkFrame(self.hyp_body, fg_color=C["card2"] if i == sel else "transparent", corner_radius=2)
            r.pack(fill="x", pady=2)
            r.grid_columnconfigure(1, weight=1)
            T.label(r, "◉" if i == sel else "○", 14, C["accent"] if i == sel else C["idle"], width=26).grid(
                row=0, column=0, padx=(10, 0), pady=8)
            name = p.get("city") or f"{p['lat']:.4f}, {p['lon']:.4f}"
            label_txt = f"{name}, {p['country']}" if p.get("country") else name
            T.label(r, label_txt, 13, C["mute"] if i in rejected else C["text"], weight="bold").grid(
                row=0, column=1, sticky="w", padx=8)
            T.muted(r, f"{p['lat']:.3f}, {p['lon']:.3f}", 11).grid(row=0, column=2, padx=8)
            bar = T.progress(r, 150, C["bad"] if i in rejected else C["accent"])
            bar.set(min(1.0, p["p"]))
            bar.grid(row=0, column=3, padx=8)
            T.label(r, T.pct(p['p']), 13, width=44).grid(row=0, column=4)
            if i in rejected:
                T.label(r, "✗ отклонена", 11, C["bad"], width=84).grid(row=0, column=5)
            else:
                T.button(r, "Выбрать", lambda k=i: self.app.select_hypothesis(k), "quiet", width=80, height=26,
                         state="disabled" if i == sel else "normal").grid(row=0, column=5, padx=(0, 8))