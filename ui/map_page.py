"""Страница «Карта»: шаг 2 — найти конкретную улицу (OSM / Overpass / панорамы) и подтвердить точку."""
import datetime as _dt
import threading
import time
from pathlib import Path
from tkinter import filedialog
from urllib.parse import quote

import customtkinter as ctk

from core import city_search, convo, mapillary, ocr as ocr_mod, osm, regions, sun_scan, weather, webcams
from PIL import Image, ImageOps

from core.paths import CACHE_DIR
from . import inputs
from . import theme as T
from .image_viewer import ImageViewer
from .city_chip import CityChip
from .dropdown_overlay import DropdownOverlay, ListPickerOverlay
from .photo_pick import PhotoPick
from .theme import C, PAD


def parse_latlon(lat_s: str, lon_s: str):
    lat_s, lon_s = lat_s.strip().replace(";", ","), lon_s.strip()
    if not lon_s and "," in lat_s:
        lat_s, lon_s = (x.strip() for x in lat_s.split(",", 1))
    try:
        lat, lon = float(lat_s.replace(",", ".")), float(lon_s.replace(",", "."))
    except ValueError as e:
        raise ValueError("Координаты должны быть числами, например 40.4168 и -3.7038") from e
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Широта должна быть от −90 до 90, долгота — от −180 до 180")
    return lat, lon


class MapPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        b = self.body
        T.title(b, "Улица")

        # ---- точка ----
        c = T.card(b)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Текущая точка", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 8))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18)
        self.lat, self.lon, self.name = ctk.StringVar(), ctk.StringVar(), ctk.StringVar()
        for txt, var, w in (("Широта", self.lat, 140), ("Долгота", self.lon, 140), ("Название / улица", self.name, 280)):
            col = ctk.CTkFrame(row, fg_color="transparent")
            col.pack(side="left", padx=(0, 10))
            T.muted(col, txt, 11).pack(anchor="w")
            e = T.entry(col, w, textvariable=var)
            if txt == "Широта":
                inputs.coordinate(e, 90.0, 9)
            elif txt == "Долгота":
                inputs.coordinate(e, 180.0, 10)
            elif txt == "Название / улица":
                inputs.address(e)
            e.pack(anchor="w")
        self.err = T.label(c, "", 12, C["bad"], wraplength=760)
        self.err.pack(anchor="w", padx=18, pady=(6, 0))
        btns = ctk.CTkFrame(c, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=(8, 16))
        T.button(btns, "Подтвердить точку", self._confirm, "primary", width=170).pack(side="left", padx=(0, 10))

        # ---- ссылки ----
        lk = T.card(b)
        lk.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(lk, "Открыть место", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 8))
        g = ctk.CTkFrame(lk, fg_color="transparent")
        g.pack(fill="x", padx=18, pady=(0, 16))
        for col in range(3):
            g.grid_columnconfigure(col, weight=1)
        for i, (txt, fn) in enumerate([
            ("OpenStreetMap", lambda la, lo: osm.osm_url(la, lo)),
            ("Overpass Turbo", lambda la, lo: osm.overpass_turbo_url(self._query(la, lo), la, lo)),
            ("Google Street View", osm.streetview_url), ("Google Maps", osm.gmaps_url),
            ("Mapillary", osm.mapillary_url),
        ]):
            T.button(g, txt, lambda f=fn: self._open(f), width=150).grid(
                row=i // 3, column=i % 3, sticky="ew", padx=(0, 8), pady=2)

        # ---- встроенная карта ----
        mc = T.card(b)
        mc.pack(fill="x", padx=PAD, pady=(0, 12))
        mh = ctk.CTkFrame(mc, fg_color="transparent")
        mh.pack(fill="x", padx=18, pady=(14, 6))
        T.label(mh, "Карта", 14, weight="bold").pack(side="left")
        self.map_btn = T.button(mh, "Показать карту", self._show_map, width=150)
        self.map_btn.pack(side="right")
        self.map_note = T.muted(mc, "Щёлчок по карте подставляет координаты. Маркеры: красный — текущая точка, синий — "
                                    "гипотезы нейросети, жёлтый — надписи с фото в OSM, зелёный — снимки Mapillary.",
                                11, wraplength=780)
        self.map_note.pack(anchor="w", padx=18, pady=(0, 10))
        self.map_box = ctk.CTkFrame(mc, fg_color="transparent")
        self.map = None
        # колесо мыши над картой масштабирует карту, а не прокручивает страницу
        orig = self.sf._check_if_valid_scroll
        self.sf._check_if_valid_scroll = lambda w: False if self._in_map(w) else orig(w)

        # ---- Mapillary ----
        self.mp_card = T.card(b)
        self.mp_card.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(self.mp_card, "Камеры и снимки", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        T.muted(self.mp_card, "Одно фото → похожие снимки Mapillary и публичные камеры рядом.", 12, wraplength=780).pack(anchor="w", padx=18, pady=(0, 8))
        self.mp_pick = PhotoPick(self.mp_card, self.app, self.render)
        self.mp_pick.pack(fill="x", padx=18, pady=(0, 8))
        self.mp_card.paste_handler = self.mp_pick.paste_image
        self.media_btn = T.button(self.mp_card, "Найти камеры и снимки", self._run_media,
                                  "primary", width=240)
        self.media_btn.pack(anchor="w", padx=18, pady=(0, 8))
        self.city_chips = []
        chip = CityChip(self.mp_card, self.app)
        chip.pack(anchor="w", padx=18, pady=(0, 8))
        self.city_chips.append(chip)
        mr = ctk.CTkFrame(self.mp_card, fg_color="transparent")
        mr.pack(fill="x", padx=18)
        col = ctk.CTkFrame(mr, fg_color="transparent")
        col.pack(side="left", padx=(0, 16))
        self.mp_rl = T.muted(col, "", 11)
        self.mp_rl.pack(anchor="w")
        self.mp_r = T.slider(col, 50, 1500, 29, lambda v: self.mp_rl.configure(text=f"Радиус: {int(v)} м"), 190)
        self.mp_r.set(self.app.cfg.get("mapillary_radius", 300))
        self.mp_r.pack(pady=4)
        self.mp_rl.configure(text=f"Радиус: {int(self.mp_r.get())} м")
        col = ctk.CTkFrame(mr, fg_color="transparent")
        col.pack(side="left", padx=(0, 16))
        self.mp_nl = T.muted(col, "", 11)
        self.mp_nl.pack(anchor="w")
        self.mp_n = T.slider(col, 20, 100, 16, lambda v: self.mp_nl.configure(text=f"Снимков: {int(v)}"), 190)
        self.mp_n.set(min(100, self.app.cfg.get("mapillary_limit", 40)))
        self.mp_n.pack(pady=4)
        self.mp_nl.configure(text=f"Снимков: {int(self.mp_n.get())}")
        self.mp_btn = T.button(mr, "Искать", self._run_mp, "primary", width=110)
        self.mp_btn.pack(side="left", anchor="s", pady=4)
        self.mp_prog = T.progress(self.mp_card, 420)
        self.mp_prog.set(0)
        self.mp_status = T.muted(self.mp_card, "", 12, wraplength=780)
        self.mp_status.pack(anchor="w", padx=18, pady=(6, 0))
        self.mp_list = ctk.CTkFrame(self.mp_card, fg_color="transparent", height=0)
        self.mp_list.pack(fill="x", padx=18, pady=(4, 14))
        self._mp_imgs = []

        # ---- публичные камеры ----
        self.cam_card = T.card(b)
        self.cam_card.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(self.cam_card, "Публичные камеры рядом", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        T.muted(self.cam_card, "Используется фото из блока «Камеры и снимки».", 11, wraplength=780).pack(anchor="w", padx=18, pady=(0, 8))
        self.cam_pick = self.mp_pick
        cr = ctk.CTkFrame(self.cam_card, fg_color="transparent")
        cr.pack(fill="x", padx=18)
        col = ctk.CTkFrame(cr, fg_color="transparent")
        col.pack(side="left", padx=(0, 12))
        self.cam_rl = T.muted(col, "", 11)
        self.cam_rl.pack(anchor="w")
        self.cam_r = T.slider(col, 1, 30, 29, lambda v: self.cam_rl.configure(text=f"Радиус: {int(v)} км"), 190)
        self.cam_r.set(self.app.cfg.get("cam_radius_km", 5))
        self.cam_r.pack(pady=4)
        self.cam_rl.configure(text=f"Радиус: {int(self.cam_r.get())} км")
        self.cam_btn = T.button(cr, "Искать камеры", self._run_cams, "primary", width=150)
        self.cam_btn.pack(side="left", anchor="s", pady=4)
        self.cam_prog = T.progress(self.cam_card, 420)
        self.cam_prog.set(0)
        self.cam_status = T.muted(self.cam_card, "", 12, wraplength=780)
        self.cam_status.pack(anchor="w", padx=18, pady=(6, 0))
        self.cam_list = ctk.CTkFrame(self.cam_card, fg_color="transparent", height=0)
        self.cam_list.pack(fill="x", padx=18, pady=(4, 14))
        self._cam_imgs = []

        # ---- Сравнить с найденными фото (ручной режим) ----
        self.ws_card = T.card(b)
        self.ws_card.pack(fill="x", padx=PAD, pady=(0, 12))
        self.ws_card.paste_handler = self.paste_from_clipboard      # Ctrl+V с мышью над этим блоком — фото для поиска
        self.ws_card.drop_handler = self._ws_drop_file               # файл, брошенный на блок, — фото для поиска
        T.label(self.ws_card, "Поиск по фото (как Google Lens)", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))

        # окошко с фото для поиска — как на вкладке Plants
        self.ws_drop = ctk.CTkFrame(self.ws_card, height=210, fg_color=C["card2"], corner_radius=2,
                                    border_width=2, border_color=C["line"])
        self.ws_drop.pack(fill="x", padx=18, pady=(0, 4))
        self.ws_drop.pack_propagate(False)
        self.ws_inner = ctk.CTkFrame(self.ws_drop, fg_color="transparent")
        self.ws_inner.place(relx=0.5, rely=0.5, anchor="center")
        self.ws_prev = ctk.CTkLabel(self.ws_inner, text="", fg_color="transparent")
        self.ws_title = T.label(self.ws_inner, "Перетащите изображение сюда", 15, weight="bold", anchor="center")
        self.ws_title.pack()
        self.ws_hint = T.muted(self.ws_inner, "", 12, anchor="center", justify="center")
        self.ws_hint.pack(pady=(4, 0))
        for w in (self.ws_drop, self.ws_inner, self.ws_prev, self.ws_title, self.ws_hint):
            w.bind("<ButtonPress-1>", self._ws_press)
            w.bind("<ButtonRelease-1>", self._ws_release)
            w.bind("<Double-Button-1>", self._ws_double)
            try:
                w.configure(cursor="hand2")
            except Exception:  # noqa: BLE001
                pass
        self._ws_click_timer = None
        self._ws_press_pos = None
        src_row = ctk.CTkFrame(self.ws_card, fg_color="transparent")
        src_row.pack(fill="x", padx=18, pady=(0, 8))
        self.ws_src = T.muted(src_row, "", 11)
        self.ws_src.pack(side="left")
        self.ws_reset_btn = T.button(src_row, "Сбросить на Analysis", self._ws_reset_photo, "quiet", width=170, height=24)

        eng_row = ctk.CTkFrame(self.ws_card, fg_color="transparent")
        eng_row.pack(fill="x", padx=18, pady=(0, 8))
        T.muted(eng_row, "Где искать:", 12).pack(side="left", padx=(0, 10))
        self.ws_eng_btns = {}
        for key, title in self.ENGINES:
            btn = ctk.CTkButton(eng_row, text=title, width=118, height=30, corner_radius=8, font=T.font(13),
                                command=lambda k=key: self._toggle_engine(k))
            btn.pack(side="left", padx=(0, 6))
            self.ws_eng_btns[key] = btn
        self._paint_engines()

        # ---- область и город (по умолчанию None) ----
        self._region_codes = {"Нет (None)": None}
        self._region_codes.update({n: c for c, n in sorted(regions.RU_REGIONS.items(), key=lambda kv: kv[1])})
        pl1 = ctk.CTkFrame(self.ws_card, fg_color="transparent")
        pl1.pack(fill="x", padx=18, pady=(0, 6))
        self._ws_pl1, self._region_panel = pl1, None
        T.muted(pl1, "Область и город:", 12).pack(side="left", padx=(0, 10))
        self.ws_region = ctk.StringVar(value="Нет (None)")
        self.ws_region_btn = T.button(pl1, "Нет (None)", self._pick_region, "ghost", width=230)
        self.ws_region_btn.pack(side="left", padx=(0, 8))
        self.ws_city = ctk.StringVar(value="")
        self._auto_vals, self._auto_job = {}, None
        self.ws_city.trace_add("write", lambda *_: self._place_changed())
        city_entry = T.entry(pl1, 190, textvariable=self.ws_city, placeholder_text="Город: None")
        inputs.name(city_entry)
        city_entry.pack(side="left", padx=(0, 8))
        self.ws_multi = ctk.CTkFrame(pl1, fg_color="transparent")       # нужно только для области: для одного города прячем
        self.ws_multi.pack(side="left")
        self.ws_small = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(self.ws_multi, text="и сёла", variable=self.ws_small, font=T.font(12), width=70).pack(
            side="left", padx=(0, 8))
        T.muted(self.ws_multi, "городов:", 12).pack(side="left", padx=(4, 4))
        self.ws_max = ctk.StringVar(value="25")
        T.option_menu(self.ws_multi, ["10", "25", "50", "100", "300"], self.ws_max, None, 80).pack(side="left", padx=(0, 8))
        T.muted(self.ws_multi, "фото на город:", 12).pack(side="left", padx=(4, 4))
        self.ws_per_city = ctk.StringVar(value="30")
        T.option_menu(self.ws_multi, ["10", "30", "60"], self.ws_per_city, None, 80).pack(side="left")
        self.ws_conv = ctk.CTkFrame(self.ws_card, fg_color="transparent")
        pl2 = self.ws_conv
        T.muted(pl2, "Сузить города (только для этого поиска):", 12).pack(side="left", padx=(0, 10))
        # свои переменные: вкладку Analysis и поиск по фото эти условия не затрагивают
        self.ws_conv_date = ctk.StringVar(value=_dt.date.today().isoformat())
        self.ws_conv_tz = ctk.StringVar(value="Не знаю")
        self.ws_conv_temp = ctk.StringVar(value="Не знаю")
        self.ws_conv_weather = ctk.StringVar(value="Не знаю")
        T.muted(pl2, "дата", 11).pack(side="left", padx=(0, 4))
        inputs.date_mask(self.ws_conv_date)
        T.entry(pl2, 110, textvariable=self.ws_conv_date, validate="key",
                validatecommand=(self.register(lambda s: len(s) <= 10 and all(ch.isdigit() or ch == "-" for ch in s)), "%P")
                ).pack(side="left", padx=(0, 8))      # только цифры и «-»
        for lab, vals, var, w in (("пояс", convo.utc_offsets(), self.ws_conv_tz, 110),
                                  ("градусы", weather.TEMPS, self.ws_conv_temp, 140),
                                  ("погода", weather.WEATHER, self.ws_conv_weather, 110)):
            T.muted(pl2, lab, 11).pack(side="left", padx=(0, 4))
            T.option_menu(pl2, vals, var, None, w).pack(side="left", padx=(0, 8))

        wsr1 = ctk.CTkFrame(self.ws_card, fg_color="transparent")
        wsr1.pack(fill="x", padx=18)
        self._ws_btn_row = wsr1
        self._place_changed()
        self.ws_auto_btn = T.button(wsr1, "Найти автоматически", lambda: self._start_ws(page=("auto", "")), "primary",
                                    width=210)
        self.ws_auto_btn.pack(side="left", padx=(0, 8))
        self.ws_html_btn = T.button(wsr1, "Из HTML-файла…", self._pick_html, "ghost", width=160)
        self.ws_html_btn.pack(side="left", padx=(0, 8))
        self.ws_stop_btn = T.button(wsr1, "Остановить", self.app.stop_search, "ghost", width=130)
        self.ws_stop_btn.configure(state="disabled")
        self.ws_stop_btn.pack(side="left", padx=(0, 8))
        self.ws_clear_btn = T.button(wsr1, "Очистить", self._ws_clear, "quiet", width=100)
        self.ws_clear_btn.pack(side="left")
        self._update_ws_preview()
        wsr2 = ctk.CTkFrame(self.ws_card, fg_color="transparent")
        wsr2.pack(fill="x", padx=18, pady=(8, 0))
        self.ws_prog = T.progress(wsr2, 320)
        self.ws_prog.set(0)
        self.ws_status = T.muted(self.ws_card, "", 12, wraplength=780)
        self.ws_status.pack(anchor="w", padx=18, pady=(6, 0))
        # панель фильтров результатов (показывается, когда есть результаты)
        self.ws_filter_bar = ctk.CTkFrame(self.ws_card, fg_color="transparent")
        self.ws_f_addr = ctk.StringVar(value="Все")
        self.ws_f_page = ctk.StringVar(value="Все")
        self.ws_f_dup = ctk.StringVar(value="Скрыть")
        for lab, var, vals, w in (("Адрес:", self.ws_f_addr, ["Все", "Есть", "Нет"], 90),
                                  ("Страница-источник:", self.ws_f_page, ["Все", "Есть", "Нет"], 90),
                                  ("Одинаковый GPS:", self.ws_f_dup, ["Скрыть", "Показать"], 110)):
            T.muted(self.ws_filter_bar, lab, 11).pack(side="left", padx=(0, 4))
            T.option_menu(self.ws_filter_bar, vals, var, lambda _v: self._ws_refilter(), w).pack(side="left", padx=(0, 12))
        self.ws_f_count = T.muted(self.ws_filter_bar, "", 11)
        self.ws_f_count.pack(side="left")
        self.ws_results = ctk.CTkFrame(self.ws_card, fg_color="transparent", height=0)
        self.ws_results.pack(fill="x", padx=18, pady=(4, 14))
        self._ws_imgs = []

        # ---- Overpass ----
        oc = T.card(b)
        oc.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(oc, "Поиск рядом через Overpass", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        chip = CityChip(oc, self.app)
        chip.pack(anchor="w", padx=18, pady=(0, 8))
        self.city_chips.append(chip)
        r1 = ctk.CTkFrame(oc, fg_color="transparent")
        r1.pack(fill="x", padx=18)
        col = ctk.CTkFrame(r1, fg_color="transparent")
        col.pack(side="left", padx=(0, 10))
        T.muted(col, "Название (необязательно)", 11).pack(anchor="w")
        self.q_entry = T.entry(col, 260, placeholder_text="например: Calle Mayor")
        self.q_entry.pack(anchor="w")
        col = ctk.CTkFrame(r1, fg_color="transparent")
        col.pack(side="left", padx=(0, 10))
        T.muted(col, "Шаблон", 11).pack(anchor="w")
        self.preset = ctk.StringVar(value=list(osm.PRESETS)[0])
        # список шаблонов открывается окном внутри программы: обычное выпадающее меню у нижнего края экрана обрезалось
        self.preset_btn = T.button(col, self.preset.get(), self._pick_preset, "ghost", width=220)
        self.preset_btn.pack(anchor="w")
        col = ctk.CTkFrame(r1, fg_color="transparent")
        col.pack(side="left")
        self.rad_l = T.muted(col, "Радиус: 500 м", 11)
        self.rad_l.pack(anchor="w")
        self.rad = T.slider(col, 100, 3000, 29, self._rad_changed, 180)
        self.rad.set(500)
        self.rad.pack(pady=6)
        r2 = ctk.CTkFrame(oc, fg_color="transparent")
        r2.pack(fill="x", padx=18, pady=(10, 4))
        self.find_btn = T.button(r2, "Найти здесь", self._find, "primary", width=130)
        self.find_btn.pack(side="left", padx=(0, 8))
        T.button(r2, "Открыть в Overpass Turbo", lambda: self._open(
            lambda la, lo: osm.overpass_turbo_url(self._query(la, lo), la, lo)), width=200).pack(side="left")
        self.find_status = T.muted(r2, "", 12)
        self.find_status.pack(side="left", padx=12)
        self.results = ctk.CTkFrame(oc, fg_color="transparent", height=0)
        self.results.pack(fill="x", padx=18, pady=(4, 16))

    def reset(self):
        """Новое фото: координаты, найденные объекты и маркеры прошлого снимка убираются."""
        for v in (self.lat, self.lon, self.name):
            v.set("")
        self._msg("", bad=False)
        self.find_status.configure(text="")
        self.find_btn.configure(state="normal")
        for w in self.results.winfo_children():
            w.destroy()
        self.mp_status.configure(text="")
        self.mp_prog.pack_forget()
        self._for = None
        self._map_key = None
        self._centered = None
        if not getattr(self.app, "_keep_photos", False):
            for pick in (getattr(self, "mp_pick", None), getattr(self, "cam_pick", None)):
                if pick is not None:                # новое фото из Analysis: своё фото блока больше не нужно
                    pick.path = None
        if self.map is not None:
            try:
                self.map.delete_all_marker()
            except Exception:  # noqa: BLE001
                pass
        # очистка поля сравнения URL
        try:
            self.ws_results_purge()
            self.ws_status.configure(text="")
        except Exception:  # noqa: BLE001
            pass

    # ---- встроенная карта ----
    def _in_map(self, w):
        while w is not None:
            if w is self.map:
                return self.map is not None
            w = getattr(w, "master", None)
        return False

    def _show_map(self):
        if self.map is None:
            import importlib.util
            if importlib.util.find_spec("tkintermapview") is None:
                self.map_note.configure(text="Для встроенной карты установите tkintermapview (pip install tkintermapview).",
                                        text_color=C["warn"])
                return
            self.map_box.pack(fill="x", padx=18, pady=(0, 16))
            from .map_tiles import make_map

            self.map = make_map(self.map_box, width=780, height=420, corner_radius=2, bg_color=C["card"])
            self.map.pack(fill="x")
            self.map.add_left_click_map_command(self._map_click)
            self.map_btn.configure(text="Скрыть карту")
            self._map_key = None
            self._sync_map(force=True)
        elif self.map_box.winfo_ismapped():
            self.map_box.pack_forget()
            self.map_btn.configure(text="Показать карту")
        else:
            self.map_box.pack(fill="x", padx=18, pady=(0, 16))
            self.map_btn.configure(text="Скрыть карту")
            self._sync_map(force=True)

    def _map_click(self, coords):
        self.lat.set(f"{coords[0]:.6f}")
        self.lon.set(f"{coords[1]:.6f}")
        self.name.set("")
        self._msg("Точка выбрана на карте — нажмите «Подтвердить точку».", bad=False)
        self._sync_map(force=True, center=False)

    def _sync_map(self, force=False, center=True):
        if self.map is None or not self.map_box.winfo_ismapped():
            return
        st = self.app.sess or {}
        pt = st.get("point")
        key = (st.get("id"), self.lat.get(), self.lon.get(), len((st.get("ocr") or {}).get("hits") or []),
               len(((st.get("mapillary") or {}).get("items")) or []))
        if not force and key == self._map_key:
            return
        self._map_key = key
        m = self.map
        m.delete_all_marker()
        try:
            cur = parse_latlon(self.lat.get(), self.lon.get())
        except ValueError:
            cur = (pt["lat"], pt["lon"]) if pt else None
        for p in ((st.get("clip") or {}).get("places") or [])[:5]:
            m.set_marker(p["lat"], p["lon"], text=p.get("city") or "точка", marker_color_circle="#3b5bdb", marker_color_outside="#7c9bff")
        for h in ((st.get("ocr") or {}).get("hits") or [])[:15]:
            m.set_marker(h["lat"], h["lon"], text=h["label"], marker_color_circle="#b8860b", marker_color_outside="#fbbf24")
        for it in ((st.get("mapillary") or {}).get("items") or [])[:20]:
            m.set_marker(it["lat"], it["lon"], text=it.get("verdict", ""), marker_color_circle="#15803d",
                         marker_color_outside="#4ade80")
        if cur:
            m.set_marker(cur[0], cur[1], text="точка", marker_color_circle="#b91c1c", marker_color_outside="#f87171")
            if center:
                m.set_position(*cur)
                m.set_zoom(17 if (pt and pt.get("source") not in ("streetclip", "geoclip")) else 11)

    # ---- OCR ----
    def _block_args(self, pick):
        """(своё фото блока или None, (широта, долгота) из «Текущей точки» или None)."""
        try:
            at = parse_latlon(self.lat.get(), self.lon.get())
        except ValueError:
            at = None
        return pick.override(), at

    def _run_ocr(self):
        photo, at = self._block_args(self.ocr_pick)
        self.ocr_btn.configure(state="disabled")
        self.ocr_progress("Запускаю распознавание…", 0.02)
        self.app.run_ocr(photo=photo, at=at, on_done=self.render)

    def ocr_progress(self, msg, frac):
        """Строка и полоса прогресса распознавания (frac=None — закончено). Вызывается в потоке интерфейса."""
        if frac is None:
            if self._ocr_tick_job is not None:
                self.after_cancel(self._ocr_tick_job)
                self._ocr_tick_job = None
            self.ocr_prog.pack_forget()
            return
        if not self.ocr_prog.winfo_manager():
            self.ocr_prog.pack(anchor="w", padx=18, pady=(2, 4), before=self.ocr_info)
        self.ocr_prog.set(max(0.0, min(1.0, frac)))
        self._ocr_msg = msg
        self._ocr_show()
        if self._ocr_tick_job is None:
            self._ocr_tick_job = self.after(1000, self._ocr_tick)

    def _ocr_show(self):
        st = ocr_mod.state
        sec = int(time.time() - st["t0"]) if st.get("t0") else 0
        pct = int(self.ocr_prog.get() * 100)
        self.ocr_info.configure(text=f"{getattr(self, '_ocr_msg', '')}  ·  {pct}%  ·  прошло {sec} с", text_color=C["mute"])

    def _ocr_tick(self):
        self._ocr_tick_job = None
        if ocr_mod.state["running"]:
            self._ocr_show()
            self._ocr_tick_job = self.after(1000, self._ocr_tick)
        else:                                       # распознавание не стартовало или уже закончено: убираем полосу
            self.ocr_progress("", None)
            self.render()

    def _render_ocr(self, st):
        src = self.app.extra_local if (self.ocr_pick.override() or not st) else st
        o = (src or {}).get("ocr")
        for w in self.ocr_hits.winfo_children():
            w.destroy()
        busy = self.app.busy
        has = bool(self.ocr_pick.effective()[0])
        self.ocr_btn.configure(state="disabled" if busy or not has else "normal")
        if not has:
            self.ocr_info.configure(text="")
            return
        if ocr_mod.state["running"]:                 # идёт распознавание: старый результат не показываем, он устарел
            self.ocr_btn.configure(state="disabled")
            self._ocr_show()
            return
        if o is None:
            have = ocr_mod.available_backends()
            self.ocr_info.configure(text="Надписи ещё не распознавались." if have else
                                    "Нет движка OCR: установите EasyOCR (в .venv: pip install easyocr) или Tesseract.",
                                    text_color=C["mute"] if have else C["warn"])
            return
        if o.get("error"):
            self.ocr_info.configure(text="OCR недоступен: " + o["error"], text_color=C["warn"])
            return
        items = o.get("items") or []
        txt = f"Распознано надписей: {len(items)}."
        if items:
            txt += "  " + "  ·  ".join(f"«{i['text']}» {int(i['conf'] * 100)}%" for i in items[:8])
        if o.get("tokens"):
            txt += "\nИскали в OSM: " + ", ".join(o["tokens"])
        self.ocr_info.configure(text=txt, text_color=C["mute"])
        for h in (o.get("hits") or [])[:12]:
            r = ctk.CTkFrame(self.ocr_hits, fg_color=C["card2"], corner_radius=8)
            r.pack(fill="x", pady=2)
            r.grid_columnconfigure(0, weight=1)
            T.label(r, h["label"], 13, weight="bold").grid(row=0, column=0, sticky="w", padx=12, pady=(6, 0))
            T.muted(r, f"по слову «{h['token']}»  ·  {h['kind']}  ·  {h['dist_m']} м от точки  ·  "
                       f"{h['lat']:.5f}, {h['lon']:.5f}", 11).grid(row=1, column=0, sticky="w", padx=12, pady=(0, 6))
            T.button(r, "Подставить", lambda x=h: self._use(x), "ghost", width=100, height=28).grid(
                row=0, column=1, rowspan=2, padx=10)

    # ---- камеры + снимки одним действием ----
    def _run_media(self):
        # Сначала снимки, затем камеры: у приложения один флаг busy,
        # параллельный запуск второй поиск бы отменил.
        self._run_mp(after=self._run_cams)

    # ---- Mapillary ----
    def _run_mp(self, after=None):
        self.mp_btn.configure(state="disabled")
        self.mp_status.configure(text="", text_color=C["mute"])
        r, n = int(self.mp_r.get()), int(self.mp_n.get())
        self.app.cfg["mapillary_radius"], self.app.cfg["mapillary_limit"] = r, n
        self.app.save_cfg()

        def prog(msg, frac):
            self.mp_prog.pack(anchor="w", padx=18, pady=(8, 0), before=self.mp_status)
            self.mp_prog.set(frac)
            self.mp_status.configure(text=msg)

        def done(err):
            self.mp_prog.pack_forget()
            self.mp_btn.configure(state="normal")
            if err:
                self.mp_status.configure(text=err, text_color=C["bad"])
            self.render()
            if after:
                self.after(150, after)

        photo, at = self._block_args(self.mp_pick)
        self.app.run_mapillary(r, n, prog, done, photo=photo, at=at)

    def _render_mp(self, st):
        mp = (st or {}).get("mapillary")
        for w in self.mp_list.winfo_children():
            w.destroy()
        self._mp_imgs = []
        if not mp:
            return
        items = mp.get("items") or []
        self.mp_status.configure(text=f"Найдено снимков: {len(items)} (радиус {mp['radius']} м). Показаны лучшие.",
                                 text_color=C["mute"])
        from PIL import Image

        for it in items[:8]:
            r = ctk.CTkFrame(self.mp_list, fg_color=C["card2"], corner_radius=8)
            r.pack(fill="x", pady=2)
            r.grid_columnconfigure(1, weight=1)
            img = None
            try:
                im = Image.open(it["file"])
                im.thumbnail((120, 80))
                img = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
                self._mp_imgs.append(img)
            except Exception:  # noqa: BLE001
                pass
            tl = ctk.CTkLabel(r, text="" if img else "—", image=img, width=124, cursor="hand2")
            tl.grid(row=0, column=0, rowspan=2, padx=8, pady=6)
            tl.bind("<Button-1>", lambda _e, p=it["file"]: self._open_candidate(p))      # клик — фото на весь экран
            inl = it.get("inliers")
            T.label(r, it.get("verdict", ""), 13, C["ok"] if it.get("inliers", 0) >= mapillary.MIN_LIKELY else C["text"],
                    weight="bold").grid(row=0, column=1, sticky="sw")
            T.muted(r, f"схожесть {it['sim'] * 100:.0f}%" + (f"  ·  общих точек {inl}" if inl is not None and inl >= 0 else "")
                    + f"  ·  {it['dist_m']} м от точки  ·  курс {it.get('compass') or '—'}°", 11).grid(
                row=1, column=1, sticky="nw")
            bt = ctk.CTkFrame(r, fg_color="transparent")
            bt.grid(row=0, column=2, rowspan=2, padx=8)
            T.button(bt, "Подставить", lambda x=it: self._use({"lat": x["lat"], "lon": x["lon"], "label": "Mapillary " + x["id"]}),
                     "ghost", width=100, height=28).pack(pady=2)
            T.button(bt, "Открыть", lambda x=it: T.open_url(osm.mapillary_photo_url(x["id"])), "quiet", width=100,
                     height=26).pack()

    # ---- камеры ----
    def _run_cams(self, after=None):
        self.cam_btn.configure(state="disabled")
        self.cam_status.configure(text="", text_color=C["mute"])
        r = int(self.cam_r.get())
        self.app.cfg["cam_radius_km"] = r
        self.app.save_cfg()

        def prog(msg, frac):
            self.cam_prog.pack(anchor="w", padx=18, pady=(8, 0), before=self.cam_status)
            self.cam_prog.set(frac)
            self.cam_status.configure(text=msg)

        def done(err):
            self.cam_prog.pack_forget()
            self.cam_btn.configure(state="normal")
            if err:
                self.cam_status.configure(text=err, text_color=C["bad"])
            self.render()
            if after:
                self.after(150, after)

        photo, at = self._block_args(self.cam_pick)
        self.app.run_webcams(r, prog, done, at=(at + (self.name.get().strip(),)) if (photo and at) else None,
                             photo=photo)

    def _render_cams(self, st):
        wc = (st or {}).get("webcams")
        for w in self.cam_list.winfo_children():
            w.destroy()
        self._cam_imgs = []
        if not wc:
            return
        self.cam_status.configure(text=wc["summary"] + ("  (" + "; ".join(wc["notes"]) + ")" if wc.get("notes") else ""),
                                  text_color=C["ok"] if wc.get("found") else C["warn"])
        from PIL import Image

        for it in wc["items"][:10]:
            r = ctk.CTkFrame(self.cam_list, fg_color=C["card2"], corner_radius=8)
            r.pack(fill="x", pady=2)
            r.grid_columnconfigure(1, weight=1)
            img = None
            try:
                im = Image.open(it["file"])
                im.thumbnail((120, 80))
                img = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
                self._cam_imgs.append(img)
            except Exception:  # noqa: BLE001
                pass
            tl = ctk.CTkLabel(r, text="" if img else "нет кадра", image=img, width=124, text_color=C["idle"],
                              cursor="hand2" if img else "")
            tl.grid(row=0, column=0, rowspan=2, padx=8, pady=6)
            if img:
                tl.bind("<Button-1>", lambda _e, p=it["file"]: self._open_candidate(p))  # клик — кадр на весь экран
            strong = it["verdict"] in webcams.STRONG
            T.label(r, f"{it['title']}  ·  {it['verdict']}", 13, C["ok"] if strong else C["text"], weight="bold",
                    wraplength=420).grid(row=0, column=1, sticky="sw")
            extra = ""
            if it.get("sim") is not None and it.get("sim") >= 0:
                extra = f"  ·  схожесть {it['sim'] * 100:.0f}%" + (f"  ·  общих точек {it['inliers']}" if (it.get("inliers") or 0) >= 0 else "")
            T.muted(r, f"{it['source']}  ·  {it['dist_m']} м от точки{extra}", 11).grid(row=1, column=1, sticky="nw")
            bt = ctk.CTkFrame(r, fg_color="transparent")
            bt.grid(row=0, column=2, rowspan=2, padx=8)
            T.button(bt, "Подставить", lambda x=it: self._use({"lat": x["lat"], "lon": x["lon"], "label": x["title"]}),
                     "ghost", width=100, height=28).pack(pady=2)
            if it.get("link"):
                T.button(bt, "Открыть", lambda x=it: T.open_url(x["link"]), "quiet", width=100, height=26).pack()

    # ---- Поиск по фото (как Google Lens) ----
    def ws_results_purge(self):
        for w in self.ws_results.winfo_children():
            w.destroy()
        self._ws_imgs = []

    @staticmethod
    def _has_addr(c):
        return bool(c.get("page_address") or c.get("gps_address") or c.get("file_title") or c.get("address"))

    def _ws_filtered(self, cands):
        """Применяет фильтры панели (адрес / страница-источник / похожесть) к списку кандидатов."""
        fa, fp = self.ws_f_addr.get(), self.ws_f_page.get()
        out = []
        for c in cands:
            if fa != "Все" and self._has_addr(c) != (fa == "Есть"):
                continue
            if fp != "Все" and bool(c.get("source")) != (fp == "Есть"):
                continue
            out.append(c)
        self._ws_dups = 0
        if self.ws_f_dup.get() == "Скрыть":
            # несколько фото с одним и тем же GPS (с точностью ~10 м) — это один и тот же дом: в списке остаётся самое
            # похожее, остальные прячутся, чтобы они не занимали верх списка и не вытесняли другие места
            best, order = {}, []
            for i, c in enumerate(out):
                g = c.get("gps")
                rough = any(w in str(c.get("gps_from") or "") for w in ("до улицы", "дом неизвестен"))   # точка на улице, не дом
                key = (round(g["lat"], 4), round(g["lon"], 4)) if (g and not rough) else ("no", i)
                if key not in best:
                    order.append(key)
                    best[key] = c
                elif (c.get("sim") or 0) > (best[key].get("sim") or 0):
                    best[key] = c
            self._ws_dups = len(out) - len(order)
            out = [best[k] for k in order]
        return out

    def _ws_refilter(self):
        self.ws_results_purge()
        self._render_ws(self.app.sess if (self.app.sess or {}).get("web_search") else self.app.ws_local)

    ENGINES = (("google", "Google"), ("yandex", "Яндекс"), ("duckduckgo", "DuckDuckGo"), ("wikipedia", "Википедия"))

    def _engines_on(self):
        on = self.app.cfg.get("ws_engines")
        keys = [k for k, _t in self.ENGINES]
        return [k for k in keys if k in on] if isinstance(on, list) else keys      # по умолчанию включено всё

    def _toggle_engine(self, key):
        on = self._engines_on()
        if key in on:
            if len(on) == 1:
                return self.app.toast("Должен остаться хотя бы один источник")
            on.remove(key)
        else:
            on.append(key)
        self.app.cfg["ws_engines"] = on
        self.app.save_cfg()
        self._paint_engines()

    def _paint_engines(self):
        on = self._engines_on()
        for k, btn in self.ws_eng_btns.items():
            if k in on:
                btn.configure(fg_color=C["accent"], hover_color=C["accent_h"], text_color="#0b0d12", border_width=0)
            else:
                btn.configure(fg_color="transparent", hover_color=C["card2"], text_color=C["mute"], border_width=1,
                              border_color=C["line"])

    ws_photo = None            # свой файл для поиска (например, снимок дома); None — фото из анализа

    def _search_photo(self):
        """(путь, откуда) — своё фото, общее фото Street, фото из Analysis, иначе (None, '')."""
        if self.ws_photo and Path(self.ws_photo).is_file():
            return self.ws_photo, "своё фото"
        self.ws_photo = None
        sh = getattr(self.app, "shared_photo", None)
        if sh and Path(sh).is_file():
            return sh, "общее фото Street"
        f = (self.app.sess or {}).get("file")
        if f and Path(f).is_file():
            return f, "фото из Analysis"
        return None, ""

    def _update_ws_preview(self):
        path, src = self._search_photo()
        if path:
            try:
                try:
                    key = (path, Path(path).stat().st_mtime_ns)
                except OSError:
                    key = (path, 0)
                if getattr(self, "_ws_prev_key", None) != key:       # render() зовётся часто: фото с диска читаем только при смене
                    with Image.open(path) as im0:
                        im0.draft("RGB", (720, 520))
                        im = ImageOps.exif_transpose(im0).convert("RGB")
                    im.thumbnail((360, 130))
                    img = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
                    self.ws_prev.configure(image=img, text="")
                    self.ws_prev.image = img
                    self._ws_prev_key = key
                self.ws_prev.pack(before=self.ws_title, pady=(0, 6))
                self.ws_title.configure(text=Path(path).name)
                self.ws_hint.configure(text="1 клик — открыть на весь экран  ·  2 клика подряд — выбрать другое фото")
                self.ws_src.configure(text=f"Источник: {src}")
            except Exception:  # noqa: BLE001
                self.ws_prev.pack_forget()
                self.ws_title.configure(text="Ошибка чтения фото")
                self.ws_src.configure(text="Источник: ошибка")
        else:
            self._ws_prev_key = None
            self.ws_prev.pack_forget()
            self.ws_title.configure(text="Перетащите изображение сюда")
            self.ws_hint.configure(text="или нажмите, чтобы выбрать  ·  Ctrl+V — вставить из буфера\n"
                                        "1 клик — открыть на весь экран  ·  2 клика подряд — выбрать другое фото")
            self.ws_src.configure(text="")
        if self.ws_photo:
            self.ws_reset_btn.pack(side="right")
        else:
            self.ws_reset_btn.pack_forget()

    def _ws_press(self, e):
        self._ws_press_pos = (e.x_root, e.y_root)

    def _ws_release(self, e):
        if self._ws_press_pos is None:
            return
        dx, dy = e.x_root - self._ws_press_pos[0], e.y_root - self._ws_press_pos[1]
        self._ws_press_pos = None
        if abs(dx) > 4 or abs(dy) > 4:
            return
        if self._ws_click_timer is not None:
            self.after_cancel(self._ws_click_timer)
        self._ws_click_timer = self.after(250, self._ws_open_fullscreen)     # ждём: вдруг это двойной клик

    def _ws_double(self, e):
        if self._ws_click_timer is not None:
            self.after_cancel(self._ws_click_timer)
            self._ws_click_timer = None
        self._ws_pick_file()

    def _ws_open_fullscreen(self):
        self._ws_click_timer = None
        path, _ = self._search_photo()
        if not path:
            return self._ws_pick_file()
        try:
            ImageViewer(self.winfo_toplevel(), path)
        except Exception as e:  # noqa: BLE001
            self.app.toast(f"Не удалось открыть фото: {e}")

    def _ws_pick_file(self):
        f = filedialog.askopenfilename(title="Фото для поиска (например, снимок дома)",
                                       filetypes=[("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp"), ("Все файлы", "*.*")])
        if not f:
            return
        try:
            with Image.open(f) as im:
                im.verify()
        except Exception:  # noqa: BLE001
            return self.app.toast("Не удалось открыть файл как изображение")
        self.ws_photo = f
        self.app.shared_photo = f               # остальные блоки без своего фото берут его же
        self._update_ws_preview()
        self.render()

    def _ws_drop_file(self, path):
        self.ws_photo = path
        self._update_ws_preview()
        self.render()

    def _ws_reset_photo(self):
        self.ws_photo = None
        self._update_ws_preview()

    def _ws_clear(self):
        """Кнопка «Очистить»: убирает найденные карточки, строку состояния и своё фото блока (поля города не трогает)."""
        if self.app.busy:
            return self.app.toast("Поиск идёт — сначала нажмите «Остановить»")
        if self.app.shared_photo and self.app.shared_photo == self.ws_photo:
            self.app.shared_photo = None
        self.ws_photo = None
        self.app.ws_local = None
        if self.app.sess:
            self.app.sess.pop("web_search", None)
        self.ws_results_purge()
        self.ws_filter_bar.pack_forget()
        self.ws_status.configure(text="", text_color=C["mute"])
        self.render()
        self.app.toast("Очищено")

    def paste_from_clipboard(self):
        """Ctrl+V на вкладке Street: картинка из буфера становится фото для поиска."""
        try:
            from PIL import ImageGrab

            data = ImageGrab.grabclipboard()
        except Exception as e:  # noqa: BLE001
            return self.app.toast(f"Буфер обмена недоступен: {e}")
        if isinstance(data, list):
            if not data:
                return self.app.toast("В буфере нет файлов")
            self.ws_photo = str(data[0])
        elif data is None:
            return self.app.toast("В буфере обмена нет картинки")
        else:
            f = CACHE_DIR / f"clipboard_street_{time.strftime('%Y%m%d_%H%M%S')}.png"
            try:
                data.save(f)
            except Exception as e:  # noqa: BLE001
                return self.app.toast(f"Не удалось сохранить: {e}")
            self.ws_photo = str(f)
        self._update_ws_preview()

    def _pick_html(self):
        """Выбор сохранённой страницы результатов (.html) — сравнение с фото для поиска или с фото из анализа."""
        if not self._search_photo()[0]:
            return self.app.toast("Сначала выберите фото для поиска или загрузите фото на вкладке Analysis")
        f = filedialog.askopenfilename(title="Сохранённая страница результатов",
                                       filetypes=[("Веб-страница", "*.html *.htm *.mhtml"), ("Все файлы", "*.*")])
        if f:
            self._start_ws(page=("file", f))

    def _place_spec(self):
        """Что выбрано в «Область и город»: словарь для app.run_compare_urls или None (оба поля — None)."""
        code = self._region_codes.get(self.ws_region.get())
        city = self.ws_city.get().strip()
        if city.lower() in ("none", "нет"):
            city = ""
        if not code and not city:
            return None
        return {"region": code, "city": city, "small": self.ws_small.get(), "max": self.ws_max.get(),
                "per_city": self.ws_per_city.get(),
                "conv": {"conv_date": self.ws_conv_date.get().strip(), "conv_tz": self.ws_conv_tz.get(),
                         "conv_temp": self.ws_conv_temp.get(), "conv_weather": self.ws_conv_weather.get()}}

    def _pick_region(self):
        """Выбор области — тем же окном со списком, что и страна на «Analysis» (раньше список раскрывался прямо в странице
        и мешал прокрутке)."""
        names = list(self._region_codes)

        def done(v):
            self.ws_region.set(v)
            self.ws_region_btn.configure(text=v)
            self._place_changed()
        self.app.show_overlay(
            ListPickerOverlay, values=names, variable=self.ws_region, command=done, title="Область",
            subtitle="«Нет (None)» — искать без области. Начните набирать название — список перейдёт к нужной строке.")


    def _auto_later(self):
        """Город вводят по буквам: условия подставляем, когда ввод остановился."""
        if self._auto_job is not None:
            self.after_cancel(self._auto_job)
        self._auto_job = self.after(900, self._auto_conditions)

    def _auto_conditions(self):
        """Пояс — по городу/области, температура и погода на дату — по городу. Свои значения человека не затираются:
        меняются только «Не знаю» и то, что подставили мы."""
        self._auto_job = None
        if self._city_typed():
            return
        spec = self._place_spec()
        vars_ = {"tz": self.ws_conv_tz, "temp": self.ws_conv_temp, "weather": self.ws_conv_weather}

        def apply(found):
            for k, var in vars_.items():
                new = found.get(k)
                if var.get() in ("Не знаю", self._auto_vals.get(k)):
                    var.set(new or "Не знаю")
                    self._auto_vals[k] = new
        if not spec:
            return apply({})
        gaz, date_s = self.app.get_gaz(), self.ws_conv_date.get().strip()

        def work():
            try:
                found = city_search.auto_conditions(gaz, spec["region"], spec["city"], date_s)
            except Exception:  # noqa: BLE001
                self.app.log.exception("автоподстановка пояса и погоды")
                found = {}
            self.app.events.put(("call", lambda: apply(found)))

        threading.Thread(target=work, daemon=True).start()

    def _city_typed(self):
        city = self.ws_city.get().strip().lower()
        return bool(city) and city not in ("none", "нет")

    def _place_changed(self):
        """Город указан — число городов, «и сёла», фото на город и сужение по поясу/погоде не нужны: прячем.
        Выбрана только область — показываем всё это."""
        if self._city_typed():
            self.ws_multi.pack_forget()
            self.ws_conv.pack_forget()
            return
        self._auto_later()
        if not self.ws_multi.winfo_ismapped():
            self.ws_multi.pack(side="left")
        if not self.ws_conv.winfo_ismapped():
            self.ws_conv.pack(fill="x", padx=18, pady=(0, 8), before=self._ws_btn_row)

    def _start_ws(self, urls=None, page=None, place_only=False):
        photo, _src = self._search_photo()
        if not photo:
            return self.app.toast("Сначала выберите фото для поиска или загрузите фото на вкладке Analysis")
        place = self._place_spec()
        if place_only and not place:
            return self.app.toast("Выберите область или введите город")
        self.ws_auto_btn.configure(state="disabled")
        self.ws_html_btn.configure(state="disabled")
        self.ws_stop_btn.configure(state="normal")
        self.ws_status.configure(text="", text_color=C["mute"])
        self.ws_results_purge()
        self.ws_filter_bar.pack_forget()
        self.app.ws_local = None

        def prog(msg, frac):
            if not self.ws_prog.winfo_ismapped():
                self.ws_prog.pack(side="left", padx=(12, 0))
            self.ws_prog.set(frac or 0)
            self.ws_status.configure(text=msg)

        def done(err):
            self.ws_prog.pack_forget()
            self.ws_auto_btn.configure(state="normal")
            self.ws_html_btn.configure(state="normal")
            self.ws_stop_btn.configure(state="disabled")
            if err:
                self.ws_status.configure(text=err, text_color=C["bad"])
            self.render()

        self.app.run_compare_urls(urls or [], prog, done, page=page, photo=photo, engines=self._engines_on(), place=place)

    def _render_ws(self, st):
        ws = (st or {}).get("web_search")
        if not ws:
            return
        if self.ws_results.winfo_children():
            return
        cands = ws.get("candidates") or []
        self.ws_status.configure(
            text=f"Скачано: {ws.get('urls_ok', 0)} из {ws.get('urls_total', 0)}  ·  "
                 f"время: {ws.get('seconds', 0)} с",
            text_color=C["mute"])
        for n in ws.get("notes") or []:
            T.muted(self.ws_results, n, 11, wraplength=640).pack(anchor="w", pady=(0, 2))
        if not cands:
            T.muted(self.ws_results, "Ни одного фото не удалось скачать, сравнить или оставить после проверки по солнцу.",
                    12, wraplength=640).pack(anchor="w")
            return
        shown = self._ws_filtered(cands)
        n_addr = sum(1 for c in cands if self._has_addr(c))
        n_page = sum(1 for c in cands if c.get("source"))
        dup = getattr(self, "_ws_dups", 0)
        self.ws_f_count.configure(text=f"Показано {len(shown)} из {len(cands)}  ·  с адресом {n_addr}  ·  со страницей {n_page}"
                                       + (f"  ·  скрыто с тем же GPS: {dup}" if dup else ""))
        if not self.ws_filter_bar.winfo_ismapped():
            self.ws_filter_bar.pack(fill="x", padx=18, pady=(6, 0), before=self.ws_results)
        if not shown:
            T.muted(self.ws_results, f"Нет результатов с такими фильтрами (всего найдено {len(cands)}) — поставьте «Все» "
                                     "в фильтрах выше.", 12).pack(anchor="w", pady=(6, 0))
            return
        self._ws_cands, self._ws_shown = shown, 0
        self._ws_more_btn = None
        self._ws_more()

    PAGE_WS = 40

    def _ws_more(self):
        """Показывает следующие PAGE_WS карточек и кнопку «Показать ещё», пока остались."""
        if self._ws_more_btn is not None:
            self._ws_more_btn.destroy()
            self._ws_more_btn = None
        end = min(self._ws_shown + self.PAGE_WS, len(self._ws_cands))
        for c in self._ws_cands[self._ws_shown:end]:
            self._ws_card(c)
        self._ws_shown = end
        if end < len(self._ws_cands):
            self._ws_more_btn = T.button(self.ws_results, f"Показать ещё ({len(self._ws_cands) - end})", self._ws_more,
                                         "ghost", width=220, height=30)
            self._ws_more_btn.pack(pady=8)

    def _ws_card(self, c):
        from urllib.parse import unquote

        from PIL import Image as _Im
        r = ctk.CTkFrame(self.ws_results, fg_color=C["card2"], corner_radius=8)
        r.pack(fill="x", pady=2)
        r.grid_columnconfigure(1, weight=1)
        img = None
        try:
            im = _Im.open(c["file"])
            im.thumbnail((96, 72))
            img = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
            self._ws_imgs.append(img)
        except Exception:  # noqa: BLE001
            pass
        tl = ctk.CTkLabel(r, image=img, text="" if img else "—", width=100, cursor="hand2")
        tl.grid(row=0, column=0, rowspan=3, padx=8, pady=6)
        tl.bind("<Button-1>", lambda _e, p=c["file"]: self._open_candidate(p))      # клик — открыть фото на весь экран
        sun = c.get("sun") or {}
        strong = c["verdict"] in ("то же место", "вероятно то же", "место похожее") or sun.get("status") == "ok"
        T.label(r, c["verdict"] + (f"  ·  город: {c['place']}" if c.get("place") else ""), 13,
                C["ok"] if strong else C["text"], weight="bold").grid(
            row=0, column=1, sticky="w", padx=8, pady=(6, 0))
        nm = c.get("sim_name", "CLIP")
        info = f"{nm} {c['sim']*100:.0f}%" if c["sim"] is not None and c["sim"] >= 0 else f"{nm} —"
        if c["inliers"] is not None and c["inliers"] >= 0:
            info += f"  ·  общих точек {c['inliers']}"
        if c.get("gps"):
            info += f"  ·  GPS {c['gps']['lat']:.5f}, {c['gps']['lon']:.5f}"
            if c.get("gps_from"):
                info += f" ({c['gps_from']})"
        if c.get("in_area") is False:
            info += "\nВне выбранной области поиска"
        if sun:
            info += f"\nСолнце: {sun_scan.LABEL.get(sun.get('status'), '—')} — {sun.get('headline', '')}"
        ad = c.get("address") or {}
        if ad:
            info += "\nАдрес: " + ", ".join(x for x in (ad.get("road"), ad.get("city"), ad.get("country")) if x)
        desc = c.get("tile_title") or c.get("file_title") or c.get("page_address")
        if not desc and c.get("site_name"):
            desc = "Фото с сайта " + c["site_name"]
        if desc:
            info += "\nОписание" + (" (" + c["desc_from"] + ")" if c.get("desc_from") else "") + ": " + str(desc)[:170]
        elif c.get("site_name") and not c.get("source"):
            info += "\nСайт: " + c["site_name"]
        if c.get("page_address"):
            info += "\nАдрес на странице: " + c["page_address"]
        else:
            if c.get("file_title"):
                info += "\nНазвание файла на Wikimedia: " + c["file_title"]
            if c.get("gps_address"):
                info += "\nАдрес по координатам (OpenStreetMap): " + c["gps_address"]
        if c.get("addr_check"):
            info += "\nПроверка адреса: " + c["addr_check"]
        if c.get("watermark"):
            wm = c["watermark"]
            info += f"\nЗнак сайта: {wm['brand']} ({wm.get('how', '')})" + (
                " — страница найдена поиском по этому фото" if wm.get("found") else "")
        if c.get("source"):
            info += ("\nСтраница (фото найдено на ней): " if c.get("source_verified")
                     else "\nСтраница (возможная, сайт не открылся программе — фото на ней не проверено): " if c.get("source_unchecked")
                     else "\nСтраница (фото на ней не нашлось — возможно, страница изменилась): " if c.get("source_absent")
                     else "\nСтраница: ") + unquote(c["source"])[:110]
        else:
            info += "\nСтраница: не определена — можно поискать по картинке"
        T.muted(r, info, 11, wraplength=560).grid(row=1, column=1, sticky="w", padx=8)
        src = c.get("url") or ""
        shown = ("встроенная миниатюра" if c.get("embedded") else
                 "миниатюра Google" if "gstatic.com" in src else
                 "миниатюра Википедии / Commons" if "wikimedia.org" in src or "wikipedia.org" in src else
                 "миниатюра Яндекса" if "yandex" in src else
                 "миниатюра DuckDuckGo" if "duckduckgo.com" in src else src[:110])
        T.muted(r, shown, 10, wraplength=560).grid(row=2, column=1, sticky="w", padx=8, pady=(0, 6))
        bt = ctk.CTkFrame(r, fg_color="transparent")
        bt.grid(row=0, column=2, rowspan=3, padx=8)
        if c.get("gps"):
            T.button(bt, "Подставить",
                     lambda x=c["gps"]: self._use({"lat": x["lat"], "lon": x["lon"], "label": "URL"}),
                     "ghost", width=100, height=26).pack(pady=2)
        link = c.get("source") or ("" if "gstatic.com" in src else src)
        if not c.get("source") and not c.get("page_address"):
            info_extra = ("адрес не определён: у этой миниатюры нет ссылки на страницу-источник"
                          if not self._has_addr(c) else "страница-источник не найдена в результатах")
            T.muted(r, info_extra, 10).grid(row=3, column=1, sticky="w", padx=8, pady=(0, 6))
        if link.startswith(("http://", "https://")):
            label = "Страница" if c.get("source") else "Фото"
            T.button(bt, label, lambda x=link: T.open_url(x), "quiet", width=100, height=26).pack()
        if src.startswith(("http://", "https://")):
            T.button(bt, "Найти страницу",
                     lambda x=src: T.open_url("https://yandex.ru/images/search?rpt=imageview&url=" + quote(x, safe="")),
                     "quiet", width=110, height=26).pack(pady=2)

    def _open_candidate(self, path):
        try:
            ImageViewer(self.winfo_toplevel(), path)
        except Exception as e:  # noqa: BLE001
            self.app.toast(f"Не удалось открыть фото: {e}")

    # ---- вспомогательное ----
    def _msg(self, text, bad=True):
        self.err.configure(text=text, text_color=C["bad"] if bad else C["mute"])

    def _pick_preset(self):
        def done(v):
            self.preset.set(v)
            self.preset_btn.configure(text=v)
        self.app.show_overlay(DropdownOverlay, values=list(osm.ALL_PRESETS), variable=self.preset, command=done,
                              title="Шаблон поиска",
                              subtitle="Первые — объекты вокруг точки. С «Маршрут…» по «Крупные склады…» ищется устройство места: "
                                       "нужное значение вписывается в поле «Название».")

    def _rad_changed(self, v):
        self.rad_l.configure(text=f"Радиус: {int(v)} м")

    def _point(self):
        return parse_latlon(self.lat.get(), self.lon.get())

    def _query(self, la, lo):
        if osm.is_struct(self.preset.get()):
            return osm.struct_query(self.preset.get(), self.q_entry.get().strip(), la, lo, int(self.rad.get()))
        return osm.build_query(la, lo, int(self.rad.get()), self.q_entry.get(), self.preset.get())

    def _open(self, fn):
        try:
            la, lo = self._point()
        except ValueError as e:
            self._msg(str(e))
            return
        self._msg("")
        url = fn(la, lo)
        self.app.log.info("открываю в браузере: %s", url[:140])
        T.open_url(url)

    def _confirm(self):
        try:
            la, lo = self._point()
        except ValueError as e:
            self._msg(str(e))
            self.app.log.warning("точка не принята: %s", e)
            return
        self._msg("")
        self.app.confirm_point(la, lo, self.name.get().strip(), go=True)

    def _find(self):
        try:
            la, lo = self._point()
        except ValueError as e:
            self._msg(str(e))
            return
        self._msg("")
        self.find_btn.configure(state="disabled")
        self.find_status.configure(text="запрос…")
        q, url = self._query(la, lo), self.app.cfg["overpass_url"]
        preset, text, radius = self.preset.get(), self.q_entry.get().strip(), int(self.rad.get())

        def work():
            try:
                if osm.is_struct(preset):
                    res = osm.run_struct(preset, text, la, lo, radius, url)
                else:
                    res = osm.run_overpass(q, (la, lo), url)
                self.app.events.put(("call", lambda: self._show_results(res)))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("Overpass: ошибка запроса")
                msg = str(e)
                self.app.events.put(("call", lambda: self._results_error(msg)))

        threading.Thread(target=work, daemon=True).start()

    def _results_error(self, msg):
        self.find_btn.configure(state="normal")
        self.find_status.configure(text="ошибка: " + msg[:90], text_color=C["bad"])

    def _show_results(self, res):
        self.find_btn.configure(state="normal")
        self.find_status.configure(text=f"найдено: {len(res)}", text_color=C["mute"])
        for w in self.results.winfo_children():
            w.destroy()
        if not res:
            hint = osm.STRUCT.get(self.preset.get(), ("", ""))[1]
            T.muted(self.results, "Ничего не найдено — это не значит, что такого места нет: OSM здесь может быть не размечен. "
                                  "Увеличьте радиус" + (f" и проверьте поле «Название»: {hint}." if hint else "."),
                    12, wraplength=720, justify="left").pack(anchor="w", pady=6)
        for it in res[:25]:
            r = ctk.CTkFrame(self.results, fg_color=C["card2"], corner_radius=8)
            r.pack(fill="x", pady=2)
            r.grid_columnconfigure(0, weight=1)
            T.label(r, it["label"], 13, weight="bold").grid(row=0, column=0, sticky="w", padx=12, pady=(6, 0))
            T.muted(r, f"{it['kind']}  ·  {it['dist_m']} м от точки  ·  {it['lat']:.5f}, {it['lon']:.5f}", 11).grid(
                row=1, column=0, sticky="w", padx=12, pady=(0, 6))
            T.button(r, "Подставить", lambda x=it: self._use(x), "ghost", width=100, height=28).grid(
                row=0, column=1, rowspan=2, padx=10)

    def _use(self, it):
        self.lat.set(f"{it['lat']:.6f}")
        self.lon.set(f"{it['lon']:.6f}")
        self.name.set(it["label"])
        self._msg("Координаты подставлены — нажмите «Подтвердить точку».", bad=False)

    # ---- отрисовка ----
    def render(self):
        st = self.app.sess
        pt = (st or {}).get("point")
        if pt and getattr(self, "_for", None) != (st["id"], pt["lat"], pt["lon"]):
            self._for = (st["id"], pt["lat"], pt["lon"])
            self.lat.set(f"{pt['lat']:.6f}")
            self.lon.set(f"{pt['lon']:.6f}")
            self.name.set(pt.get("label", ""))
            self._msg("")
        for chip in self.city_chips:
            chip.update_chip()
        busy = self.app.busy
        for pick in (self.mp_pick, self.cam_pick):    # фото из Analysis могло смениться
            pick.refresh()
        extra = self.app.extra_local
        self.mp_btn.configure(state="disabled" if busy or not self.mp_pick.effective()[0] else "normal")
        self._render_mp(extra if (self.mp_pick.override() or not st) else st)
        self.cam_btn.configure(state="disabled" if busy or not self.cam_pick.effective()[0] else "normal")
        self._render_cams(extra if (self.cam_pick.override() or not st) else st)
        self._update_ws_preview()
        self._render_ws(st or self.app.ws_local)
        self._sync_map(center=getattr(self, "_centered", None) != (st or {}).get("id"))
        self._centered = (st or {}).get("id")