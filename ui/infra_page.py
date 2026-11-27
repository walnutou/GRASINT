"""Вкладка «Дорога и ЖД»: кандидаты из OpenStreetMap вокруг точки.

Это поиск по признакам OSM, а не распознавание дороги по фото. Он помогает быстро
посмотреть, какие дороги/пути есть рядом, и перейти к ним на карте.
"""
import threading

import customtkinter as ctk

from core import (city_scan, geom_match, infra_search, infra_vision, logbus, netcfg, osm, rail_detect,
                  rail_geom, road_geom)
from . import inputs
from . import theme as T
from .mark_tool import MarkTool
from .photo_drop import PhotoDrop
from .theme import C, PAD

log = logbus.get("ui")


def _latlon(text):
    parts = [x.strip().replace(",", ".") for x in (text or "").replace(";", ",").split(",") if x.strip()]
    if len(parts) < 2:
        raise ValueError("Введите широту и долготу: 55.75, 37.62")
    lat, lon = float(parts[0]), float(parts[1])
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Широта −90…90, долгота −180…180")
    return lat, lon


class InfraPage(T.Page):
    kind = "road"
    title_text = "Дорога"
    presets = ()
    note_text = ""
    kinds = None

    def __init__(self, master, app):
        super().__init__(master, app)
        self.cancel = None
        self.running = False
        self.rows = []
        T.title(self.body, self.title_text, sub=self.note_text)
        T.muted(self.body, "1) Фото — необязательная подсказка типа. 2) Укажите точку. "
                           "3) Радиус и «Найти» показывают дороги/пути вокруг.",
                12, wraplength=900).pack(anchor="w", padx=PAD, pady=(0, 8))
        if self.kinds:
            bar = ctk.CTkFrame(self.body, fg_color="transparent")
            bar.pack(fill="x", padx=PAD, pady=(0, 12))
            self.kind_switch = T.segmented(
                bar, values=list(self.kinds), command=self._switch_kind, font=T.font(13, "bold"),
                height=34, corner_radius=8, fg_color=C["card"], selected_color=C["accent"],
                selected_hover_color=C["accent_h"], unselected_color=C["card"],
                unselected_hover_color=C["card2"], text_color=C["text"])
            self.kind_switch.set(list(self.kinds)[0])
            self.kind_switch.pack(side="left")
            self.note_lbl = T.muted(bar, self.note_text, 11, wraplength=640)
            self.note_lbl.pack(side="left", padx=12)

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Фото (необязательно)", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        self.photo = PhotoDrop(c, self.app, on_change=self._photo_reset)
        self.photo.pack(fill="x", padx=18, pady=(4, 4))
        c.paste_handler = self.photo.paste_image
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(0, 12))
        T.button(row, "Определить тип по фото", self._recognize, "ghost", width=210).pack(side="left")
        self.det_btn = T.button(row, "Найти объекты ЖД", self._detect_rail, "ghost", width=180)
        self.det_btn.pack(side="left", padx=(8, 0))
        self.vision = T.muted(row, "подсказка по фото, не координаты", 11, wraplength=420)
        self.vision.pack(side="left", padx=10)

        # ---- геометрия: изгиб и похожие точки ----
        self.geom_curve = None
        self.geom_points = []
        self.surface_key = None
        self.type_key = None
        self.rail_counts = None
        self._geom_img = None
        self.geom_card = T.card(self.body)
        self.geom_card.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(self.geom_card, "Похожие участки по форме", 14, weight="bold").pack(
            anchor="w", padx=18, pady=(14, 2))
        self.geom_hint = T.muted(self.geom_card,
            "Сравнивает изгиб дороги на фото с участками OpenStreetMap в радиусе 1 км. Это не поиск по фото и не координаты — только форма.",
            11, wraplength=800, justify="left")
        self.geom_hint.pack(anchor="w", padx=18, pady=(0, 6))
        grow = ctk.CTkFrame(self.geom_card, fg_color="transparent")
        grow.pack(fill="x", padx=18, pady=(0, 4))
        self.geom_auto = T.button(grow, "Изгиб по фото", self._geom_auto, "ghost", width=150)
        self.geom_auto.pack(side="left")
        self.geom_manual = T.button(grow, "Разметить вручную", self._geom_manual, "ghost", width=170)
        self.geom_manual.pack(side="left", padx=8)
        self.geom_match_btn = T.button(grow, "Найти похожие участки", self._geom_match, "primary", width=210)
        self.geom_match_btn.pack(side="left", padx=(8, 0))
        self.geom_lbl = T.muted(self.geom_card, "Изгиб не определён", 12, wraplength=800)
        self.geom_lbl.pack(anchor="w", padx=18, pady=(2, 6))
        self.geom_preview = ctk.CTkLabel(self.geom_card, text="")
        self.geom_preview.pack(anchor="w", padx=18, pady=(0, 6))
        crow = ctk.CTkFrame(self.geom_card, fg_color="transparent")
        crow.pack(fill="x", padx=18, pady=(0, 4))
        self.city_entry = T.entry(crow, 240, placeholder_text="Город: Москва")
        self.city_entry.pack(side="left")
        self.geom_city_btn = T.button(crow, "Сканировать город целиком", self._geom_city, "ghost", width=210)
        self.geom_city_btn.pack(side="left", padx=8)
        self.geom_city_stop = T.button(crow, "Стоп", self._geom_city_stop, "quiet", width=70)
        self.geom_city_stop.pack(side="left")
        self.geom_city_stop.configure(state="disabled")
        self.geom_city_status = T.muted(self.geom_card, "город целиком: все дороги/пути, без ограничения радиусом", 11,
                                        wraplength=800)
        self.geom_city_status.pack(anchor="w", padx=18, pady=(2, 6))
        self.geom_results = ctk.CTkScrollableFrame(self.geom_card, fg_color="transparent", height=150,
                                                   scrollbar_button_color=C["line"],
                                                   scrollbar_button_hover_color=C["idle"])
        self.geom_results.pack(fill="x", padx=18, pady=(0, 12))

        # ---- детектор ЖД ----
        self.det_card = T.card(self.body)
        head = ctk.CTkFrame(self.det_card, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 2))
        T.label(head, "Объекты ЖД на фото", 13, weight="bold").pack(side="left")
        self.det_status = T.muted(head, "рельсы, светофоры, знаки, стрелки", 11)
        self.det_status.pack(side="left", padx=10)
        self.det_preview = ctk.CTkLabel(self.det_card, text="")
        self.det_preview.pack(anchor="w", padx=16, pady=(4, 6))
        self.det_list = ctk.CTkScrollableFrame(self.det_card, fg_color="transparent", height=150,
                                               scrollbar_button_color=C["line"],
                                               scrollbar_button_hover_color=C["idle"])
        self.det_list.pack(fill="x", padx=16, pady=(0, 12))

        c = T.card(self.body)
        self._point_card = c
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Точка поиска", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        T.muted(c, "Координаты: широта, долгота. Можно взять из «Анализа» или ввести вручную.",
                11, wraplength=800).pack(anchor="w", padx=18, pady=(0, 4))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(14, 6))
        self.latlon = T.entry(row, 300, placeholder_text="Широта, долгота — например 55.75, 37.62")
        inputs.latlon_pair(self.latlon)
        self.latlon.pack(side="left")
        T.button(row, "Точка из анализа", self._from_point, "ghost", width=170).pack(side="left", padx=8)
        row2 = ctk.CTkFrame(c, fg_color="transparent")
        row2.pack(fill="x", padx=18, pady=(0, 14))
        T.muted(row2, "Радиус поиска, км", 12).pack(side="left")
        self.radius = T.entry(row2, 70)
        inputs.float_range(self.radius, 0.1, 50, 1, 5)
        self.radius.insert(0, "10" if self.kind == "rail" else "5")
        self.radius.pack(side="left", padx=(8, 16))
        T.muted(row2, "Что искать", 12).pack(side="left")
        self.preset = ctk.StringVar(value=self.presets[0])
        self.preset_menu = T.option_menu(row2, list(self.presets), self.preset, None, 260)
        self.preset_menu.pack(side="left", padx=8)

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(14, 6))
        self.go = T.button(row, "Найти", self._run, "primary", width=180, height=40)
        self.go.pack(side="left")
        self.stop = T.button(row, "Стоп", self._stop, "ghost", width=80, height=40)
        self.stop.pack(side="left", padx=8)
        self.stop.configure(state="disabled")
        self.prog = T.progress(c, 520)
        self.prog.set(0)
        self.prog.pack(anchor="w", padx=18, pady=(4, 2))
        self.status = T.muted(c, "Введите точку и нажмите «Найти».", 12, wraplength=800)
        self.status.pack(anchor="w", padx=18, pady=(0, 14))

        self.results = ctk.CTkScrollableFrame(self.body, fg_color="transparent", height=420,
                                               scrollbar_button_color=C["line"],
                                               scrollbar_button_hover_color=C["idle"])
        self.results.pack(fill="x", padx=PAD, pady=(0, 24))
        if self.kind != "rail":
            self.det_btn.pack_forget()
            self.det_card.pack_forget()
        else:
            self.det_card.pack(fill="x", padx=PAD, pady=(0, 10), before=self._point_card)

    def _switch_kind(self, label):
        kind = (self.kinds or {}).get(label)
        if not kind or kind == self.kind:
            return
        self.kind = kind
        if kind == "rail":
            self.presets = tuple(infra_search.RAIL_PRESETS)
            note = ("Поиск путей, станций и переездов в OpenStreetMap вокруг точки. "
                    "Не заменяет распознавание ЖД по фото.")
            radius = "10"
        else:
            self.presets = tuple(infra_search.ROAD_PRESETS)
            note = ("Поиск дорог и мостов в OpenStreetMap вокруг точки. "
                    "«Определить тип по фото» — подсказка по снимку, не координаты.")
            radius = "5"
        self.note_lbl.configure(text=note)
        if kind == "rail":
            self.geom_auto.pack_forget()
            self.geom_hint.configure(
                text="Для ЖД: светофоры, стрелки и рельсы — кнопкой «Объекты ЖД». "
                     "Изгиб пути разметьте вручную; похожие участки ищутся в радиусе до 1 км, "
                     "уклон — по DEM для лучших кандидатов.")
        else:
            if not self.geom_auto.winfo_manager():
                self.geom_auto.pack(side="left", before=self.geom_manual)
            self.geom_hint.configure(
                text="Определяет изгиб дороги по фото и ищет похожие участки в OpenStreetMap "
                     "в радиусе до 1 км; уклон лучших — по DEM. Это приблизительно.")
        self.geom_curve = None
        self.geom_points = []
        self.surface_key = None
        self.type_key = None
        self.rail_counts = None
        self.geom_lbl.configure(text="Изгиб не определён", text_color=C["mute"])
        self.geom_preview.configure(image=None, text="")
        self._geom_clear_results()
        if kind == "rail":
            if not self.det_card.winfo_manager():
                self.det_card.pack(fill="x", padx=PAD, pady=(0, 10), before=self._point_card)
            self.det_btn.pack(side="left", padx=(8, 0))
        else:
            self.det_card.pack_forget()
            self.det_btn.pack_forget()
        self.preset_menu.configure(values=list(self.presets))
        self.preset.set(self.presets[0])
        self.radius.delete(0, "end")
        self.radius.insert(0, radius)
        self.vision.configure(text="подсказка по фото, не координаты"
                              if kind == "road" else "подскажет тип пути")
        for w in self.results.winfo_children():
            w.destroy()
        self.rows = []
        self.status.configure(text="Выберите режим, введите точку и нажмите «Найти».")

    def _photo_reset(self):
        self.surface_key = None
        self.type_key = None
        self.rail_counts = None
        self.geom_curve = None
        self.geom_points = []
        if hasattr(self, "city_cancel"):
            self.city_cancel.set()
        if hasattr(self, "geom_lbl"):
            self.geom_lbl.configure(text="Изгиб не определён", text_color=C["mute"])
        if hasattr(self, "geom_preview"):
            self.geom_preview.configure(image=None, text="")
        if hasattr(self, "geom_results"):
            self._geom_clear_results()

    def _geom_city(self):
        city = self.city_entry.get().strip()
        if not city:
            return self.app.toast("Введите город")
        self.city_cancel = threading.Event()
        self.geom_city_btn.configure(state="disabled")
        self.geom_city_stop.configure(state="normal")
        self.geom_city_status.configure(text="Ищу границы города…", text_color=C["mute"])
        kind, curve = self.kind, self.geom_curve
        surface = self.surface_key if kind == "road" else None
        road_type = self.type_key if kind == "road" else None
        signals = (self.rail_counts or {}).get("signals") if kind == "rail" else None
        switches = (self.rail_counts or {}).get("switches") if kind == "rail" else None

        def work():
            try:
                res = city_scan.scan(
                    city, kind, curve, surface, road_type, signals, switches, limit=20,
                    near_road=(kind == "rail"),
                    on_progress=lambda m, f=None: self.app.events.put(
                        ("call", lambda m=m, f=f: self.geom_city_status.configure(
                            text=m, text_color=C["mute"]))),
                    cancel=self.city_cancel,
                )
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("скан города")
                res = {"rows": [], "error": str(e)[:200], "city": None}
            self.app.events.put(("call", lambda: self._geom_city_done(res)))

        threading.Thread(target=work, daemon=True, name="city-scan").start()

    def _geom_city_stop(self):
        cancel = getattr(self, "city_cancel", None)
        if cancel is not None:
            cancel.set()
        self.geom_city_status.configure(text="Останавливаю…", text_color=C["mute"])

    def _geom_city_done(self, res):
        self.geom_city_btn.configure(state="normal")
        self.geom_city_stop.configure(state="disabled")
        if res.get("error"):
            self.geom_city_status.configure(text="Не получилось: " + res["error"][:180],
                                            text_color=C["mute"])
            return
        rows = res.get("rows") or []
        name = (res.get("city") or {}).get("name", "").split(",")[0]
        self.geom_city_status.configure(text=f"Город: {name} · кандидатов: {len(rows)}", text_color=C["text"])
        self._geom_match_done(rows)

    def _geom_manual(self):
        path = self.photo.effective()[0]
        if not path:
            return self.app.toast("Сначала выберите фото")
        MarkTool(
            self.app, path, self._geom_manual_done, lambda p: [], None,
            line=True, keep_order=True, nmin=2,
            title="Проведите дорогу или путь",
            hint="Кликайте по осевой линии от ближней точки к дальней. 2–10 точек достаточно. "
                 "Правый клик убирает точку, колесо — масштаб.",
        )

    def _geom_manual_done(self, pts, W, H):
        if not pts:
            return
        res = road_geom.curve_from_points(pts)
        self.geom_curve = res["curve"]
        self.geom_points = pts
        self.geom_lbl.configure(
            text=f"Изгиб: {res['label']} · {res['turn_deg']:+.0f}° · точек {len(pts)}",
            text_color=C["text"])
        try:
            im = road_geom.overlay_points(self.photo.effective()[0], pts)
            im.thumbnail((640, 360))
            ci = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
            self._geom_img = ci
            self.geom_preview.configure(image=ci, text="")
        except Exception:  # noqa: BLE001
            pass
        self._geom_clear_results()

    def _geom_auto(self):
        if self.kind != "road":
            return self.app.toast("Для ЖД разметьте путь вручную")
        path = self.photo.effective()[0]
        if not path:
            return self.app.toast("Сначала выберите фото")
        self.geom_auto.configure(state="disabled")
        self.geom_lbl.configure(text="Смотрю дорогу… загружаю модель сегментации", text_color=C["mute"])

        def work():
            try:
                res = road_geom.analyze_photo(path)
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("геометрия дороги")
                res = {"ok": False, "error": str(e)[:200]}
            self.app.events.put(("call", lambda: self._geom_auto_done(res)))

        threading.Thread(target=work, daemon=True, name="road-geom").start()

    def _geom_auto_done(self, res):
        self.geom_auto.configure(state="normal")
        if not res.get("ok"):
            self.geom_lbl.configure(text="Не получилось: " + (res.get("error") or "дорога не найдена"),
                                    text_color=C["mute"])
            return
        self.geom_curve = res["curve"]
        self.geom_points = res.get("points") or []
        self.geom_lbl.configure(
            text=f"Изгиб: {res['label']} · {res['turn_deg']:+.0f}° · "
                 f"уверенность {res['confidence'] * 100:.0f}%",
            text_color=C["text"])
        try:
            im = res["overlay"]
            im.thumbnail((640, 360))
            ci = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
            self._geom_img = ci
            self.geom_preview.configure(image=ci, text="")
        except Exception:  # noqa: BLE001
            pass
        self._geom_clear_results()

    def _geom_clear_results(self):
        for w in self.geom_results.winfo_children():
            w.destroy()

    def _geom_match(self):
        if self.geom_match_btn.cget("state") == "disabled":
            return
        try:
            lat, lon = _latlon(self.latlon.get())
        except ValueError:
            pt = (self.app.sess or {}).get("point")
            if not pt:
                return self.app.toast("Введите точку или возьмите её из анализа")
            lat, lon = float(pt["lat"]), float(pt["lon"])
        try:
            radius = float(self.radius.get().replace(",", "."))
        except ValueError:
            radius = 5.0
        curve = self.geom_curve
        kind = self.kind
        self.geom_match_btn.configure(state="disabled")
        self.geom_lbl.configure(text="Ищу похожие участки в OpenStreetMap… (радиус до 1 км)",
                                text_color=C["mute"])

        def work():
            try:
                rows = geom_match.match(
                    lat, lon, radius, kind, curve, limit=15,
                    surface=self.surface_key if kind == "road" else None,
                    road_type=self.type_key if kind == "road" else None,
                    signals=(self.rail_counts or {}).get("signals") if kind == "rail" else None,
                    switches=(self.rail_counts or {}).get("switches") if kind == "rail" else None,
                    with_elevation=True,
                )
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("похожие участки")
                rows = []
                self.app.events.put(("call", lambda e=e: self.geom_lbl.configure(
                    text="Ошибка поиска: " + str(e)[:160], text_color=C["mute"])))
            self.app.events.put(("call", lambda: self._geom_match_done(rows)))

        threading.Thread(target=work, daemon=True, name="geom-match").start()

    def _geom_match_done(self, rows):
        self.geom_match_btn.configure(state="normal")
        self._geom_clear_results()
        if not rows:
            self.geom_lbl.configure(text="Похожих участков не найдено. Увеличьте радиус.", text_color=C["mute"])
            return
        first = rows[0]["mid"]
        self.geom_lbl.configure(
            text=f"Найдено: {len(rows)} · ближайшая точка {first[0]:.6f}, {first[1]:.6f}",
            text_color=C["text"])
        for r in rows:
            c = T.card(self.geom_results)
            c.pack(fill="x", pady=(0, 6))
            T.label(c, f"{r['name']} · {r.get('type_ru', '')} · {r['curve_ru']}", 13, weight="bold").pack(
                anchor="w", padx=14, pady=(9, 1))
            dem = r.get("dem") or {}
            if dem.get("grade_pct") is not None:
                extra = f" · DEM: {dem['grade_pct']:+.1f}% ({dem.get('slope_ru', '')})"
            elif r.get("incline"):
                extra = f" · уклон: {r['incline']}"
            else:
                extra = " · уклон: нет данных"
            if self.kind == "rail":
                extra += f" · светофоры: {r.get('signals', 0)} · стрелки: {r.get('switches', 0)}"
            if r.get("why"):
                extra += " · совпало: " + ", ".join(r["why"])
            T.muted(c, f"{r['length_km']} км · {r['dist_km']} км от точки{extra}", 11,
                    wraplength=760).pack(anchor="w", padx=14)
            row = ctk.CTkFrame(c, fg_color="transparent")
            row.pack(anchor="w", padx=14, pady=(3, 9))
            la, lo = r["mid"]
            T.muted(row, f"{la:.6f}, {lo:.6f}", 11, mono=True).pack(side="left")
            T.button(row, "OpenStreetMap", lambda u=r["osm_url"]: T.open_url(u),
                     "quiet", width=130, height=24).pack(side="left", padx=8)
            T.button(row, "Карта", lambda u=r["map_url"]: T.open_url(u),
                     "quiet", width=70, height=24).pack(side="left")

    def _detect_rail(self):
        path = self.photo.effective()[0]
        if not path:
            self.app.toast("Сначала выберите фото")
            return
        if self.det_btn.cget("state") == "disabled":
            return
        self.det_btn.configure(state="disabled")
        self.det_status.configure(text="Ищу объекты…")
        self.det_preview.configure(image=None, text="")
        for w in self.det_list.winfo_children():
            w.destroy()
        threading.Thread(target=self._detect_work, args=(path,), daemon=True, name="rail-detect").start()

    def _detect_work(self, path):
        res = rail_detect.detect(path, conf=0.25, imgsz=640)
        self.app.events.put(("call", lambda: self._detect_done(path, res)))

    def _detect_done(self, path, res):
        self.det_btn.configure(state="normal")
        if res.get("error"):
            self.det_status.configure(text="Ошибка: " + res["error"][:150])
            return
        dets = res.get("detections") or []
        summ = rail_geom.summarize(dets)
        self.det_status.configure(text=summ["summary"] if dets else "Ничего не найдено")
        if dets:
            self.rail_counts = summ
            self.geom_lbl.configure(text="ЖД: " + summ["summary"], text_color=C["text"])
        if not dets:
            return
        try:
            from PIL import Image, ImageDraw
            with Image.open(path) as im0:
                im = im0.convert("RGB")
                W, H = im.size
                if not self.geom_curve:
                    cg = rail_geom.curve_from_detections(dets, W, H)
                    if cg:
                        self.geom_curve = cg["curve"]
                        self.geom_lbl.configure(
                            text=f"ЖД: {summ['summary']} · изгиб: {cg['label']} "
                                 f"({cg['turn_deg']:+.0f}°, по детекции)",
                            text_color=C["text"])
                im.thumbnail((620, 380))
                sc = im.width / max(1, W)
                draw = ImageDraw.Draw(im)
                for d in dets:
                    x0, y0, x1, y1 = (v * sc for v in d["box"])
                    draw.rectangle((x0, y0, x1, y1), outline=(124, 155, 255), width=2)
                    draw.text((x0 + 3, y0 + 2), f"{d['ru']} {d['conf'] * 100:.0f}%", fill=(232, 234, 240))
                img = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
            self.det_preview.configure(image=img, text="")
            self._det_img = img
        except Exception:  # noqa: BLE001
            self.app.log.exception("превью детектора ЖД")
        for d in dets[:30]:
            row = ctk.CTkFrame(self.det_list, fg_color="transparent")
            row.pack(fill="x", pady=1)
            T.label(row, d["ru"], 12).pack(side="left", padx=(4, 0))
            T.muted(row, f"{d['conf'] * 100:.0f}%", 11).pack(side="right", padx=4)

    def _recognize(self):
        path = self.photo.effective()[0]
        if not path:
            self.app.toast("Сначала выберите фото")
            return
        self.vision.configure(text="Смотрю фото…")
        cfg = self.app.cfg
        threading.Thread(target=lambda: self._vision_work(path, cfg), daemon=True).start()

    def _vision_work(self, path, cfg):
        try:
            md = netcfg.model_dir(cfg)
            probs = infra_vision.classify(path, self.kind, md)
        except Exception as e:  # noqa: BLE001
            self.app.events.put(("call", lambda e=e: self.vision.configure(text=f"Ошибка: {e}")))
            return
        types = {}
        if self.kind == "road":
            try:
                types = infra_vision.classify_type(path, md)
            except Exception:  # noqa: BLE001
                self.app.log.exception("тип дороги по CLIP")
        self.app.events.put(("call", lambda p=probs, t=types: self._vision_done(p, t)))

    def _vision_done(self, probs, types=None):
        top = max(probs, key=probs.get)
        self.surface_key = {"Твёрдое покрытие": "hard", "Грунт": "ground",
                            "Снег": "snow", "Лёд": "ice"}.get(top)
        if top in self.presets:
            self.preset.set(top)
        txt = ", ".join(f"{k} {v * 100:.0f}%" for k, v in sorted(probs.items(), key=lambda x: -x[1])[:3])
        if types:
            ttop = max(types, key=types.get)
            self.type_key = infra_vision.TYPE_KEYS.get(ttop)
            txt += f" · тип: {ttop}"
        self.vision.configure(text="ИИ: " + txt)

    def render(self):
        self.photo.refresh()

    def _from_point(self):
        pt = (self.app.sess or {}).get("point")
        if pt:
            self.latlon.delete(0, "end")
            self.latlon.insert(0, f"{pt['lat']:.6f}, {pt['lon']:.6f}")
        else:
            self.app.toast("На «Анализе» нет подтверждённой точки")

    def _run(self):
        if self.running:
            return
        try:
            lat, lon = _latlon(self.latlon.get())
            radius = float(self.radius.get().replace(",", "."))
        except ValueError as e:
            self.status.configure(text=str(e))
            return
        self.running = True
        self.cancel = threading.Event()
        self.go.configure(state="disabled")
        self.stop.configure(state="normal")
        self.prog.set(0)
        self.status.configure(text="Запрашиваю OpenStreetMap…")
        for w in self.results.winfo_children():
            w.destroy()
        threading.Thread(target=self._work, args=(lat, lon, radius, self.preset.get(), self.cancel),
                         daemon=True).start()

    def _stop(self):
        if self.cancel is not None:
            self.cancel.set()

    def _work(self, lat, lon, radius, preset, cancel):
        try:
            fn = infra_search.roads if self.kind == "road" else infra_search.rail
            rows = fn(lat, lon, radius_km=radius, preset=preset, cancel=cancel)
        except Exception as e:  # noqa: BLE001
            log.exception("инфраструктура")
            self.app.events.put(("call", lambda e=e: self._failed(str(e))))
            return
        self.app.events.put(("call", lambda: self._done(lat, lon, rows)))

    def _failed(self, text):
        self.running = False
        self.cancel = None
        self.go.configure(state="normal")
        self.stop.configure(state="disabled")
        self.status.configure(text=f"Ошибка: {text[:300]}")

    def _done(self, lat, lon, rows):
        self.running = False
        self.cancel = None
        self.go.configure(state="normal")
        self.stop.configure(state="disabled")
        self.prog.set(1.0)
        self.rows = list(rows)
        self.status.configure(text=f"Найдено: {len(rows)}")
        for w in self.results.winfo_children():
            w.destroy()
        if not rows:
            T.muted(self.results, "Ничего не найдено. Увеличьте радиус.", 12).pack(anchor="w", pady=8)
            return
        cols = 2 if (self.results.winfo_width() or 900) >= 820 else 1
        for i in range(cols):
            self.results.grid_columnconfigure(i, weight=1, uniform="res")
        for i, r in enumerate(rows[:100]):
            c = T.card(self.results)
            c.grid(row=i // cols, column=i % cols, sticky="nsew", padx=(0 if i % cols == 0 else 6, 0), pady=(0, 6))
            head = ctk.CTkFrame(c, fg_color="transparent")
            head.pack(fill="x", padx=16, pady=(10, 1))
            T.label(head, r["name"], 14, weight="bold", wraplength=300).pack(side="left", anchor="w")
            T.label(head, f"{r['dist_km']} км", 12, C["accent"], weight="bold").pack(side="right", anchor="e")
            coord = ctk.CTkFrame(c, fg_color="transparent")
            coord.pack(fill="x", padx=16, pady=(4, 2))
            T.label(coord, f"{r['lat']:.6f}, {r['lon']:.6f}", 14, C["text"], weight="bold",
                    mono=True).pack(side="left")
            T.button(coord, "Копировать", lambda la=r["lat"], lo=r["lon"]: self._copy_coords(la, lo),
                     "quiet", width=96, height=24).pack(side="right")
            tags = " · ".join(f"{k}={v}" for k, v in list(r["tags"].items())[:7])
            T.muted(c, tags or "без тегов", 11, wraplength=320).pack(anchor="w", padx=16)
            row = ctk.CTkFrame(c, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=(4, 10))
            T.button(row, "OpenStreetMap", lambda la=r["lat"], lo=r["lon"]: T.open_url(osm.osm_url(la, lo)),
                     "quiet", width=130, height=24).pack(side="left")
            T.button(row, "Google", lambda la=r["lat"], lo=r["lon"]: T.open_url(osm.gmaps_url(la, lo)),
                     "quiet", width=76, height=24).pack(side="left", padx=6)


    def _copy_coords(self, lat, lon):
        try:
            self.clipboard_clear()
            self.clipboard_append(f"{lat:.6f}, {lon:.6f}")
            self.update_idletasks()
            self.app.toast("Координаты скопированы")
        except Exception as e:  # noqa: BLE001
            self.app.toast(str(e)[:120])

class RoadPage(InfraPage):
    kind = "road"
    title_text = "Дорога и ЖД"
    presets = tuple(infra_search.ROAD_PRESETS)
    note_text = ("Дороги, мосты, железнодорожные пути, станции и переезды в OpenStreetMap вокруг точки. "
                 "«Определить тип по фото» — подсказка по снимку (покрытие/тип), не координаты. "
                 "«Найти объекты ЖД» — отдельное распознавание рельсов, стрелок и платформ.")
    kinds = {"Дорога": "road", "ЖД": "rail"}
