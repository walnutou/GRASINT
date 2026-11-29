import math
import threading
import tkinter as tk
from datetime import date, datetime, time as dtime
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from core import exif, heading, osm, relief_atlas, sun, sun_regions, terrain
from . import inputs
from . import theme as T
from .dropdown_overlay import DropdownOverlay
from .photo_pick import PhotoPick
from .theme import C, PAD

VERDICT_COLOR = {"ok": C["ok"], "warn": C["warn"], "fail": C["bad"], "none": C["idle"]}


def _num(s: str):
    s = (s or "").strip().replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError as e:
        raise ValueError(f"«{s}» — не число") from e


class SunPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        b = self.body
        T.title(b, "Проверка физикой — SunCalc")

        # ============================================================
        #  БЛОК 1: проверка точки
        # ============================================================
        c = T.card(b)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        self.pt = T.label(c, "Точка не выбрана", 14, weight="bold", wraplength=760)
        self.pt.pack(anchor="w", padx=18, pady=(14, 10))
        self.v = {k: ctk.StringVar() for k in ("date", "time", "tz", "h", "l", "bear", "tel", "taz")}
        self.v["tel"].set(str(self.app.cfg.get("tol_el", 6)))
        self.v["taz"].set(str(self.app.cfg.get("tol_az", 25)))
        grid = ctk.CTkFrame(c, fg_color="transparent")
        grid.pack(fill="x", padx=18)

        def _attach(entry, key):
            if key in ("h", "l"):
                inputs.float_range(entry, 0, 100, 2, 6)
            elif key == "bear":
                inputs.float_range(entry, 0, 360, 1, 6)
            elif key in ("tel", "taz"):
                inputs.integer(entry, 0, 90, 2)
            elif key == "f35":
                inputs.integer(entry, 1, 2000, 4)
            elif key == "date":
                inputs.date(entry)
            elif key == "time":
                inputs.clock(entry)
            elif key == "tz":
                inputs.tz(entry)

        def field(col, row, text, key, width, ph=""):
            f = ctk.CTkFrame(grid, fg_color="transparent")
            f.grid(row=row, column=col, sticky="w", padx=(0, 12), pady=(0, 10))
            T.muted(f, text, 11).pack(anchor="w")
            if key == "tz":
                return self._tz_widget(f, self.v[key], width,
                                       on_change=lambda _v: setattr(self, "tz_auto", False))
            e = T.entry(f, width, textvariable=self.v[key], placeholder_text=ph)
            _attach(e, key)
            e.pack(anchor="w")
            return e

        field(0, 0, "Дата (ГГГГ-ММ-ДД)", "date", 200)
        field(1, 0, "Время (ЧЧ:ММ, местное)", "time", 200)
        tz = field(2, 0, "Часовой пояс", "tz", 250)
        if hasattr(tz, "_entry"):
            tz.bind("<Key>", lambda e: setattr(self, "tz_auto", False))
        self.tz_auto = True
        field(0, 1, "Высота предмета (любые единицы)", "h", 200)
        field(1, 1, "Длина его тени (те же единицы)", "l", 200)
        field(2, 1, "Азимут тени, ° (0=север, 90=восток; можно пусто)", "bear", 250)

        self._time_lock = False
        trow = ctk.CTkFrame(c, fg_color="transparent")
        trow.pack(fill="x", padx=18, pady=(2, 0))
        self.time_slider = T.slider(c, 0, 1439, 1439, command=self._on_time_slider, width=680)
        self.time_slider.set(720)
        self.time_slider.pack(anchor="w", padx=18, pady=(2, 2))
        self.time_lbl = T.muted(c, "12:00", 12, wraplength=780, justify="left")
        self.time_lbl.pack(anchor="w", padx=18, pady=(0, 4))

        self.err = T.label(c, "", 12, C["bad"], wraplength=760)
        self.err.pack(anchor="w", padx=18)
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(anchor="w", padx=18, pady=(8, 16))
        T.button(row, "Проверить", self._check, "primary", width=130).pack(side="left", padx=(0, 8))
        T.button(row, "Открыть SunCalc.org", self._open_site, width=170).pack(side="left", padx=(0, 8))
        T.button(row, "Из метаданных", self._refill, "quiet", width=130).pack(side="left", padx=(0, 8))
        T.button(row, "Измерить тень на фото", self._measure, width=190).pack(side="left", padx=(0, 8))
        T.button(row, "Как отметить? Примеры", self.app.show_examples, "quiet", width=190).pack(side="left")

        self.v["time"].trace_add("write", lambda *_: self._sync_slider_from_field())
        self.v["bear"].trace_add("write", lambda *_: self._on_time_slider(self.time_slider.get()))

        # ---- 3D просмотр (Streets GL) ----
        sc = T.card(b)
        sc.pack(fill="x", padx=PAD, pady=(0, 12))
        hdr = ctk.CTkFrame(sc, fg_color="transparent")
        hdr.pack(fill="x", padx=18, pady=(14, 2))
        T.label(hdr, "3D: солнце и тени", 15, weight="bold").pack(side="left")
        self.sun_meta = T.muted(sc, "", 11, wraplength=820, justify="left")
        self.sun_meta.pack(anchor="w", padx=18, pady=(4, 2))
        T.muted(sc, "Настоящие 3D-здания, крыши, деревья и дороги. Карта откроется "
                    "на выбранной точке с солнцем и тенями на указанные дату и время. "
                    "Sunpath получает эти же данные в буфер обмена.", 11,
                wraplength=820).pack(anchor="w", padx=18, pady=(0, 6))
        row3 = ctk.CTkFrame(sc, fg_color="transparent")
        row3.pack(fill="x", padx=18, pady=(4, 14))
        T.button(row3, "Открыть 3D в браузере", self._open_streets,
                 "primary", width=250, height=40).pack(side="right")
        T.button(row3, "Sunpath", self._open_sunpath,
                 "ghost", width=130, height=40).pack(side="right", padx=(0, 8))
        T.muted(row3, "Streets GL · OSM · MIT", 10).pack(side="left")
        for _key in ("date", "time", "tz"):
            self.v[_key].trace_add("write", lambda *_: self._update_sun_meta())
        self._update_sun_meta()


        # ============================================================
        #  БЛОК 2: направление камеры + визуализатор
        # ============================================================
        hc = T.card(b)
        self.h_card = hc
        hc.pack(fill="x", padx=PAD, pady=(0, 12))
        self._heading_shown = True
        T.label(hc, "Куда смотрела камера (север / юг на фото)", 15, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        self._h_mode = ctk.StringVar(value="Солнце и тень")
        mrow = ctk.CTkFrame(hc, fg_color="transparent")
        mrow.pack(fill="x", padx=18, pady=(0, 8))
        self._hmode_row = mrow
        self._hmode_parent = hc
        T.muted(mrow, "Режим:", 11).pack(side="left", padx=(0, 8))
        T.segmented(
            mrow, values=["Солнце и тень", "По Mapillary"], variable=self._h_mode, command=self._h_set_mode,
            font=T.font(12), fg_color=C["card2"], selected_color=C["accent"],
            selected_hover_color=C["accent_h"], unselected_color=C["card2"],
            unselected_hover_color=C["line"], text_color=C["text"], height=28,
        ).pack(side="left")
        hm = ctk.CTkFrame(hc, fg_color="transparent")
        hm.pack(fill="x")
        self._hh_manual_parent = hm
        self.h_manual = hm
        self._build_mp_view(hc)

        self._h_photo = None
        h_drop = ctk.CTkFrame(hm, height=70, fg_color=C["card2"], corner_radius=2,
                              border_width=2, border_color=C["line"])
        h_drop.pack(fill="x", padx=18, pady=(0, 8))
        h_drop.pack_propagate(False)
        self.h_drop_ref = h_drop
        self.h_drop_lbl = T.muted(h_drop, "Перетащите фото сюда или кликните — если в Analysis фото нет",
                                  12, anchor="center", justify="center")
        self.h_drop_lbl.place(relx=0.5, rely=0.5, anchor="center")
        for w in (h_drop, self.h_drop_lbl):
            w.bind("<Button-1>", lambda e: self._h_pick_file())
            try:
                w.configure(cursor="hand2")
            except Exception:  # noqa: BLE001
                pass

        self.hv2 = {k: ctk.StringVar() for k in ("lat", "lon", "date", "time", "tz", "f35")}
        self.hv2["tz"].set("Не знаю")
        hgrid = ctk.CTkFrame(hm, fg_color="transparent")
        hgrid.pack(fill="x", padx=18, pady=(0, 6))

        def hfield(col, text, key, width, ph=""):
            f = ctk.CTkFrame(hgrid, fg_color="transparent")
            f.grid(row=0, column=col, sticky="w", padx=(0, 12))
            T.muted(f, text, 11).pack(anchor="w")
            if key == "tz":
                self._tz_widget(f, self.hv2[key], width)
                return
            e = T.entry(f, width, textvariable=self.hv2[key], placeholder_text=ph)
            if key == "lat":
                inputs.coordinate(e, 90.0, 9)
            elif key == "lon":
                inputs.coordinate(e, 180.0, 10)
            elif key == "f35":
                inputs.integer(e, 1, 2000, 4)
            elif key == "date":
                inputs.date(e)
            elif key == "time":
                inputs.clock(e)
            elif key == "tz":
                inputs.tz(e)
            e.pack(anchor="w")

        hfield(0, "Широта", "lat", 130, "55.7511")
        hfield(1, "Долгота", "lon", 130, "37.8246")
        hfield(2, "Дата (ГГГГ-ММ-ДД)", "date", 160, "2026-10-14")
        hfield(3, "Время (ЧЧ:ММ)", "time", 130, "12:00")
        hfield(4, "Часовой пояс", "tz", 200, "+03:00")
        hfield(5, "Фокусное (экв. 35 мм)", "f35", 160, "из EXIF")

        hrow_use = ctk.CTkFrame(hm, fg_color="transparent")
        hrow_use.pack(fill="x", padx=18, pady=(0, 6))
        T.button(hrow_use, "Взять точку и время из Analysis", self._h_fill_from_session,
                 "ghost", width=290).pack(side="left")

        # ---- переключатель вида ----
        vrow1 = ctk.CTkFrame(hm, fg_color="transparent")
        vrow1.pack(fill="x", padx=18, pady=(6, 2))
        T.muted(vrow1, "Вид:", 11).pack(side="left", padx=(0, 8))
        self._viz_view = ctk.StringVar(value="сверху")
        T.segmented(
            vrow1, values=["сверху", "спереди"], variable=self._viz_view, command=lambda v: self._viz_redraw(),
            font=T.font(12), fg_color=C["card2"], selected_color=C["accent"],
            selected_hover_color=C["accent_h"], unselected_color=C["card2"],
            unselected_hover_color=C["line"], text_color=C["text"], height=28,
        ).pack(side="left")

        self._viz_dir = ctk.StringVar(value="Ю")
        T.muted(vrow1, "  Смотрю на:", 11).pack(side="left", padx=(12, 6))
        T.segmented(
            vrow1, values=["С", "В", "Ю", "З"], variable=self._viz_dir, command=lambda v: self._viz_redraw(),
            font=T.font(12), fg_color=C["card2"], selected_color=C["accent"],
            selected_hover_color=C["accent_h"], unselected_color=C["card2"],
            unselected_hover_color=C["line"], text_color=C["text"], height=28,
        ).pack(side="left")
        vrow2 = ctk.CTkFrame(hm, fg_color="transparent")
        vrow2.pack(fill="x", padx=18, pady=(2, 2))
        T.muted(vrow2, "Время суток:", 11).pack(side="left", padx=(0, 8))
        self._demo_slider = ctk.CTkSlider(vrow2, from_=0, to=1439, number_of_steps=1439, width=420,
                                          command=self._demo_slide)
        self._demo_slider.pack(side="left")
        self.demo_time_lbl = T.muted(vrow2, "", 12)
        self.demo_time_lbl.pack(side="left", padx=10)

        self.demo = tk.Canvas(hm, width=700, height=440, bg=C["bg"], highlightthickness=0)
        self.demo.pack(fill="x", padx=18, pady=(6, 4))
        self.demo_lbl = T.muted(hm, "", 12, wraplength=780, justify="left")
        self.demo_lbl.pack(anchor="w", padx=18, pady=(0, 6))

        self.demo_cx = 350
        self.demo_cy = 235
        self.demo_r = 170
        self.demo_stick_h = 120
        self.demo_sun_x = self.demo_cx
        self.demo_sun_y = self.demo_cy
        self._demo_sun = None            # (азимут, высота) солнца для полей выше; схема только показывает расчёт
        self._demo_job = None
        for _k in ("lat", "lon", "date", "time", "tz"):
            self.hv2[_k].trace_add("write", self._demo_schedule)
        self.after(200, self._demo_refresh)

        self.herr = T.label(hm, "", 12, C["bad"], wraplength=760)
        self.herr.pack(anchor="w", padx=18, pady=(2, 4))

        # ---- компас для блока 1 ----
        hres = ctk.CTkFrame(hm, fg_color="transparent")
        hres.pack(fill="x", padx=18, pady=(4, 14))
        self.hcv = tk.Canvas(hres, width=170, height=170, bg=C["card"], highlightthickness=0)
        self.hcv.pack(side="left", padx=(0, 16))
        self.htext = T.muted(hres, "", 13, wraplength=560, justify="left")
        self.htext.pack(side="left", anchor="n")
        self._draw_compass(None, None)

        # ============================================================
        #  БЛОК 3: «Где могло быть по солнцу»
        # ============================================================
        self.sr_card = T.card(b)
        self.sr_card.pack(fill="x", padx=PAD, pady=(0, 12))

        sr_head = ctk.CTkFrame(self.sr_card, fg_color="transparent")
        sr_head.pack(fill="x", padx=18, pady=(14, 2))
        T.label(sr_head, "Где могло быть по солнцу", 15, weight="bold").pack(side="left")

        self.sr_city_var = ctk.StringVar(value="—")
        self.sr_city_name = ""
        self.sr_city_btn = T.button(sr_head, "Город: —", self._pick_target_city, width=200)
        self.sr_city_btn.pack(side="right", padx=(6, 0))

        self.sr_country_var = ctk.StringVar(value="Авто")
        self.sr_country_iso = ""
        self.sr_country_btn = T.button(sr_head, "Страна: Авто", self._pick_target_country, width=200)
        self.sr_country_btn.pack(side="right")


        self.sr_drop = ctk.CTkFrame(self.sr_card, height=80, fg_color=C["card2"], corner_radius=2,
                                     border_width=2, border_color=C["line"])
        self.sr_drop.pack(fill="x", padx=18, pady=(0, 8))
        self.sr_drop.pack_propagate(False)
        self.sr_drop_ref = self.sr_drop
        self.sr_drop_lbl = T.muted(self.sr_drop, "",
                                    12, anchor="center", justify="center")
        self.sr_drop_lbl.place(relx=0.5, rely=0.5, anchor="center")
        for w in (self.sr_drop, self.sr_drop_lbl):
            w.bind("<Button-1>", lambda e: self._sr_pick_file())
            try:
                w.configure(cursor="hand2")
            except Exception:  # noqa: BLE001
                pass

        self._sr_shadow_h = None
        self._sr_shadow_l = None
        self._sr_photo = None
        self._sr_geom = None            # точки последнего измерения тени (основание, верх, конец) и размер кадра
        self._sr_f35 = None             # фокусное (эквивалент 35 мм) из EXIF
        self._sr_alt_auto = False       # высота солнца в поле подставлена автоматически
        self._sr_az_auto = False        # азимут тени в поле подставлен автоматически
        self.sr_cam = ctk.StringVar()
        sr_mark = ctk.CTkFrame(self.sr_card, fg_color="transparent")
        sr_mark.pack(anchor="w", padx=18, pady=(0, 8))
        T.button(sr_mark, "Измерить тень на фото", self._sr_measure_shadow, width=200).pack(side="left", padx=(0, 6))
        self.sr_shadow_lbl = T.muted(sr_mark, "", 11)
        self.sr_shadow_lbl.pack(side="left")

        sr_cam = ctk.CTkFrame(self.sr_card, fg_color="transparent")
        sr_cam.pack(anchor="w", padx=18, pady=(0, 2))
        T.muted(sr_cam, "Направление камеры, °:", 11).pack(side="left", padx=(0, 8))
        cam_entry = T.entry(sr_cam, 90, textvariable=self.sr_cam, placeholder_text="напр. 135")
        inputs.float_range(cam_entry, 0, 360, 1, 5)
        cam_entry.pack(side="left")
        self.sr_az_lbl = T.muted(self.sr_card, "", 11, wraplength=760, justify="left")
        self.sr_az_lbl.pack(anchor="w", padx=18, pady=(0, 8))
        self.sr_cam.trace_add("write", lambda *_: self._sr_recalc_az())

        srv = ctk.CTkFrame(self.sr_card, fg_color="transparent")
        srv.pack(fill="x", padx=18, pady=(0, 6))
        self.srv = {k: ctk.StringVar() for k in ("date", "bear", "tz", "sun_alt")}
        self.srv["tz"].set("Не знаю")

        def sr_field(col, text, key, width, ph=""):
            f = ctk.CTkFrame(srv, fg_color="transparent")
            f.grid(row=0, column=col, sticky="w", padx=(0, 12))
            T.muted(f, text, 11).pack(anchor="w")
            if key == "tz":
                self._tz_widget(f, self.srv[key], width)
                return
            e = T.entry(f, width, textvariable=self.srv[key], placeholder_text=ph)
            if key == "bear":
                inputs.float_range(e, 0, 360, 1, 6)
            elif key == "sun_alt":
                inputs.float_range(e, -90, 90, 1, 5)
            elif key == "date":
                inputs.date(e)
            elif key == "tz":
                inputs.tz(e)
            e.pack(anchor="w")

        sr_field(0, "Дата (ГГГГ-ММ-ДД)", "date", 190, "2026-10-14")
        sr_field(1, "Азимут тени, ° (необяз.)", "bear", 180, "0=север, 90=восток")
        sr_field(2, "Высота солнца, ° (необяз.)", "sun_alt", 180, "например 27")
        sr_field(3, "Часовой пояс (необяз.)", "tz", 220, "Europe/Moscow или +03:00")

        self.sr_tol = ctk.StringVar(value="20")

        sr_ter = ctk.CTkFrame(self.sr_card, fg_color="transparent")
        sr_ter.pack(fill="x", padx=18, pady=(6, 0))
        T.muted(sr_ter, "Местность:", 11).pack(side="left", padx=(0, 8))
        self.sr_terrain = ctk.StringVar(value="Авто")
        T.segmented(
            sr_ter, values=["Выкл", "Авто", "Равнина", "Холмы", "Горы"],
            variable=self.sr_terrain, command=lambda v: self._sr_terrain_status(),
            font=T.font(12), fg_color=C["card2"], selected_color=C["accent"],
            selected_hover_color=C["accent_h"], unselected_color=C["card2"],
            unselected_hover_color=C["line"], text_color=C["text"], height=28,
        ).pack(side="left")
        self.sr_terrain_lbl = T.muted(sr_ter, "", 10, wraplength=420, justify="left")
        self.sr_terrain_lbl.pack(side="left", padx=(10, 0))

        # Параметры поиска оставлены в коде, но не показываются: значения по умолчанию.
        self.sr_strict = ctk.StringVar(value="Строго")
        self.sr_preset = ctk.StringVar(value="Быстро")
        self.sr_grid = ctk.StringVar(value="6°")
        self.sr_step = ctk.StringVar(value="10 мин")
        self.sr_strict_lbl = T.muted(self.sr_card, "", 10)
        self.sr_est_lbl = T.muted(self.sr_card, "", 11)
        self._sr_update_estimate()

        sr_btn = ctk.CTkFrame(self.sr_card, fg_color="transparent")
        sr_btn.pack(anchor="w", padx=18, pady=(8, 4))
        self.sr_go = T.button(sr_btn, "Найти регионы", self._sr_find, "primary", width=170)
        self.sr_go.pack(side="left")
        self.h_btn = T.button(sr_btn, "Скрыть направление", self._toggle_heading, "ghost", width=190)
        self.h_btn.pack(side="left", padx=(8, 0))
        self.sr_go_hint = T.muted(sr_btn, "", 12, wraplength=620, justify="left")
        self.sr_go_hint.pack(side="left", padx=12)

        self.sr_status = T.muted(self.sr_card, "", 12, wraplength=780, justify="left")
        self.sr_status.pack(anchor="w", padx=18, pady=(4, 4))
        self.sr_results = ctk.CTkFrame(self.sr_card, fg_color="transparent", height=0)
        self.sr_results.pack(fill="x", padx=18, pady=(0, 14))

        # ---- результат блока 1 ----
        self.rc = T.card(b)
        self.chip = ctk.CTkLabel(self.rc, text="", corner_radius=8, height=26, font=T.font(12, "bold"),
                                 text_color="#0b0d12", fg_color=C["idle"])
        self.chip.pack(anchor="w", padx=18, pady=(16, 6))
        self.head = T.label(self.rc, "", 20, weight="bold", wraplength=760)
        self.head.pack(anchor="w", padx=18)
        self.lines = T.muted(self.rc, "", 13, wraplength=780, justify="left")
        self.lines.pack(anchor="w", padx=18, pady=(8, 4))
        self.wins = T.muted(self.rc, "", 12, wraplength=780)
        self.wins.pack(anchor="w", padx=18, pady=(0, 6))
        self.cv = tk.Canvas(self.rc, height=190, bg=C["card"], highlightthickness=0)
        self.cv.pack(fill="x", padx=18, pady=(4, 6))
        self.cv.bind("<Configure>", lambda e: self._draw_chart())
        self.note = T.muted(self.rc, "Проверка может опровергнуть гипотезу, но не доказать.", 11, wraplength=780)
        self.note.pack(anchor="w", padx=18, pady=(0, 10))
        self.reject_btn = T.button(self.rc, "Отклонить гипотезу и взять следующую", self.app.reject_and_next,
                                   "danger", width=300)
        self._reject_shown = False
        self._chart = None
        self._rc_visible = False
        self._for = None
        self._last_sr = None

        self._update_city_btn()
        for _var in (self.v["date"], self.hv2["date"], self.srv["date"]):
            inputs.date_mask(_var)
        self.after(100, self._sr_autofill)
        self.after(200, lambda: self._on_time_slider(self.time_slider.get()))
        self.after(300, self._h_fill_from_session)
        self.after(400, self._viz_redraw)

    # =========================================================
    #  Ctrl+V — умная вставка в дроп-зону блока 2 или 3
    # =========================================================
    def _inside(widget, anchor):
        w = widget
        while w is not None:
            if w is anchor:
                return True
            w = getattr(w, "master", None)
        return False

    def paste_image_at(self, widget):
        """Ctrl+V: если мышь над блоком «Где могло быть по солнцу» — туда, иначе в основное фото."""
        target = "sr" if self._inside(widget, getattr(self, "sr_card", None)) else "main"
        self.paste_image(target=target)

    def _paste_path(self, path, target):
        if target == "sr":
            self._sr_load_photo(path)
            self._auto_analyze(path)
        else:
            self._h_pick_from_path(path)

    def paste_image(self, target="main"):
        try:
            from PIL import ImageGrab
        except ImportError:
            self.app.toast("Вставка из буфера недоступна")
            return
        try:
            data = ImageGrab.grabclipboard()
        except Exception as e:  # noqa: BLE001
            self.app.toast(f"Ошибка буфера: {e}")
            return
        if isinstance(data, list):
            if not data:
                self.app.toast("В буфере нет файлов")
                return
            self._paste_path(str(data[0]), target)
            return
        if data is None:
            self.app.toast("В буфере нет картинки")
            return
        from core.paths import CACHE_DIR
        import time as _time
        f = CACHE_DIR / f"clipboard_sun_{_time.strftime('%Y%m%d_%H%M%S')}.png"
        try:
            data.save(f)
        except Exception as e:  # noqa: BLE001
            self.app.toast(f"Не удалось сохранить: {e}")
            return
        self._paste_path(str(f), target)

    def _h_pick_from_path(self, path):
        self._h_photo = path
        try:
            self.app.note_photo(path)
        except Exception:  # noqa: BLE001
            pass
        self.h_drop_lbl.configure(text=f"Загружено: {Path(path).name}", text_color=C["mute"])
        try:
            res = exif.read(path)
        except Exception:  # noqa: BLE001
            res = None
        self._auto_analyze(path)
        if res:
            taken = res.taken or {}
            if taken.get("local"):
                d, t = taken["local"].split("T")
                if not self.hv2["date"].get().strip():
                    self.hv2["date"].set(d)
                if not self.hv2["time"].get().strip():
                    self.hv2["time"].set(t[:5])
            if not self._tz_text(self.hv2["tz"]) and taken.get("offset"):
                self.hv2["tz"].set(taken["offset"])
            if not self.hv2["f35"].get().strip():
                v = heading.parse_focal35(((res.raw or {})))
                if v:
                    self.hv2["f35"].set(f"{v:g}")
        self._h_fill_defaults()

    # =========================================================
    #  Визуализатор
    # =========================================================
    def _demo_refresh(self):
        """Солнце на схеме считается по полям выше (широта, долгота, дата, время, пояс). Не заполнены или неверны — схема пустая."""
        self._demo_job = None
        try:
            lat, lon = _num(self.hv2["lat"].get()), _num(self.hv2["lon"].get())
            if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
            when = sun.make_local(self.hv2["date"].get(), self.hv2["time"].get(), self._tz_text(self.hv2["tz"]) or "UTC")
            self._demo_sun = sun.position(when, lat, lon)
        except Exception:  # noqa: BLE001
            self._demo_sun = None
        self._viz_redraw()

    def _demo_slide(self, value):
        """Ползунок времени суток: переписывает поле времени, схема пересчитывается."""
        m = int(float(value))
        txt = f"{m // 60:02d}:{m % 60:02d}"
        self.demo_time_lbl.configure(text=txt)
        self._demo_slider_lock = True
        self.hv2["time"].set(txt)
        self._demo_slider_lock = False

    def _demo_sync_slider(self):
        try:
            hh, mm = self.hv2["time"].get().strip().split(":")
            self._demo_slider.set(int(hh) * 60 + int(mm))
            self.demo_time_lbl.configure(text=f"{int(hh):02d}:{int(mm):02d}")
        except (ValueError, AttributeError):
            pass

    def _demo_schedule(self, *_):
        if not getattr(self, "_demo_slider_lock", False):
            self._demo_sync_slider()
        if getattr(self, "_demo_job", None):
            try:
                self.after_cancel(self._demo_job)
            except Exception:  # noqa: BLE001
                pass
        self._demo_job = self.after(250, self._demo_refresh)

    def _demo_geometry(self):
        """(азимут солнца, высота, азимут тени, длина тени в пикселях, видно_ли_на_схеме) или None, если данных нет.
        Заодно ставит demo_sun_x/y — положение значка солнца на схеме."""
        st = getattr(self, "_demo_sun", None)
        if not st:
            return None
        sun_az, alt = st
        cx, cy, r = self.demo_cx, self.demo_cy, self.demo_r
        visible = True
        if self._viz_view.get() == "сверху":
            dist = r * (1.0 - max(0.0, min(90.0, alt)) / 90.0)
            a = math.radians(sun_az)
            self.demo_sun_x, self.demo_sun_y = cx + dist * math.sin(a), cy - dist * math.cos(a)
        else:
            d = ((sun_az - self._look_az() + 180.0) % 360.0) - 180.0
            if abs(d) > 90:                              # вид «спереди» показывает полусферу в направлении взгляда
                visible = False
            else:
                self.demo_sun_x = cx + d / 90.0 * r
                self.demo_sun_y = cy - max(0.0, min(90.0, alt)) / 90.0 * r
        shadow_az = (sun_az + 180) % 360
        len_px = r if alt <= 0.5 else min(r, self.demo_stick_h / math.tan(math.radians(alt)))
        return sun_az, alt, shadow_az, len_px, visible

    def _look_az(self):
        return {"С": 0.0, "В": 90.0, "Ю": 180.0, "З": 270.0}.get(self._viz_dir.get(), 0.0)

    def _viz_redraw(self):
        if self._viz_view.get() == "сверху":
            self._viz_top()
        else:
            self._viz_front()
        self._demo_update()

    def _demo_sun_icon(self, cv, alt):
        sx, sy = self.demo_sun_x, self.demo_sun_y
        col = "#fbbf24" if alt > 0 else "#6b7280"
        sr = 14
        cv.create_oval(sx - sr, sy - sr, sx + sr, sy + sr, fill=col, outline="")
        for ang in range(0, 360, 45):
            a = math.radians(ang)
            cv.create_line(sx + sr * math.cos(a), sy + sr * math.sin(a),
                           sx + (sr + 8) * math.cos(a), sy + (sr + 8) * math.sin(a), fill=col, width=2)

    def _viz_top(self):
        cv = self.demo
        cv.delete("all")
        cx, cy, r = self.demo_cx, self.demo_cy, self.demo_r
        cv.create_oval(cx - r, cy - r, cx + r, cy + r, outline=C["line"], width=2)
        for name, ang in (("С", 0), ("В", 90), ("Ю", 180), ("З", 270)):
            a = math.radians(ang)
            cv.create_text(cx + (r + 20) * math.sin(a), cy - (r + 20) * math.cos(a),
                           text=name, fill=C["bad"] if name == "С" else C["mute"], font=T.font(13, "bold"))
        cv.create_oval(cx - 6, cy - 6, cx + 6, cy + 6, fill="#7c9bff", outline="")
        g = self._demo_geometry()
        if g is None:
            return
        sun_az, alt, shadow_az, len_px, _vis = g
        if alt > 0.5:
            sh = math.radians(shadow_az)
            sh_x, sh_y = cx + len_px * math.sin(sh), cy - len_px * math.cos(sh)
            cv.create_line(cx, cy, sh_x, sh_y, fill="#f97316", width=5)
            cv.create_oval(sh_x - 5, sh_y - 5, sh_x + 5, sh_y + 5, fill="#f97316", outline="")
        self._demo_sun_icon(cv, alt)

    def _viz_front(self):
        cv = self.demo
        cv.delete("all")
        cx, cy, r = self.demo_cx, self.demo_cy, self.demo_r
        cv.create_line(cx - r - 60, cy, cx + r + 60, cy, fill=C["line"], width=2)
        nm = {0: "С", 90: "В", 180: "Ю", 270: "З"}
        a0 = int(self._look_az())
        cv.create_text(cx - r - 40, cy + 20, text=nm[(a0 - 90) % 360], fill=C["mute"], font=T.font(13, "bold"))
        cv.create_text(cx, cy + 20, text=nm[a0], fill=C["accent"], font=T.font(13, "bold"))
        cv.create_text(cx + r + 40, cy + 20, text=nm[(a0 + 90) % 360], fill=C["mute"], font=T.font(13, "bold"))
        cv.create_text(cx, cy - r - 20, text="взгляд на " + nm[a0], fill=C["mute"], font=T.font(12))
        cv.create_arc(cx - r, cy - r, cx + r, cy + r, start=0, extent=180, style="arc", outline=C["line"], width=2)
        stick_top = cy - self.demo_stick_h
        cv.create_line(cx, cy, cx, stick_top, fill="#7c9bff", width=5)
        cv.create_oval(cx - 5, stick_top - 5, cx + 5, stick_top + 5, fill="#7c9bff", outline="")
        g = self._demo_geometry()
        if g is None:
            return
        sun_az, alt, shadow_az, len_px, visible = g
        if alt > 0.5:
            alt_capped = max(alt, 8.0)
            true_len = min(self.demo_stick_h / math.tan(math.radians(alt_capped)), self.demo_stick_h * 3.0)
            sh_rad = math.radians(shadow_az)
            sh_dx = true_len * math.sin(sh_rad)
            sh_dy = true_len * abs(math.cos(sh_rad)) * 0.55
            if math.cos(sh_rad) > 0.9:
                sh_x, sh_y = cx + sh_dx * 0.2, cy - abs(true_len) * 0.1
            else:
                sh_x, sh_y = cx + sh_dx, cy + sh_dy
            cv.create_line(cx, cy, sh_x, sh_y, fill="#f97316", width=5)
            cv.create_oval(sh_x - 5, sh_y - 5, sh_x + 5, sh_y + 5, fill="#f97316", outline="")
        if visible:
            self._demo_sun_icon(cv, alt)

    def _demo_update(self):
        g = self._demo_geometry()
        if g is None:
            miss = [n for n, k in (("широту", "lat"), ("долготу", "lon"), ("дату", "date"), ("время", "time"))
                    if not self.hv2[k].get().strip()]
            text = ("Солнца нет на схеме, потому что не заполнено: " + ", ".join(miss) + ". Впишите или нажмите «Взять точку и время из Analysis» "
                    "(точка берётся с вкладок Analysis и Street)." if miss else
                    "Схема не посчиталась: проверьте широту/долготу (числа), дату ГГГГ-ММ-ДД, время ЧЧ:ММ и пояс (+09:00 или Asia/Yakutsk).")
            col = C["warn"]
        else:
            sun_az, alt, shadow_az, len_px, visible = g
            ratio = len_px / self.demo_stick_h if self.demo_stick_h else 0
            state = "над горизонтом" if alt > 0.5 else "под горизонтом (ночь)"
            text = (f"Расчёт для этих точки, даты и времени. Солнце: азимут {sun_az:.0f}° ({heading.compass_name(sun_az)}), "
                    f"высота {alt:.1f}° ({state}).  Тень предмета: азимут {shadow_az:.0f}° "
                    f"({heading.compass_name(shadow_az)}), длина ≈ {ratio:.2f}× его высоты.")
            if not visible:
                text += "  На этом виде солнца не видно: оно за спиной. Смените «Смотрю на»."
            col = C["text"]
        try:
            self.demo_lbl.configure(text=text, text_color=col)
        except Exception:  # noqa: BLE001
            pass

    # =========================================================
    #  Ползунок времени
    # =========================================================
    def _on_time_slider(self, value):
        if self._time_lock:
            return
        try:
            minutes = int(float(value))
        except (TypeError, ValueError):
            return
        hh, mm = divmod(minutes, 60)
        time_str = f"{hh:02d}:{mm:02d}"
        self._time_lock = True
        try:
            self.v["time"].set(time_str)
        finally:
            self._time_lock = False
        st = self.app.sess
        pt = (st or {}).get("point")
        if not pt:
            self.time_lbl.configure(
                text=f"{time_str}  ·  точка не выбрана — выберите её на «Analysis» или «Street».",
                text_color=C["mute"])
            if hasattr(self, "hcv"):
                self._draw_compass(None, None)
            return
        try:
            when = self._when()
            az, alt = sun.position(when, pt["lat"], pt["lon"])
        except Exception as e:  # noqa: BLE001
            self.time_lbl.configure(text=f"{time_str}  ·  {e}", text_color=C["warn"])
            return
        shadow_az = (az + 180) % 360
        if hasattr(self, "hcv"):
            self._draw_compass(az, None, shadow_az=shadow_az)
        if alt <= 0:
            self.time_lbl.configure(
                text=f"{time_str}  ·  солнце за горизонтом (высота {alt:.1f}°)",
                text_color=C["mute"])
            return
        text = f"{time_str}  ·  солнце: азимут {az:.0f}°, высота {alt:.1f}°  ·  тень падает на {shadow_az:.0f}°"
        h = _num(self.v["h"].get())
        if h and h > 0:
            ratio = 1 / math.tan(math.radians(max(alt, 0.5)))
            text += f"  ·  тень ≈ {ratio:.2f}× высоты предмета"
        try:
            bear = _num(self.v["bear"].get())
            if bear is not None:
                d = abs((shadow_az - bear + 180) % 360 - 180)
                mark = "✓" if d <= 20 else "≈" if d <= 40 else "✗"
                col = C["ok"] if d <= 20 else C["warn"] if d <= 40 else C["bad"]
                text += f"  ·  на фото тень на {bear:.0f}°  {mark} (расхождение {d:.0f}°)"
                self.time_lbl.configure(text=text, text_color=col)
                return
        except ValueError:
            pass
        self.time_lbl.configure(text=text, text_color=C["mute"])

    def _sync_slider_from_field(self):
        if self._time_lock:
            return
        try:
            hh, mm = self.v["time"].get().strip().split(":")
            minutes = int(hh) * 60 + int(mm)
            if 0 <= minutes <= 1439:
                self._time_lock = True
                try:
                    self.time_slider.set(minutes)
                finally:
                    self._time_lock = False
                self._on_time_slider(minutes)
        except (ValueError, AttributeError):
            pass

    # =========================================================
    #  Точность поиска
    # =========================================================
    _SR_PRESETS = {
        "Быстро": ("6°", "10 мин"),
        "Середина": ("5°", "5 мин"),
        "Снайпер": ("4°", "2 мин"),
    }

    def _sr_grid_step(self):
        try:
            g = int(self.sr_grid.get().replace("°", "").strip())
        except (ValueError, AttributeError):
            g = 6
        try:
            s = int(self.sr_step.get().replace("мин", "").strip())
        except (ValueError, AttributeError):
            s = 10
        return g, s

    def _sr_update_estimate(self):
        try:
            grid, step = self._sr_grid_step()
        except Exception:  # noqa: BLE001
            return
        n_lat = int(160 / grid) + 1
        n_lon = int(360 / grid) + 1
        n_t = (24 * 60) // max(step, 1)
        total = n_lat * n_lon * n_t
        est_sec = total / 8000.0
        if est_sec < 90:
            time_txt = f"~{int(est_sec)} сек"
        else:
            time_txt = f"~{est_sec / 60:.1f} мин"
        mode = ""
        for name, (g, s) in self._SR_PRESETS.items():
            if g == f"{grid}°" and s == f"{step} мин":
                mode = name
                break
        if not mode:
            mode = "Своё"
        total_str = f"{total:,}".replace(",", " ")
        try:
            self.sr_est_lbl.configure(
                text=f"Режим: {mode}. Шаг {grid}°, время {step} мин → {total_str} расчётов, {time_txt}.")
        except Exception:  # noqa: BLE001
            pass

    # =========================================================
    def reset(self):
        for k in ("date", "time", "tz", "h", "l", "bear"):
            self.v[k].set("")
        self.v["tel"].set(str(self.app.cfg.get("tol_el", 6)))
        self.v["taz"].set(str(self.app.cfg.get("tol_az", 25)))
        self.tz_auto = True
        self._for = None
        if getattr(self, "mp_pick", None) is not None:      # новое фото: своё фото режима «По Mapillary» не нужно
            self.mp_pick.path = None
            self._mp_for = None
        try:
            self._time_lock = True
            self.time_slider.set(720)
            self.time_lbl.configure(text="12:00", text_color=C["mute"])
        finally:
            self._time_lock = False
        for k in ("lat", "lon", "date", "time", "tz", "f35"):
            self.hv2[k].set("")
        self._h_photo = None
        try:
            self.h_drop_lbl.configure(
                text="Перетащите фото сюда или кликните — если в Analysis фото нет",
                text_color=C["mute"])
        except Exception:  # noqa: BLE001
            pass
        self.err.configure(text="")
        self.herr.configure(text="")
        if hasattr(self, "hcv"):
            self._draw_compass(None, None)
        self._chart = None
        if self._rc_visible:
            self.rc.pack_forget()
            self._rc_visible = False
        if self._reject_shown:
            self.reject_btn.pack_forget()
            self._reject_shown = False
        try:
            self.sr_drop_lbl.configure(
                text="Перетащите фото сюда — дата и азимут подтянутся из EXIF",
                text_color=C["mute"])
        except Exception:  # noqa: BLE001
            pass
        try:
            for w in self.sr_results.winfo_children():
                w.destroy()
            self.sr_status.configure(text="")
            self.sr_country_var.set("Авто")
            self.sr_country_iso = ""
            self.sr_country_btn.configure(text="Страна: Авто")
            self.sr_city_var.set("—")
            self.sr_city_name = ""
            self.sr_city_btn.configure(text="Город: —")
            self._sr_shadow_h = None
            self._sr_shadow_l = None
            self.srv["date"].set("")
            self.srv["bear"].set("")
            self.srv["tz"].set("")
            self.srv["sun_alt"].set("")
            if hasattr(self, "sr_shadow_lbl"):
                self.sr_shadow_lbl.configure(text="")
            self._last_sr = None
            self.sr_go.configure(state="normal")
        except Exception:  # noqa: BLE001
            pass
        self._update_city_btn()
        self._sr_autofill()
        self._h_fill_from_session()

    # =========================================================
    #  Блок 1
    # =========================================================
    def _prefill(self, st):
        ex = st.get("exif") or {}
        taken = ex.get("taken")
        if taken:
            d, t = taken["local"].split("T")
            self.v["date"].set(d)
            self.v["time"].set(t[:5])
        else:
            self.v["date"].set(date.today().isoformat())
            self.v["time"].set("12:00")
        self.tz_auto = True
        self._auto_tz(st)

    def _auto_tz(self, st):
        pt = st.get("point")
        taken = (st.get("exif") or {}).get("taken") or {}
        gaz = self.app.gaz
        if pt and gaz:
            self.v["tz"].set(gaz.timezone_at(pt["lat"], pt["lon"]))
        elif taken.get("offset"):
            self.v["tz"].set(taken["offset"])
        elif not self._tz_text(self.v["tz"]):
            self.v["tz"].set("UTC")

    def _measure(self):
        st = self.app.sess
        if not st or not st.get("file") or not __import__("os").path.exists(st["file"]):
            self.err.configure(text="Сначала загрузите фото (файл должен быть на месте).")
            return
        from .shadow_tool import ShadowTool

        def done(h_px, l_px):
            self.v["h"].set(f"{h_px:.0f}")
            self.v["l"].set(f"{l_px:.0f}")
            self.err.configure(text="")
            self.app.toast(f"Подставлено: высота {h_px:.0f}, тень {l_px:.0f} px")

        ShadowTool(self.app, st["file"], done)

    def ensure_prefill(self):
        st = self.app.sess
        if st and st.get("point") and self._for != st["id"]:
            self._for = st["id"]
            self._prefill(st)

    def _refill(self):
        if self.app.sess:
            self._prefill(self.app.sess)

    def _when(self):
        return sun.make_local(self.v["date"].get(), self.v["time"].get(), self._tz_text(self.v["tz"]))

    def _sun_meta_text(self):
        st = self.app.sess or {}
        pt = st.get("point")
        day = self.v["date"].get().strip() or date.today().isoformat()
        clock = self.v["time"].get().strip() or datetime.now().strftime("%H:%M")
        tz = self._tz_text(self.v["tz"]) or "—"
        if pt:
            label = str(pt.get("label") or "").strip()
            where = f"{pt['lat']:.6f}, {pt['lon']:.6f}"
            if label:
                where = f"{label} · {where}"
        else:
            where = "точка не выбрана"
        ex = st.get("exif") or {}
        source = "EXIF" if (ex.get("taken") or ex.get("gps")) else "вручную"
        return f"Данные: {day} {clock} ({tz}) · {where} · {source}"

    def _update_sun_meta(self):
        if hasattr(self, "sun_meta"):
            self.sun_meta.configure(text=self._sun_meta_text())

    def _open_sunpath(self):
        st = self.app.sess or {}
        pt = st.get("point")
        if pt:
            day = self.v["date"].get().strip()
            clock = self.v["time"].get().strip()
            text = f"{day} {clock} {self._tz_text(self.v['tz'])} {pt['lat']:.6f}, {pt['lon']:.6f}"
            try:
                self.clipboard_clear()
                self.clipboard_append(text)
                self.update_idletasks()
                note = "Данные скопированы — вставь их в Sunpath."
            except Exception:
                note = "Открываю Sunpath. Данные: " + text
        else:
            note = "Sunpath открыт без данных: точка не выбрана."
        T.open_url("https://andrewmarsh.com/apps/staging/sunpath3d.html")
        self.app.toast(note, 6000)

    def _open_streets(self):
        from . import sun3d_server
        st = self.app.sess or {}
        pt = st.get("point") or {}
        lat, lon = pt.get("lat"), pt.get("lon")
        label = str(pt.get("label") or "")
        if lat is None or lon is None:
            self.app.toast("Точка не выбрана — открываю 3D-карту, выберите место в ней", 5000)
            lat = lon = None
            label = ""
        self.err.configure(text="")
        day = self.v["date"].get().strip() or date.today().isoformat()
        clock = self.v["time"].get().strip() or datetime.now().strftime("%H:%M")
        try:
            when = self._when()
            epoch = int(when.timestamp() * 1000)
        except Exception:
            epoch = 0
        ok = sun3d_server.open_streets(lat, lon, label,
                                       date=day, time=clock, epoch=epoch)
        if not ok:
            self.app.toast("3D-карта не установлена — запустите установщик с галочкой «3D-карта Streets GL»", 6000)

    def _open_site(self):
        st = self.app.sess
        if not st or not st.get("point"):
            self.err.configure(text="Сначала выберите точку.")
            return
        try:
            when = self._when()
        except ValueError as e:
            self.err.configure(text=str(e))
            return
        self.err.configure(text="")
        pt = st["point"]
        T.open_url(osm.suncalc_url(pt["lat"], pt["lon"], when))

    def _check(self):
        st = self.app.sess
        if not st or not st.get("point"):
            self.err.configure(text="Сначала получите точку.")
            return
        if self.app.busy:
            self.err.configure(text="Дождитесь окончания анализа.")
            return
        if self.tz_auto and self._for == st["id"]:
            self._auto_tz(st)
        try:
            when = self._when()
            h, l, bear = _num(self.v["h"].get()), _num(self.v["l"].get()), _num(self.v["bear"].get())
            if (h is None) != (l is None):
                raise ValueError("Укажите и высоту предмета, и длину тени — или оставьте оба поля пустыми.")
            if h is not None and h <= 0:
                raise ValueError("Высота предмета должна быть больше нуля.")
            tel, taz = _num(self.v["tel"].get()) or 6.0, _num(self.v["taz"].get()) or 25.0
            pt = st["point"]
            res = sun.check(pt["lat"], pt["lon"], when, (l / h) if h else None, bear, tel, taz)
        except ValueError as e:
            self.err.configure(text=str(e))
            self.app.log.warning("SunCalc: неверный ввод — %s", e)
            return
        self.err.configure(text="")
        res.update(tz=self._tz_text(self.v["tz"]), tol_el=tel, tol_az=taz)
        self.app.record_sun(res)

    # =========================================================
    #  Блок 2
    # =========================================================
    def _auto_analyze(self, path):
        """Сначала погода, потом местность — последовательно, без запуска вкладок.

        Вкладки «Погода» и «Местность» при этом не трогаем: результаты кладём
        в данные фото для «Графа связей», а страницы остаются как были.
        """
        self._auto_gen = getattr(self, "_auto_gen", 0) + 1
        gen = self._auto_gen
        self._auto_path = path
        self._auto_terrain = None
        self.h_drop_lbl.configure(text=f"{Path(path).name} — считаю погоду…", text_color=C["mute"])
        threading.Thread(target=self._auto_work, args=(path, gen), daemon=True,
                         name="sun-auto").start()

    def _auto_work(self, path, gen):
        from core import netcfg, terrain as terrain_mod, weather_photo

        def say(msg, frac=None):
            if gen == self._auto_gen:
                self.app.events.put(("call", lambda: self.h_drop_lbl.configure(
                    text=msg, text_color=C["mute"])))

        # 1) погода; если не хватило CPU — повтор с меньшим числом потоков
        weather = None
        for attempt in (1, 2):
            try:
                weather = weather_photo.analyze(path, cfg=self.app.cfg, progress=say)
                break
            except Exception:  # noqa: BLE001
                self.app.log.exception("авто-погода (попытка %s)", attempt)
                if attempt == 2:
                    break
                try:
                    import os
                    import torch
                    torch.set_num_threads(max(1, (os.cpu_count() or 4) // 3))
                except Exception:  # noqa: BLE001
                    pass
                say("Погода: мало CPU, пробую ещё раз…")
        if gen != self._auto_gen:
            return
        if weather:
            self.app.remember_photo(path, weather=weather)

        # 2) местность — только после погоды
        say("Считаю местность…")
        verdict = None
        try:
            rel = terrain_mod.classify_relief(path, netcfg.model_dir(self.app.cfg))
            verdict = terrain_mod.verdict(rel)
        except Exception:  # noqa: BLE001
            self.app.log.exception("авто-местность")
        if gen != self._auto_gen:
            return
        if verdict:
            self.app.remember_photo(path, terrain=verdict)
            self._auto_terrain = verdict
        self.app.events.put(("call", lambda: self._auto_done(path, weather, verdict)))

    def _auto_done(self, path, weather, verdict):
        done = []
        if weather:
            done.append("погода")
        if verdict:
            done.append("местность")
        tail = ("готово: " + ", ".join(done)) if done else "погода/местность не посчитались"
        self.h_drop_lbl.configure(text=f"{Path(path).name} — {tail}", text_color=C["mute"])
        self._sr_terrain_status()
        try:
            if self.app.current == "notebook":
                self.app.pages["notebook"].render()
        except Exception:  # noqa: BLE001
            pass

    def _h_pick_file(self):
        p = filedialog.askopenfilename(
            title="Выберите фото для блока «Куда смотрела камера»",
            filetypes=[("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff"), ("Все файлы", "*.*")])
        if p:
            self._h_pick_from_path(p)

    def _h_fill_from_session(self):
        st = self.app.sess
        if not st:
            self._h_fill_defaults()
            return
        pt = st.get("point")
        if pt:
            if not self.hv2["lat"].get().strip():
                self.hv2["lat"].set(f"{pt['lat']:.6f}")
            if not self.hv2["lon"].get().strip():
                self.hv2["lon"].set(f"{pt['lon']:.6f}")
        ex = st.get("exif") or {}
        taken = ex.get("taken") or {}
        if taken.get("local"):
            d, t = taken["local"].split("T")
            if not self.hv2["date"].get().strip():
                self.hv2["date"].set(d)
            if not self.hv2["time"].get().strip():
                self.hv2["time"].set(t[:5])
        if not self._tz_text(self.hv2["tz"]):
            if taken.get("offset"):
                self.hv2["tz"].set(taken["offset"])
            elif pt and self.app.gaz:
                try:
                    self.hv2["tz"].set(self.app.gaz.timezone_at(pt["lat"], pt["lon"]))
                except Exception:  # noqa: BLE001
                    pass
        if not self.hv2["f35"].get().strip():
            v = heading.parse_focal35(((ex.get("raw") or {})))
            if v:
                self.hv2["f35"].set(f"{v:g}")
        self._h_fill_defaults()

    def _h_fill_defaults(self):
        if not self.hv2["date"].get().strip():
            self.hv2["date"].set(date.today().isoformat())
        if not self.hv2["time"].get().strip():
            self.hv2["time"].set("12:00")
        if not self._tz_text(self.hv2["tz"]):
            off = datetime.now().astimezone().utcoffset()
            if off is not None:
                total = int(off.total_seconds())
                sign = "+" if total >= 0 else "-"
                total = abs(total)
                hh, mm = divmod(total // 60, 60)
                self.hv2["tz"].set(f"{sign}{hh:02d}:{mm:02d}")

    # ---------- режим «По Mapillary» ----------
    def _build_mp_view(self, parent):
        v = ctk.CTkFrame(parent, fg_color="transparent")
        self.mp_view = v
        self._mp_sel = None
        self._mp_imgs = []
        self._mp_busy = False
        self.mp_info = T.muted(v, "", 12, wraplength=760, justify="left")
        self.mp_info.pack(anchor="w", padx=18, pady=(0, 6))
        self.mp_pick = PhotoPick(v, self.app, self._mp_render)
        self.mp_pick.pack(fill="x", padx=18, pady=(0, 6))
        v.paste_handler = self.mp_pick.paste_image
        cr = ctk.CTkFrame(v, fg_color="transparent")
        cr.pack(fill="x", padx=18, pady=(0, 6))
        self.mp_lat, self.mp_lon, self._mp_for = ctk.StringVar(), ctk.StringVar(), None
        for txt, var in (("Широта", self.mp_lat), ("Долгота", self.mp_lon)):
            col = ctk.CTkFrame(cr, fg_color="transparent")
            col.pack(side="left", padx=(0, 10))
            T.muted(col, txt, 11).pack(anchor="w")
            T.entry(col, 140, textvariable=var).pack(anchor="w")
        ar = ctk.CTkFrame(v, fg_color="transparent")
        ar.pack(fill="x", padx=18, pady=(0, 6))
        self.mp_run = T.button(ar, "Найти снимки Mapillary здесь", self._mp_search, "primary", width=240)
        self.mp_run.pack(side="left", padx=(0, 8))
        T.button(ar, "Открыть вкладку «Карта»", lambda: self.app.goto("map"), "ghost", width=210).pack(side="left")
        self.mp_status = T.muted(v, "", 12, wraplength=760)
        self.mp_status.pack(anchor="w", padx=18)
        self.mp_chips = ctk.CTkFrame(v, fg_color="transparent", height=0)
        self.mp_chips.pack(fill="x", padx=18, pady=(6, 4))
        body = ctk.CTkFrame(v, fg_color=C["card2"], corner_radius=2)
        body.pack(fill="x", padx=18, pady=(4, 14))
        self.mp_mine = ctk.CTkLabel(body, text="", width=250, height=190)
        self.mp_mine.grid(row=0, column=0, padx=10, pady=(10, 2))
        self.mp_theirs = ctk.CTkLabel(body, text="", width=250, height=190)
        self.mp_theirs.grid(row=0, column=1, padx=10, pady=(10, 2))
        self.mp_cv = tk.Canvas(body, width=200, height=200, bg=C["card2"], highlightthickness=0)
        self.mp_cv.grid(row=0, column=2, rowspan=2, padx=10, pady=10)
        T.muted(body, "Ваше фото", 11).grid(row=1, column=0)
        T.muted(body, "Снимок Mapillary", 11).grid(row=1, column=1)
        self.mp_text = T.muted(body, "", 12, wraplength=700, justify="left")
        self.mp_text.grid(row=2, column=0, columnspan=3, sticky="w", padx=12, pady=(4, 12))

    def _toggle_heading(self):
        if getattr(self, "_heading_shown", True):
            self.h_card.pack_forget()
            self._heading_shown = False
            self.h_btn.configure(text="Уточнить направление")
        else:
            self.h_card.pack(fill="x", padx=PAD, pady=(0, 12))
            self._heading_shown = True
            self.h_btn.configure(text="Скрыть направление")

    def _h_set_mode(self, mode=None):
        if self._h_mode.get() == "По Mapillary":
            self.h_manual.pack_forget()
            self.mp_view.pack(fill="x")
            self._mp_render()
        else:
            self.mp_view.pack_forget()
            self.h_manual.pack(fill="x")

    def _mp_items(self):
        st = self.app.sess
        src = self.app.extra_local if (self.mp_pick.override() or not st) else st
        return ((src or {}).get("mapillary") or {}).get("items") or []

    def _mp_search(self):
        if self._mp_busy or self.app.busy:
            return
        from .map_page import parse_latlon

        photo = self.mp_pick.override()
        try:
            at = parse_latlon(self.mp_lat.get(), self.mp_lon.get())
        except ValueError:
            at = None
        self._mp_busy = True
        self.mp_run.configure(state="disabled")
        self.mp_status.configure(text="Запрос…", text_color=C["mute"])
        cfg = self.app.cfg

        def prog(msg, _f=None):
            self.mp_status.configure(text=msg, text_color=C["mute"])

        def done(err):
            self._mp_busy = False
            self.mp_run.configure(state="normal")
            self.mp_status.configure(text=err or "", text_color=C["bad"])
            self._mp_sel = None
            self._mp_render()

        self.app.run_mapillary(cfg.get("mapillary_radius", 300), cfg.get("mapillary_limit", 80), prog, done,
                               photo=photo, at=at)

    def _mp_render(self):
        for w in self.mp_chips.winfo_children():
            w.destroy()
        self.mp_pick.refresh()
        st = self.app.sess or {}
        pt = st.get("point")
        key = (st.get("id"), pt and (pt["lat"], pt["lon"]))
        if pt and self._mp_for != key:                  # координаты подставляются из точки сессии (можно поменять руками)
            self._mp_for = key
            self.mp_lat.set(f"{pt['lat']:.6f}")
            self.mp_lon.set(f"{pt['lon']:.6f}")
        items = self._mp_items()
        if not items:
            self.mp_info.configure(text="Снимков Mapillary пока нет. Нужен токен (Настройки → Автоматизация), фото и "
                                        "точка (из Analysis или широта/долгота ниже); затем нажмите «Найти снимки Mapillary здесь».")
            self._mp_show(None)
            return
        self.mp_info.configure(text=f"Найдено снимков: {len(items)}. Выберите снимок — справа покажется, "
                                    "куда смотрела его камера. Если это то же место, ваше фото снято примерно с того же ракурса.")
        top = items[:6]
        if self._mp_sel is None or self._mp_sel >= len(top):
            self._mp_sel = 0
        for i, it in enumerate(top):
            c = it.get("compass")
            txt = f"{i + 1} · {it.get('verdict', '')}" + (f" · {c:.0f}° {heading.compass_name(c)}" if c is not None else "")
            T.button(self.mp_chips, txt, lambda k=i: self._mp_pick(k), "primary" if i == self._mp_sel else "ghost",
                     width=210, height=28).pack(side="left", padx=(0, 6), pady=2)
        self._mp_show(top[self._mp_sel])

    def _mp_pick(self, k):
        self._mp_sel = k
        self._mp_render()

    def _mp_show(self, it):
        from PIL import Image

        self._mp_imgs = []

        def thumb(lbl, path):
            img = None
            try:
                im = Image.open(path)
                im.thumbnail((250, 190))
                img = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
                self._mp_imgs.append(img)
            except Exception:  # noqa: BLE001
                pass
            lbl.configure(image=img, text="" if img else "нет изображения")

        thumb(self.mp_mine, self.mp_pick.effective()[0] or "")
        if not it:
            thumb(self.mp_theirs, "")
            self._draw_compass(None, None, cv=self.mp_cv, size=200)
            self.mp_text.configure(text="")
            return
        thumb(self.mp_theirs, it.get("file") or "")
        c = it.get("compass")
        self._draw_compass(c, None, cv=self.mp_cv, size=200)
        inl = it.get("inliers")
        lines = []
        if c is None:
            lines.append("У этого снимка Mapillary не указан курс камеры.")
        else:
            lines.append(f"Камера Mapillary смотрела на {heading.compass_name(c)} ({c:.0f}°).")
            if it.get("pano"):
                lines.append("Это панорама: курс относится к её началу, реальное направление взгляда любое.")
        lines.append(f"Схожесть {it.get('sim', 0) * 100:.0f}%"
                     + (f", общих точек {inl}" if inl is not None and inl >= 0 else "")
                     + f", {it.get('dist_m', 0)} м от точки. «Похожая улица» — это ещё не то же место: сверьте глазами.")
        lines.append("Направление вашей камеры равно курсу снимка только при почти одинаковом ракурсе; "
                     "для точного курса используйте режим «Солнце и тень».")
        self.mp_text.configure(text="\n".join(lines))

    def _draw_compass(self, az, fov, shadow_az=None, cv=None, size=170):
        if cv is None:
            if not hasattr(self, "hcv"):
                return
            cv = self.hcv
        cv.delete("all")
        cx = cy = size // 2
        r = int(size * 0.365)
        cv.create_oval(cx - r, cy - r, cx + r, cy + r, outline=C["line"], width=2)
        for name, ang in (("С", 0), ("В", 90), ("Ю", 180), ("З", 270)):
            a = math.radians(ang)
            cv.create_text(cx + (r + 14) * math.sin(a), cy - (r + 14) * math.cos(a), text=name,
                           fill=C["bad"] if name == "С" else C["mute"], font=T.font(12, "bold"))
        if az is None:
            return
        a = math.radians(az)
        cv.create_line(cx, cy, cx + r * math.sin(a), cy - r * math.cos(a),
                       fill=C["warn"], width=3, arrow="last")
        cv.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill=C["warn"], outline="")
        if shadow_az is not None:
            sa = math.radians(shadow_az)
            cv.create_line(cx, cy, cx + r * math.sin(sa), cy - r * math.cos(sa),
                           fill="#f97316", width=3, arrow="last")
            cv.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, fill="#f97316", outline="")

    def _prepare_chart(self, res):
        try:
            when = datetime.fromisoformat(res["when"])
            tz = sun.parse_tz(res["tz"])
            curve = sun.day_curve(res["lat"], res["lon"], when.date(), tz, 10)
        except Exception:  # noqa: BLE001
            self._chart = None
            return []
        el = res.get("observed_elevation")
        self._chart = {"curve": curve, "minute": when.hour * 60 + when.minute, "el": el, "tol": res.get("tol_el", 6.0)}
        return sun.matching_windows(curve, el, res.get("tol_el", 6.0)) if el is not None else []

    def _draw_chart(self):
        cv, d = self.cv, self._chart
        cv.delete("all")
        if not d:
            return
        w, h = max(cv.winfo_width(), 320), int(float(cv.cget("height")))
        left, right, top, bottom = 38, 12, 10, 24
        curve = d["curve"]
        ymax, ymin = max(30.0, max(a for _, a, _ in curve) + 8), -15.0

        def X(m):
            return left + (w - left - right) * m / 1440

        def Y(a):
            return top + (h - top - bottom) * (ymax - a) / (ymax - ymin)

        cv.create_rectangle(X(0), Y(0), X(1440), Y(ymin), fill="#10131a", outline="")
        if d["el"] is not None:
            cv.create_rectangle(X(0), Y(d["el"] + d["tol"]), X(1440), Y(max(d["el"] - d["tol"], ymin)),
                                fill="#212c4d", outline="")
            cv.create_text(X(1440) - 4, Y(d["el"] + d["tol"]) + 8, text="высота по вашей тени", fill=C["accent"],
                           anchor="e", font=T.font(10))
        for a in range(0, int(ymax) + 1, 30):
            cv.create_line(left, Y(a), w - right, Y(a), fill=C["line"], dash=(2, 4) if a else ())
            cv.create_text(left - 6, Y(a), text=f"{a}°", fill=C["mute"], anchor="e", font=T.font(10))
        for hr in range(0, 25, 3):
            cv.create_text(X(hr * 60), h - 10, text=f"{hr:02d}", fill=C["mute"], font=T.font(10))
        pts = [c for m, a, _ in curve for c in (X(m), Y(a))]
        cv.create_line(*pts, fill=C["accent"], width=2, smooth=True)
        mx = X(d["minute"])
        cv.create_line(mx, top, mx, h - bottom, fill=C["warn"], dash=(3, 3))
        alt = min(curve, key=lambda c: abs(c[0] - d["minute"]))[1]
        cv.create_oval(mx - 4, Y(alt) - 4, mx + 4, Y(alt) + 4, fill=C["warn"], outline="")

    # =========================================================
    #  Блок 3
    # =========================================================
    def _sr_autofill(self):
        if not self.srv["date"].get().strip():
            self.srv["date"].set(date.today().isoformat())
        self._update_sr_go()

    def _sr_manual_elevation(self):
        try:
            return _num(self.srv["sun_alt"].get())
        except ValueError:
            return None

    def _sr_measured_elevation(self):
        if (self._sr_shadow_h and self._sr_shadow_l
                and self._sr_shadow_h > 0 and self._sr_shadow_l > 0):
            ratio = self._sr_shadow_l / self._sr_shadow_h
            return math.degrees(math.atan(1 / ratio))
        return None

    def _sr_elevation(self):
        v = self._sr_manual_elevation()
        if v is not None:
            return v, "введено"
        v = self._sr_measured_elevation()
        if v is not None:
            return v, "измерено"
        return None, None

    def _tz_widget(self, parent, var, width=220, on_change=None):
        btn = T.button(parent, var.get() or "Не знаю", None, "ghost", width=width)

        def changed(*_):
            btn.configure(text=var.get() or "Не знаю")
        var.trace_add("write", changed)

        def pick():
            def done(v):
                var.set(v)
                if on_change:
                    on_change(v)
            self.app.show_overlay(
                DropdownOverlay, values=inputs.tz_values(), variable=var, command=done,
                title="Часовой пояс", subtitle="Можно UTC, +03:00 или Europe/Moscow.")
        btn.configure(command=pick)
        btn.pack(anchor="w")
        return btn

    def _pick_target_country(self):
        gaz = self.app.gaz
        if gaz is None:
            self.app.toast("Справочник стран ещё загружается")
            return
        labels = {"Авто": ""}
        for iso, name in sorted(gaz.countries.items(), key=lambda kv: kv[1]):
            labels[f"{name} ({iso})"] = iso

        def done(v):
            self.sr_country_var.set(v)
            self.sr_country_iso = labels.get(v, "")
            self.sr_country_btn.configure(text=f"Страна: {v}")
            self.sr_city_var.set("—")
            self.sr_city_name = ""
            self.sr_city_btn.configure(text="Город: —")
            self._update_city_btn()

        self.app.show_overlay(
            DropdownOverlay,
            values=list(labels.keys()),
            variable=self.sr_country_var,
            command=done,
            title="Целевая страна",
            subtitle="Если знаете — её регионы поднимутся наверх.",
        )

    def _pick_target_city(self):
        iso = self.sr_country_iso
        if not iso:
            self.app.toast("Сначала выберите страну")
            return
        gaz = self.app.gaz
        if gaz is None:
            self.app.toast("Справочник городов ещё загружается")
            return
        cities = gaz.cities.get(iso, [])[:500]
        values = ["—"] + [c["name"] for c in cities]

        def done(v):
            self.sr_city_var.set(v)
            self.sr_city_name = "" if v == "—" else v
            self.sr_city_btn.configure(text=f"Город: {v}")

        self.app.show_overlay(
            DropdownOverlay,
            values=values,
            variable=self.sr_city_var,
            command=done,
            title=f"Целевой город ({iso})",
            subtitle="Если знаете — регионы рядом с ним поднимутся наверх.",
        )

    def _update_city_btn(self):
        try:
            if self.sr_country_iso:
                self.sr_city_btn.configure(state="normal", fg_color=C["card2"], hover_color=C["line"],
                                           text_color=C["text"], border_width=1, border_color=C["line"])
            else:
                self.sr_city_btn.configure(state="disabled", fg_color=C["line"], hover_color=C["line"],
                                           text_color=C["mute"], border_width=0)
        except Exception:  # noqa: BLE001
            pass

    def _sr_pick_file(self):
        p = filedialog.askopenfilename(
            title="Выберите фото",
            filetypes=[("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff"), ("Все файлы", "*.*")])
        if p:
            self._sr_load_photo(p)

    def _sr_load_photo(self, path):
        try:
            self.app.note_photo(path)
        except Exception:  # noqa: BLE001
            pass
        try:
            res = exif.read(path)
        except Exception as e:  # noqa: BLE001
            self.app.log.exception("не удалось прочитать EXIF из %s", path)
            self.sr_drop_lbl.configure(text=f"Не удалось прочитать фото: {e}", text_color=C["bad"])
            return
        self._sr_photo = path
        taken = res.taken or {}
        if taken.get("local") and not self.srv["date"].get().strip():
            d, _t = taken["local"].split("T")
            self.srv["date"].set(d)
        self._sr_f35 = heading.parse_focal35(res.raw or {})
        self._sr_geom = None                           # измерение тени относится к прежнему фото
        self._sr_shadow_h = self._sr_shadow_l = None
        if self._sr_alt_auto:
            self.srv["sun_alt"].set("")
            self._sr_alt_auto = False
        if self._sr_az_auto:
            self.srv["bear"].set("")
            self._sr_az_auto = False
        self.sr_shadow_lbl.configure(text="")
        self.sr_az_lbl.configure(text="")
        # GPSImgDirection — куда смотрит КАМЕРА, а не азимут тени: раньше оно попадало в поле «Азимут тени» и искало не там
        self.sr_cam.set(f"{res.gps['direction']:.0f}" if res.gps and res.gps.get("direction") is not None else "")
        msg = f"Загружено: {Path(path).name}"
        self.sr_drop_lbl.configure(text=msg, text_color=C["mute"])
        self._sr_autofill()

    def _sr_photo_path(self):
        import os
        if self._sr_photo and os.path.exists(self._sr_photo):     # загруженное здесь важнее фото анализа
            return self._sr_photo
        st = self.app.sess
        if st and st.get("file") and os.path.exists(st["file"]):
            return st["file"]
        return None

    def _sr_measure_shadow(self):
        path = self._sr_photo_path()
        if not path:
            self.app.toast("Сначала загрузите фото")
            return
        from .shadow_tool import ShadowTool

        def on_geom(g):
            self._sr_geom = g
            if path != self._sr_photo and self._sr_f35 is None:
                try:
                    self._sr_f35 = heading.parse_focal35(exif.read(path).raw or {})
                except Exception:  # noqa: BLE001
                    pass

        def done(h_px, l_px):
            self._sr_shadow_h = h_px
            self._sr_shadow_l = l_px
            ratio = (l_px / h_px) if h_px > 0 else 0.0
            if ratio > 0:
                elev = math.degrees(math.atan(1 / ratio))
                self.srv["sun_alt"].set(f"{elev:.0f}")          # высота солнца подставляется сама
                self._sr_alt_auto = True
                txt = f"тень/высота = {ratio:.2f} → солнце ≈ {elev:.0f}° (подставлено в поле)"
                g = self._sr_geom
                if g and heading.is_foreshortened(g["base"], g["tip"]):
                    txt += ". Тень идёт к камере или от неё: перспектива укорачивает её, высота солнца завышена, лучше мерить тень поперёк кадра"
                self.sr_shadow_lbl.configure(text=txt, text_color=C["ok"] if "перспектива" not in txt else C["warn"])
            else:
                self.sr_shadow_lbl.configure(text="тень/высота = ?", text_color=C["warn"])
            self._sr_recalc_az(force=True)
            self._update_sr_go()
        ShadowTool(self.app, path, done, on_geom=on_geom)

    def _sr_recalc_az(self, force=False):
        """Азимут тени = направление камеры + угол тени относительно оси камеры (по двум точкам на земле).
        Подставляется в поле само; если там вручную введено своё значение, оно не затирается (кроме явного измерения)."""
        g = self._sr_geom
        lbl = getattr(self, "sr_az_lbl", None)
        if not g or lbl is None:
            return
        try:
            head = _num(self.sr_cam.get())
        except ValueError:
            head = None
        if head is None:
            if self._sr_az_auto:
                self.srv["bear"].set("")
                self._sr_az_auto = False
            lbl.configure(text="Азимут тени сам не посчитать: нужно знать, куда смотрела камера (в EXIF этого нет). "
                               "Впишите направление камеры выше или сразу азимут тени в поле.", text_color=C["warn"])
            self._update_sr_go()
            return
        r = heading.shadow_azimuth(g["base"], g["tip"], g["W"], g["H"], self._sr_f35 or 26.0, head % 360)
        if r is None:
            lbl.configure(text="Азимут тени не посчитан: основание или конец тени выше линии горизонта при допущении, что камера "
                               "смотрит горизонтально. Впишите азимут вручную.", text_color=C["warn"])
            return
        az, rel = r
        if force or self._sr_az_auto or not self.srv["bear"].get().strip():
            self.srv["bear"].set(f"{az:.0f}")
            self._sr_az_auto = True
        side = "правее" if rel > 0 else "левее"
        foc = "фокус из EXIF" if self._sr_f35 else "фокус не известен, взято 26 мм"
        lbl.configure(text=f"Азимут тени ≈ {az:.0f}° (камера {head:.0f}°, тень {abs(rel):.0f}° {side} оси камеры; {foc}). "
                           "Точность ±10–20°: считается в допущении, что камера смотрит горизонтально, при наклоне ошибка растёт.",
                      text_color=C["mute"])
        self._update_sr_go()

    def _sr_shadow_azimuth(self):
        try:
            bear = _num(self.srv["bear"].get())
            if bear is not None:
                return sun.norm(bear), "поле «Азимут тени»"
        except ValueError:
            pass
        return None, "не задано"

    def _update_sr_go(self):
        if self.app.busy:
            ready, reason = False, "Идёт анализ — дождитесь завершения."
        else:
            try:
                sh_az, _src = self._sr_shadow_azimuth()
            except Exception:  # noqa: BLE001
                sh_az = None
            elevation, elev_src = self._sr_elevation()
            if sh_az is None and elevation is None:
                ready, reason = False, ""
            else:
                try:
                    date_str = self.srv["date"].get().strip()
                    sun.parse_date(date_str)
                    parts = [f"дата {date_str}"]
                    if sh_az is not None:
                        parts.append(f"азимут тени {sh_az:.0f}°")
                    if elevation is not None:
                        parts.append(f"солнце ≈ {elevation:.0f}° ({elev_src})")
                    ready, reason = True, "  ·  ".join(parts) + "."
                except ValueError as e:
                    ready, reason = False, f"Укажите дату: {e}"
        try:
            if ready:
                self.sr_go.configure(state="normal", fg_color=C["accent"],
                                     hover_color=C["accent_h"], text_color="#0b0d12")
            else:
                self.sr_go.configure(state="disabled", fg_color=C["line"],
                                     hover_color=C["line"], text_color=C["mute"])
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sr_go_hint.configure(text=reason, text_color=C["mute"])
        except Exception:  # noqa: BLE001
            pass
        self._update_city_btn()
        self._sr_terrain_status()


    def _wait_terrain(self, tries):
        """Ждём авто-анализ местности и обновляем подпись, не блокируя интерфейс."""
        try:
            tp = self.app.pages.get("terrain")
            if tp is not None and tp.tr_verdict:
                self._sr_terrain_status()
                return
            if tries > 0:
                self.after(5000, lambda: self._wait_terrain(tries - 1))
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _tz_text(var):
        tz = var.get().strip()
        return "" if tz in ("Не знаю", "Авто", "—") else tz

    def _terrain_verdict(self):
        """Свой авто-вердикт (после вставки фото) или уверенный вердикт вкладки Terrain."""
        v = getattr(self, "_auto_terrain", None)
        if v and v.get("sure"):
            return v
        try:
            return self.app.pages["terrain"].get_relief_verdict()
        except Exception:  # noqa: BLE001
            return None

    _TERRAIN_PICK = {"Равнина": "flat", "Холмы": "hilly", "Горы": "mountains"}

    def _terrain_pick(self):
        """Выбранная местность как вердикт {'class', 'p', 'sure'} или None (выкл / «Авто» без уверенного ответа)."""
        mode = self.sr_terrain.get()
        if mode in self._TERRAIN_PICK:
            return {"class": self._TERRAIN_PICK[mode], "p": 1.0, "sure": True, "manual": True}
        if mode == "Авто":
            return self._terrain_verdict()
        return None

    def _sr_terrain_status(self):
        lbl = getattr(self, "sr_terrain_lbl", None)
        if lbl is None or not hasattr(self, "sr_terrain"):
            return
        mode, v = self.sr_terrain.get(), self._terrain_pick()
        warn = False
        if mode == "Выкл":
            txt = "регионы не сверяются с рельефом"
        elif mode == "Авто" and v:
            txt = f"по блоку Terrain: {terrain.RU[v['class']]} {v['p'] * 100:.0f}%"
        elif mode == "Авто":
            txt = ""
            warn = False
        else:
            txt = "убираются регионы, где такой местности нет"
        lbl.configure(text=txt, text_color=C["warn"] if warn else C["mute"])
        sl = getattr(self, "sr_strict_lbl", None)
        if sl is not None:
            strict = self.sr_strict.get() == "Строго"
            sl.configure(text=("остаются регионы, где преобладает выбранный рельеф; холмы почти не засчитываются как горы или равнина. "
                               "Города стоят в низинах, поэтому горный регион иногда выглядит холмистым: если сомневаетесь, ставьте «Мягко»"
                               if strict else
                               "холмы засчитываются и как горы, и как равнина: убираются только явно не подходящие регионы"),
                         text_color=C["mute"])

    def _sr_find(self):
        if self.app.busy:
            return self.sr_status.configure(text="Дождитесь окончания анализа.", text_color=C["warn"])
        sh_az, _src = self._sr_shadow_azimuth()
        elevation, elev_src = self._sr_elevation()
        if sh_az is None and elevation is None:
            return self.sr_status.configure(
                text="Отметьте тень/солнце на фото, впишите азимут или высоту солнца.",
                text_color=C["warn"])
        try:
            date_ = sun.parse_date(self.srv["date"].get().strip())
        except ValueError as e:
            return self.sr_status.configure(text=str(e), text_color=C["bad"])
        try:
            tol = float(self.sr_tol.get())
        except (ValueError, AttributeError):
            tol = 20.0
        prefer = self.sr_country_iso
        use_terrain = self.sr_terrain.get() != "Выкл"
        t_verdict = self._terrain_pick() if use_terrain else None
        tz_str = self._tz_text(self.srv["tz"]) or None
        grid_deg, step_min = self._sr_grid_step()
        self.sr_go.configure(state="disabled")
        for w in self.sr_results.winfo_children():
            w.destroy()
        self.sr_status.configure(text="Ищу регионы по солнцу…", text_color=C["mute"])

        strict = self.sr_strict.get() == "Строго"

        def work():
            try:
                gaz = self.app.get_gaz()
                res = sun_regions.find_by_sun_shape(
                    date_, elevation=elevation, shadow_az=sh_az,
                    tolerance=tol, gaz=gaz, tz_filter=tz_str,
                    grid_deg=float(grid_deg), step_min=int(step_min),
                    on_progress=lambda m, f=None: self.app.events.put(
                        ("call", lambda: self.sr_status.configure(text=m, text_color=C["mute"]))))
                terr = None
                if use_terrain:
                    n_before = len(res)
                    prog = lambda m, f=None: self.app.events.put(
                        ("call", lambda: self.sr_status.configure(text=m, text_color=C["mute"])))
                    res, _dropped, tnote = relief_atlas.filter_sun_regions(
                        res, gaz, t_verdict, datetime.combine(date_, dtime(12)), None, prog, strict)
                    terr = (tnote, n_before)
                self.app.events.put(("call", lambda: self._sr_show_inv(res, sh_az, elevation, date_, prefer, terr)))
            except sun_regions.SunRegionsError as err:
                msg = str(err)
                self.app.events.put(("call", lambda: self.sr_status.configure(text=msg, text_color=C["bad"])))
                self.app.events.put(("call", lambda: self.sr_go.configure(state="normal")))
            except Exception as err:  # noqa: BLE001
                self.app.log.exception("обратный поиск по солнцу: ошибка")
                msg = f"Ошибка: {err}"
                self.app.events.put(("call", lambda: self.sr_status.configure(text=msg, text_color=C["bad"])))
                self.app.events.put(("call", lambda: self.sr_go.configure(state="normal")))

        threading.Thread(target=work, daemon=True).start()

    def _sr_show_inv(self, res, sh_az, elevation, date_, prefer="", terr=None):
        self.sr_go.configure(state="normal")
        self._last_sr = (res, sh_az, elevation, date_, 0)
        parts = [f"дата {date_.isoformat()}"]
        if sh_az is not None:
            parts.append(f"азимут тени {sh_az:.0f}°")
        if elevation is not None:
            parts.append(f"солнце ≈ {elevation:.0f}°")
        if self._tz_text(self.srv["tz"]):
            parts.append(f"пояс {self.srv['tz'].get().strip()}")
        if not res:
            self.sr_status.configure(
                text="Ничего не подошло. Проверьте дату, азимут тени или высоту солнца.",
                text_color=C["warn"])
            return
        if prefer:
            p = prefer.strip().upper()
            res = [r for r in res if (r.get("iso") or "").upper() == p]
            if not res:
                self.sr_status.configure(
                    text="В выбранной стране регионов не найдено. Снимите фильтр «Страна».",
                    text_color=C["warn"])
                return
        head = f"Найдено регионов: {len(res)}. Время местное."
        self.sr_status.configure(text=head, text_color=C["text"])
        for i, r in enumerate(res, 1):
            card = ctk.CTkFrame(self.sr_results, fg_color=C["card2"], corner_radius=8)
            card.pack(fill="x", pady=2)
            card.grid_columnconfigure(1, weight=1)
            T.label(card, f"{i}. {r['region']}", 13, weight="bold").grid(
                row=0, column=0, sticky="w", padx=10, pady=(6, 0), columnspan=2)
            time_txt = f"около {r['local_time']} местного"
            if r.get("time_from") and r.get("time_to") and r["time_from"] != r["time_to"]:
                time_txt += f"  ({r['time_from']}–{r['time_to']})"
            T.label(card, time_txt, 12, C["accent"], weight="bold").grid(
                row=1, column=0, sticky="w", padx=10, pady=(2, 0), columnspan=2)
            extra = ""
            if r.get("sun_alt") is not None:
                extra += f"  ·  солнце {r['sun_alt']:.0f}°"
            if r.get("shadow_az") is not None:
                extra += f"  ·  тень {r['shadow_az']:.0f}°"
            T.muted(card, (extra.strip(" ·") or "подходит по солнцу"),
                    11, wraplength=640).grid(row=2, column=0, sticky="w", padx=10, pady=(0, 6), columnspan=2)
            T.button(card, "На карте", lambda x=r: T.open_url(osm.osm_url(x["lat"], x["lon"], 8)),
                     "ghost", width=90, height=26).grid(row=0, column=2, rowspan=3, padx=10)

    # =========================================================
    def render(self):
        st = self.app.sess
        pt = (st or {}).get("point")
        if not st or not pt:
            self.pt.configure(text="Нет точки.")
        else:
            self.pt.configure(text=f"{pt.get('label') or 'Точка'}   ·   {pt['lat']:.6f}, {pt['lon']:.6f}")
            if self._for != st["id"]:
                self._for = st["id"]
                self._prefill(st)
            elif self.tz_auto:
                self._auto_tz(st)
        res = (st or {}).get("sun")
        if not res:
            if self._rc_visible:
                self.rc.pack_forget()
                self._rc_visible = False
        else:
            if not self._rc_visible:
                self.rc.pack(fill="x", padx=PAD, pady=(0, 24))
                self._rc_visible = True
            label = {"ok": "СХОДИТСЯ", "warn": "СОМНИТЕЛЬНО", "fail": "НЕ СХОДИТСЯ", "none": "НЕТ ДАННЫХ"}[res["status"]]
            self.chip.configure(text=f"  {label}  ", fg_color=VERDICT_COLOR[res["status"]])
            self.head.configure(text=res["headline"])
            self.lines.configure(text="\n".join(res["lines"]))
            wins = self._prepare_chart(res)
            if wins:
                txt = ", ".join(f"{sun.fmt_min(a)}–{sun.fmt_min(b)}" for a, b in wins)
                self.wins.configure(text=f"Такая высота солнца в этой точке в этот день бывает: {txt}.")
            else:
                self.wins.configure(text="")
            self._draw_chart()
            want = res["status"] == "fail" and pt and pt.get("hyp") is not None
            if want and not self._reject_shown:
                self.reject_btn.pack(anchor="w", padx=18, pady=(0, 16))
                self._reject_shown = True
            elif not want and self._reject_shown:
                self.reject_btn.pack_forget()
                self._reject_shown = False
        self._h_fill_from_session()
        if self._h_mode.get() == "По Mapillary":
            self._mp_render()
        self._update_sr_go()
        try:
            self._on_time_slider(self.time_slider.get())
        except Exception:  # noqa: BLE001
            pass
        try:
            self._viz_redraw()
        except Exception:  # noqa: BLE001
            pass