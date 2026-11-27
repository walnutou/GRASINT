"""Страница «Terrain»: сопоставляет карту со снимками со спутника (нейросеть GeoRSCLIP)."""
import re
import threading
from datetime import datetime, timedelta, timezone
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image

from core import (contrail, flight_match, landmark_loc, peaks, mount_seg, netcfg, osm, regions, relief_atlas, satscan,
                  skyline, soil, structure_fit, sun, terrain, vegetation, water)
from .mark_tool import MarkTool
from .photo_drop import PhotoDrop
from . import inputs
from . import theme as T
from .theme import C, PAD


class _Stopped(Exception):
    """Пользователь нажал «Стоп» на шаге, который не умеет отменяться сам (например, GeoCLIP)."""


def parse_latlon(text):
    nums = re.findall(r"-?\d+(?:[.,]\d+)?", text or "")
    if len(nums) < 2:
        return None
    try:
        la, lo = float(nums[0].replace(",", ".")), float(nums[1].replace(",", "."))
    except ValueError:
        return None
    return (la, lo) if -90 <= la <= 90 and -180 <= lo <= 180 else None


def _compass(deg):
    names = ["С", "СВ", "В", "ЮВ", "Ю", "ЮЗ", "З", "СЗ"]
    return names[int((deg % 360 + 22.5) // 45) % 8]


class _Block:
    """Кнопки запуска, полоса хода и результаты одного блока страницы."""

    def __init__(self, parent, page, mode, go_text):
        self.mode = mode
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(2, 6))
        self.go = T.button(row, go_text, lambda: page._run(mode), "primary", width=230, height=40)
        self.go.pack(side="left")
        self.stop = T.button(row, "Стоп", page._stop, "ghost", width=90, height=40)
        self.stop.pack(side="left", padx=8)
        self.stop.configure(state="disabled")
        self.prog = T.progress(parent, 520)
        self.prog.set(0)
        self.prog.pack(anchor="w", padx=18, pady=(4, 2))
        self.stat = T.muted(parent, "", 12, wraplength=740)
        self.stat.pack(anchor="w", padx=18, pady=(0, 4))
        self.res = ctk.CTkFrame(parent, fg_color="transparent")
        self.res.pack(fill="x", padx=14, pady=(0, 10))


class TerrainPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        self.cancel = None
        self.running = False
        self.active = "sat"
        self.blocks = {}
        self.tr_verdict = None          # вердикт по рельефу фото (terrain.verdict); читает вкладка «Солнце»
        self.tr_tz = ctk.StringVar(value="")
        self.tr_list = None
        self.tr_where_lbl = None
        self._imgs = []
        T.title(self.body, "Местность")
        # ---- фото ----
        c0 = T.card(self.body)
        c0.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c0, "Фото", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        self.pick = PhotoDrop(c0, self.app, self._photo_changed)
        self.pick.pack(fill="x", padx=18, pady=(8, 6))
        c0.paste_handler = self.pick.paste_image
        self.seen = T.muted(c0, "", 12, wraplength=780)
        self.seen.pack(anchor="w", padx=18, pady=(0, 14))

        # ---- блок: земля / почва ----
        c0s = T.card(self.body)
        c0s.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c0s, "Земля / почва — приблизительно", 14, weight="bold").pack(
            anchor="w", padx=18, pady=(14, 2))
        T.muted(c0s, "Укажите точку на земле. Подсказка мягкая: если почва не подходит, регионы из других "
                     "блоков не исключаются.", 11, wraplength=760, justify="left").pack(
            anchor="w", padx=18, pady=(0, 6))
        rsoil = ctk.CTkFrame(c0s, fg_color="transparent")
        rsoil.pack(fill="x", padx=18, pady=(0, 4))
        T.button(rsoil, "Указать землю на фото…", self._soil_pick, "ghost", width=210).pack(side="left")
        T.button(rsoil, "Сбросить", self._soil_reset, "quiet", width=90).pack(side="left", padx=8)
        self.soil_lbl = T.muted(c0s, "точка земли не указана", 12, wraplength=760)
        self.soil_lbl.pack(anchor="w", padx=18, pady=(0, 2))
        self.soil_pt = None
        self.blocks["soil"] = _Block(c0s, self, "soil", "Определить по земле")
        self.blocks["soil"].go.configure(state="disabled")

        # ---- блок: только местность ----
        c0t = T.card(self.body)
        c0t.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c0t, "Местность по фото", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        self.blocks["tr"] = _Block(c0t, self, "tr", "Определить местность")

        # ---- растения ----
        c0p = T.card(self.body)
        c0p.pack(fill="x", padx=PAD, pady=(0, 12))
        hp = ctk.CTkFrame(c0p, fg_color="transparent")
        hp.pack(fill="x", padx=18, pady=(14, 2))
        T.label(hp, "Растения", 14, weight="bold").pack(side="left")
        T.button(hp, "Справочник и ареалы", lambda: self.app.goto("plants"),
                 "quiet", width=190).pack(side="right")
        rp = ctk.CTkFrame(c0p, fg_color="transparent")
        rp.pack(fill="x", padx=18, pady=(4, 4))
        self.plant_q = ctk.StringVar()
        self.plant_q.trace_add("write", lambda *_: self._plant_filter())
        pq = T.entry(rp, 420, textvariable=self.plant_q, placeholder_text="поиск по названию или латыни…")
        inputs.name(pq, max_len=40)
        pq.pack(side="left")
        T.button(rp, "Снять", self._plant_clear, "quiet", width=80).pack(side="left", padx=8)
        self.plant_active = T.muted(c0p, "", 12, wraplength=760)
        self.plant_active.pack(anchor="w", padx=18, pady=(0, 4))
        self.plant_list = ctk.CTkScrollableFrame(c0p, fg_color="transparent", height=170,
                                                 scrollbar_button_color=C["line"],
                                                 scrollbar_button_hover_color=C["idle"])
        self.plant_list.pack(fill="x", padx=18, pady=(0, 12))
        self._plant_filter()

        # ---- где ----
        c1 = T.card(self.body)
        c1.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c1, "Центр поиска", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        r1 = ctk.CTkFrame(c1, fg_color="transparent")
        r1.pack(fill="x", padx=18, pady=(8, 14))
        self.center = T.entry(r1, 330, placeholder_text="широта, долгота или название города (Москва)")
        self.center.pack(side="left")
        T.button(r1, "Найти город", self._find_city, "ghost", width=120).pack(side="left", padx=(8, 0))
        T.button(r1, "Точка из анализа", self._from_point, "ghost", width=150).pack(side="left", padx=8)
        self.center.bind("<Return>", lambda _e: self._find_city())
        r1b = ctk.CTkFrame(c1, fg_color="transparent")
        r1b.pack(fill="x", padx=18, pady=(0, 14))
        T.button(r1b, "Страна, область, круг на карте…", self._where, "ghost", width=260).pack(side="left")
        self.where_lbl = T.muted(r1b, "не выбрано", 12, wraplength=420)
        self.where_lbl.pack(side="left", padx=10)
        T.button(r1b, "Сбросить", self._where_reset, "quiet", width=90).pack(side="left")
        self.where = {}

        # ---- блок: спутник ----
        c2 = T.card(self.body)
        c2.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c2, "Спутниковые снимки", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        r2 = ctk.CTkFrame(c2, fg_color="transparent")
        r2.pack(fill="x", padx=18, pady=(8, 4))
        self.rad_lbl = T.muted(r2, "Радиус: 3 км", 12, width=110)
        self.rad_lbl.pack(side="left")
        self.rad = T.slider(r2, 1, 30, 29, self._rad_changed, 260)
        self.rad.set(3)
        self.rad.pack(side="left", padx=(0, 14))
        self.cell_lbl = T.muted(r2, "", 12)
        self.cell_lbl.pack(side="left")
        r3 = ctk.CTkFrame(c2, fg_color="transparent")
        r3.pack(fill="x", padx=18, pady=(6, 4))
        self.preset = ctk.StringVar(value=satscan.AUTO)
        T.option_menu(r3, [satscan.AUTO] + list(satscan.PRESETS), self.preset,
                      lambda v: self._preset_changed(), 330).pack(side="left")
        self.q = T.entry(c2, 640, placeholder_text="своё описание по-английски, например: a satellite image of a red running track")
        self.q.pack(anchor="w", padx=18, pady=(6, 4))
        r4 = ctk.CTkFrame(c2, fg_color="transparent")
        r4.pack(fill="x", padx=18, pady=(10, 10))
        T.muted(r4, "Показать", 12).pack(side="left")
        self.top = ctk.StringVar(value="5")
        T.option_menu(r4, ["3", "5"], self.top, None, 70).pack(side="left", padx=(8, 18))
        T.muted(r4, "Масштаб снимков", 12).pack(side="left")
        self.zoom = ctk.StringVar(value="17")
        T.option_menu(r4, ["16", "17", "18"], self.zoom, lambda v: self._rad_changed(), 70).pack(side="left", padx=(8, 18))
        self.multi = ctk.BooleanVar(value=False)
        T.switch(r4, "Искать мелкие объекты (дольше)", self.multi).pack(side="left")
        self.blocks["sat"] = _Block(c2, self, "sat", "Искать по спутнику")

        # ---- блок: вода ----
        c2w = T.card(self.body)
        c2w.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c2w, "Вода и берег — автоматически", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        rw = ctk.CTkFrame(c2w, fg_color="transparent")
        rw.pack(fill="x", padx=18, pady=(8, 4))
        self.wt_lbl = T.muted(rw, "Радиус: 10 км", 12, width=110)
        self.wt_lbl.pack(side="left")
        self.wt_rad = T.slider(rw, 2, 30, 28, lambda v: self.wt_lbl.configure(text=f"Радиус: {round(self.wt_rad.get())} км"), 240)
        self.wt_rad.set(10)
        self.wt_rad.pack(side="left", padx=(0, 14))
        T.muted(rw, "Показать", 12).pack(side="left")
        self.wt_top = ctk.StringVar(value="5")
        T.option_menu(rw, ["3", "5"], self.wt_top, None, 70).pack(side="left", padx=(8, 0))
        rwe = ctk.CTkFrame(c2w, fg_color="transparent")
        rwe.pack(fill="x", padx=18, pady=(2, 0))
        T.muted(rwe, "Камера над водой, м", 12).pack(side="left")
        self.wt_eye = T.entry(rwe, 70, placeholder_text="2")
        inputs.integer(self.wt_eye, 0, 20, 2)
        self.wt_eye.pack(side="left", padx=8)
        self.wt_mask = T.muted(c2w, "После поиска здесь появится фото с маской воды.", 12, wraplength=780)
        self.wt_mask.pack(anchor="w", padx=18, pady=(4, 2))
        self.wt_cache = None
        self.blocks["wt"] = _Block(c2w, self, "wt", "Найти по воде")

        # ---- блок: горы ----
        c3 = T.card(self.body)
        c3.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c3, "Горы — по линии горизонта", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        r5 = ctk.CTkFrame(c3, fg_color="transparent")
        r5.pack(fill="x", padx=18, pady=(8, 4))
        self.mt_lbl = T.muted(r5, "Радиус: 10 км", 12, width=110)
        self.mt_lbl.pack(side="left")
        self.mt_rad = T.slider(r5, 2, 30, 28, self._mt_changed, 260)
        self.mt_rad.set(10)
        self.mt_rad.pack(side="left", padx=(0, 14))
        T.muted(r5, "Показать", 12).pack(side="left")
        self.mt_top = ctk.StringVar(value="5")
        T.option_menu(r5, ["3", "5"], self.mt_top, None, 70).pack(side="left", padx=(8, 0))
        r5a = ctk.CTkFrame(c3, fg_color="transparent")
        r5a.pack(fill="x", padx=18, pady=(2, 4))
        T.muted(r5a, "Высота места, м", 12).pack(side="left")
        self.mt_alt = T.entry(r5a, 90, placeholder_text="4700")
        inputs.integer(self.mt_alt, 0, 9000, 4)
        self.mt_alt.pack(side="left", padx=(8, 18))
        T.muted(r5a, "Фокусное (экв. 35 мм)", 12).pack(side="left")
        self.mt_f35 = T.entry(r5a, 80, placeholder_text="из EXIF")
        inputs.integer(self.mt_f35, 1, 2000, 4)
        self.mt_f35.pack(side="left", padx=8)
        T.muted(r5a, "Камера над землёй, м", 12).pack(side="left", padx=(10, 0))
        self.mt_eye = T.entry(r5a, 70, placeholder_text="2")
        inputs.integer(self.mt_eye, 0, 10, 2)
        self.mt_eye.pack(side="left", padx=8)
        r5b = ctk.CTkFrame(c3, fg_color="transparent")
        r5b.pack(fill="x", padx=18, pady=(2, 4))
        T.button(r5b, "Линия гор на фото…", self._mt_line, width=200).pack(side="left")
        self.mt_line_lbl = T.muted(r5b, "по умолчанию горы ищет нейросеть сама", 12)
        self.mt_line_lbl.pack(side="left", padx=10)
        T.button(r5b, "Сбросить линию", self._mt_reset, "quiet", width=140).pack(side="left")
        self.mt_line = None
        self.blocks["mt"] = _Block(c3, self, "mt", "Найти по горам")

        # ---- блок: следы самолётов ----
        c4 = T.card(self.body)
        c4.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c4, "Следы самолётов", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        r6 = ctk.CTkFrame(c4, fg_color="transparent")
        r6.pack(fill="x", padx=18, pady=(8, 4))
        T.button(r6, "Найти след на фото", self._fl_detect, width=190).pack(side="left")
        T.button(r6, "Провести линию вручную…", self._fl_line, "ghost", width=210).pack(side="left", padx=8)
        T.button(r6, "Отметить самолёт…", self._fl_head, "ghost", width=170).pack(side="left")
        self.fl_lbl = T.muted(c4, "след не задан", 12, wraplength=760)
        self.fl_lbl.pack(anchor="w", padx=18, pady=(2, 2))
        self.fl_img = ctk.CTkLabel(c4, text="")      # показывается только когда есть картинка следа
        r7 = ctk.CTkFrame(c4, fg_color="transparent")
        r7.pack(fill="x", padx=18, pady=(6, 2))
        T.muted(r7, "Время съёмки (местное)", 12).pack(side="left")
        self.fl_time = T.entry(r7, 170, placeholder_text="2026-10-28 14:35")
        inputs.datetime(self.fl_time)
        self.fl_time.pack(side="left", padx=(8, 12))
        T.muted(r7, "Пояс UTC", 12).pack(side="left")
        self.fl_tz = ctk.StringVar(value="UTC+3")
        T.option_menu(r7, inputs.tz_values(), self.fl_tz, None, 110).pack(side="left", padx=(8, 12))
        T.muted(r7, "Азимут камеры °", 12).pack(side="left")
        self.fl_head_e = T.entry(r7, 80, placeholder_text="из EXIF")
        inputs.integer(self.fl_head_e, 0, 360, 3)
        self.fl_head_e.pack(side="left", padx=8)
        r7b = ctk.CTkFrame(c4, fg_color="transparent")
        r7b.pack(fill="x", padx=18, pady=(2, 2))
        T.muted(r7b, "Наклон камеры вверх °", 12).pack(side="left")
        self.fl_pitch = T.entry(r7b, 80, placeholder_text="0")
        inputs.integer(self.fl_pitch, -90, 90, 3)
        self.fl_pitch.pack(side="left", padx=8)
        r8 = ctk.CTkFrame(c4, fg_color="transparent")
        r8.pack(fill="x", padx=18, pady=(6, 2))
        self.fl_rad_lbl = T.muted(r8, "Радиус: 30 км", 12, width=110)
        self.fl_rad_lbl.pack(side="left")
        self.fl_rad = T.slider(r8, 5, 150, 29, lambda v: self.fl_rad_lbl.configure(text=f"Радиус: {round(self.fl_rad.get())} км"), 240)
        self.fl_rad.set(30)
        self.fl_rad.pack(side="left", padx=(0, 14))
        T.muted(r8, "Треки", 12).pack(side="left")
        self.fl_src = ctk.StringVar(value="CSV-файл")
        T.option_menu(r8, ["CSV-файл", "OpenSky (аккаунт)"], self.fl_src, None, 170).pack(side="left", padx=8)
        r9 = ctk.CTkFrame(c4, fg_color="transparent")
        r9.pack(fill="x", padx=18, pady=(2, 2))
        T.button(r9, "Выбрать CSV с треками…", self._fl_csv, "ghost", width=210).pack(side="left")
        self.fl_csv_lbl = T.muted(r9, "файл не выбран", 12)
        self.fl_csv_lbl.pack(side="left", padx=10)
        self.fl_csv = []
        self.fl_det = None
        self.fl_head_pt = None
        self.fl_quarters = ctk.BooleanVar(value=True)
        T.switch(c4, "Называть районы по трассе (Nominatim, медленнее)", self.fl_quarters).pack(anchor="w", padx=18, pady=(4, 0))
        self.blocks["fl"] = _Block(c4, self, "fl", "Сверить с рейсами")
        self._net_cards = [c1, c2, c2w, c3, c4]

        # блок «Здание» убран: точности он не давал
        self.lm_building = None
        self.marks = None
        self._rad_changed()
        self._preset_changed()

    # ---------------------------------------------------------------- поля ----
    def _rad_changed(self, _v=None):
        km = round(self.rad.get())
        self.rad_lbl.configure(text=f"Радиус: {km} км")
        try:
            z = int(self.zoom.get())
        except ValueError:
            z = 17
        la = (parse_latlon(self.center.get()) or (55.0, 0.0))[0]
        cells, step = satscan.grid_cells(la, 0.0, km, z, 320)
        tone = C["warn"] if len(cells) > satscan.MAX_CELLS else C["mute"]
        self.cell_lbl.configure(text=f"≈ {len(cells)} клеток по {step:.0f} м", text_color=tone)

    def _mt_changed(self, _v=None):
        self.mt_lbl.configure(text=f"Радиус: {round(self.mt_rad.get())} км")

    def _plant_filter(self):
        if not hasattr(self, "plant_list"):
            return
        for w in self.plant_list.winfo_children():
            w.destroy()
        q = self.plant_q.get().strip().lower() if hasattr(self, "plant_q") else ""
        items = vegetation.search(q) if q else vegetation.load()
        for p in items[:40]:
            row = ctk.CTkFrame(self.plant_list, fg_color="transparent")
            row.pack(fill="x", pady=1)
            T.label(row, p.get("name", p.get("id", "")), 12).pack(side="left", padx=(6, 0))
            pid = p.get("id")
            T.button(row, "Выбрать", lambda pid=pid: self._plant_choose(pid), "quiet", width=80,
                     height=24).pack(side="right")
        active = (self.app.pre or {}).get("plant") or ""
        p = vegetation.by_id(active) if active else None
        self.plant_active.configure(text=f"Активно: {p['name']}" if p else "Растение не выбрано")

    def _plant_choose(self, pid):
        self.app.set_pre(plant=pid or "")
        self._plant_filter()

    def _plant_clear(self):
        self._plant_choose("")

    def _soil_pick(self):
        photo = self._photo()
        if not photo:
            return self.app.toast("Сначала выберите фото")
        tool = MarkTool(
            self.app, photo, self._soil_picked, lambda p: [], None,
            line=False, nmin=1, title="Укажите землю",
            hint="Один клик по участку земли/почвы. Берите ровный участок без травы, асфальта и построек, "
                 "если хотите оценить именно почву.",
        )
        try:
            tool.auto_btn.pack_forget()
        except Exception:
            pass

    def _soil_picked(self, pts, W, H):
        self.soil_pt = (pts[0][0], pts[0][1], W, H)
        self.blocks["soil"].go.configure(state="normal")
        self.soil_lbl.configure(text="Точка земли указана — определяю…", text_color=C["mute"])
        self.after(100, lambda: self._run("soil"))

    def _soil_reset(self):
        self.soil_pt = None
        self.soil_lbl.configure(text="точка земли не указана", text_color=C["mute"])
        b = self.blocks.get("soil")
        if b:
            b.go.configure(state="disabled")
        if b:
            self._clear(b)

    def _run_soil(self):
        photo = self._photo()
        if not photo:
            return self.app.toast("Сначала выберите фото")
        if not self.soil_pt:
            return self.app.toast("Сначала укажите точку земли на фото")
        self.running, self.active = True, "soil"
        self.cancel = threading.Event()
        b = self.blocks["soil"]
        for x in self.blocks.values():
            x.go.configure(state="disabled")
            x.stop.configure(state="disabled")
        b.stop.configure(state="normal")
        self._clear(b)
        b.stat.configure(text="Смотрю землю…", text_color=C["mute"])
        model_dir = netcfg.model_dir(self.app.cfg)
        point = (self.soil_pt[0], self.soil_pt[1])
        cancel = self.cancel

        def ui(fn):
            self.app.events.put(("call", fn))

        def work():
            try:
                res = soil.analyze(photo, point, model_dir, cancel=cancel)
                if cancel.is_set():
                    ui(lambda: self._done("soil", None, "Остановлено"))
                else:
                    ui(lambda: self._done("soil", res, None))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("земля по фото")
                ui(lambda e=e: self._done("soil", None, str(e)[:200]))
        threading.Thread(target=work, daemon=True, name="soil").start()

    def _show_soil(self, b, res):
        for w in b.res.winfo_children():
            w.destroy()
        card = T.card(b.res)
        card.pack(fill="x", pady=(0, 8))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=14)
        try:
            im = res["crop"].resize((220, 220), Image.Resampling.LANCZOS)
            ci = ctk.CTkImage(light_image=im, dark_image=im, size=(220, 220))
            self._imgs.append(ci)
            ctk.CTkLabel(row, text="", image=ci).pack(side="left", padx=(0, 16))
        except Exception:
            pass
        col = ctk.CTkFrame(row, fg_color="transparent")
        col.pack(side="left", fill="both", expand=True)
        T.label(col, "Похоже на: " + res["label"], 15, C["text"], weight="bold").pack(anchor="w")
        T.muted(col, f"уверенность {res['p'] * 100:.0f}%"
                    + ("" if res["sure"] else " · неуверенно"), 11).pack(anchor="w", pady=(2, 8))
        T.label(col, "Где такая земля встречается", 11, C["text"], weight="bold").pack(anchor="w")
        T.muted(col, res["regions"], 12, wraplength=520, justify="left").pack(anchor="w", pady=(2, 8))
        if res.get("alternatives"):
            T.muted(col, "Другие варианты: " + ", ".join(
                f"{n} {p * 100:.0f}%" for n, p in res["alternatives"]), 11,
                wraplength=520, justify="left").pack(anchor="w", pady=(0, 8))
        T.muted(col, "Это приблизительная подсказка. Если земля не подходит — регион не исключаем.",
                11, wraplength=520, justify="left").pack(anchor="w")

    def _photo_changed(self):
        self.seen.configure(text="")
        self.tr_verdict = None

    def _photo(self):
        return self.pick.effective()[0]

    def _preset_changed(self):
        if self.preset.get().startswith("Своё"):
            self.q.focus_set()

    def _set_center(self, pt):
        txt = f"{pt['lat']:.5f}, {pt['lon']:.5f}"
        self.center.delete(0, "end")
        self.center.insert(0, txt)
        self._auto_center = txt
        self._rad_changed()

    def _find_city(self):
        txt = self.center.get().strip()
        if not txt or parse_latlon(txt):
            return self.app.toast("Впишите название города" if not txt else "Это уже координаты")

        def work():
            try:
                from core import geocode
                r = geocode.find_city(txt, self.app.gaz)
            except Exception as e:  # noqa: BLE001
                r, err = None, str(e)[:100]
            else:
                err = ""

            def ui():
                if not r:
                    return self.app.toast("Город не найден" + (f": {err}" if err else ""))
                self._set_center({"lat": r["lat"], "lon": r["lon"]})
                self.app.toast(f"{r['label']}: {r['lat']:.4f}, {r['lon']:.4f}")
            self.app.events.put(("call", ui))
        threading.Thread(target=work, daemon=True).start()

    def _where(self):
        from .region_picker_overlay import RegionPickerOverlay
        self.app.show_overlay(RegionPickerOverlay, pre=self.where, on_apply=self._where_done)

    def _where_reset(self):
        self.where = {}
        self.where_lbl.configure(text="не выбрано")
        self._tr_where_refresh()

    def _tr_where_refresh(self):
        lbl = self.tr_where_lbl
        if lbl is None:
            return
        try:
            lbl.configure(text=regions.describe(self.where, self.app.gaz) if self.where else "не ограничено")
        except Exception:  # noqa: BLE001  — блок результатов уже пересоздан
            self.tr_where_lbl = None

    def get_relief_verdict(self):
        """Для вкладки «Солнце»: вердикт по рельефу фото, только если нейросеть уверена. Иначе None."""
        v = self.tr_verdict
        return v if v and v.get("sure") else None

    def _where_done(self, codes, area, city="", country=None):
        self.where = {"regions": codes, "area": area, "city": city, "country": country}
        self.where_lbl.configure(text=regions.describe(self.where, self.app.gaz))
        self._tr_where_refresh()
        if area:                                  # круг на карте: центр и радиус подставляются сами
            self._set_center({"lat": area["lat"], "lon": area["lon"]})
            km = max(1, min(30, int(area["km"])))
            self.mt_rad.set(max(2, km))
            self._mt_changed()
            self.rad.set(km)
            self._rad_changed()

    def _where_centers(self, limit=6):
        """Центры поиска из выбранных страны/областей: самые людные города, не ближе 60 км друг к другу. Для круга — его центр."""
        w = self.where
        gaz = self.app.gaz
        if not w:
            return []
        if w.get("area"):
            return [(w["area"]["lat"], w["area"]["lon"])]
        if gaz is None or not (w.get("regions") or w.get("country")):
            return []
        from core import regions
        ok, _iso = regions.make_filter(w, gaz)
        pool = gaz.cities.get(w["country"], []) if w.get("country") else getattr(gaz, "_all", [])
        out = []
        for c in sorted(pool, key=lambda c: -c["pop"]):
            if ok and not ok(c):
                continue
            if all(abs(c["lat"] - o[0]) * 111 > 60 or abs(c["lon"] - o[1]) * 111 * 0.6 > 60 for o in out):
                out.append((c["lat"], c["lon"]))
            if len(out) >= limit:
                break
        return out

    def _from_point(self):
        pt = (self.app.sess or {}).get("point")
        if not pt:
            return self.app.toast("На вкладке «Анализ» ещё нет точки")
        self._set_center(pt)

    def apply_offline(self):
        off = bool(self.app.cfg.get("offline"))
        for card in getattr(self, "_net_cards", []):
            if off:
                card.pack_forget()
            elif not card.winfo_manager():
                card.pack(fill="x", padx=PAD, pady=(0, 12))

    def render(self):
        self.apply_offline()
        self.pick.refresh()
        cur = self.center.get().strip()
        pt = (self.app.sess or {}).get("point")
        if pt and (not cur or cur == getattr(self, "_auto_center", None)):     # своё значение не затираем
            self._set_center(pt)

    def start_for(self, label):
        """Запуск из Analysis («Местность» + тип): центр — точка анализа, цель — выбранный тип."""
        pt = (self.app.sess or {}).get("point")
        if pt:
            self._set_center(pt)
        self.pick.refresh()
        if label == "Горы":
            self.after(200, lambda: self._run("mt"))
        else:
            self.preset.set(label)
            self._preset_changed()
            self.after(200, lambda: self._run("sat"))

    def _clear(self, b):
        for w in b.res.winfo_children():
            w.destroy()
        b.stat.configure(text="")
        b.prog.set(0)

    # --------------------------------------------------------------- запуск ----
    def _say(self, msg, frac=None):
        b = self.blocks[self.active]

        def ui():
            if not self.running:
                return
            if self.cancel is not None and self.cancel.is_set():
                return          # не затираем «Останавливаю…» запоздавшим ходом работы
            b.stat.configure(text=msg, text_color=C["mute"])
            if frac is not None:
                b.prog.set(max(0.0, min(1.0, frac)))
        self.app.events.put(("call", ui))


    def _auto_centers(self, photo, cfg):
        """Центры поиска без указанного места: GPS из EXIF, иначе самые вероятные места по GeoCLIP (до трёх, не ближе 80 км)."""
        pt = (self.app.sess or {}).get("point")
        if pt and pt.get("lat") is not None:
            return [(pt["lat"], pt["lon"])], "Центр взят из точки анализа."
        try:
            from core import exif
            g = exif.read(photo, cfg.get("exiftool_path", "")).gps
            if g and g.get("lat") is not None:
                return [(g["lat"], g["lon"])], "Центр взят из GPS снимка."
        except Exception:  # noqa: BLE001
            pass
        self._say("Центр не указан: прикидываю регион по фото (GeoCLIP)…", 0.01)
        if self.cancel is not None and self.cancel.is_set():
            raise _Stopped()
        out = self.app.get_locator().predict(photo, top_k=10)
        if self.cancel is not None and self.cancel.is_set():
            raise _Stopped()
        cs = []
        for p in out.get("candidates", []):
            if all(abs(p["lat"] - c[0]) * 111 > 80 or abs(p["lon"] - c[1]) * 111 * 0.6 > 80 for c in cs):
                cs.append((p["lat"], p["lon"]))
            if len(cs) >= 3:
                break
        if not cs:
            raise RuntimeError("Не удалось прикинуть регион по фото: укажите центр поиска.")
        return cs, "Центры поиска выбраны по фото (GeoCLIP), это догадка: если регион другой, укажите центр вручную."

    def _wt_photo(self, path, cfg):
        """Вода на фото разбирается один раз на файл: маска, тип и линия берега переиспользуются."""
        import os
        key = (path, os.path.getmtime(path))
        c = getattr(self, "wt_cache", None)
        if c and c[0] == key:
            return c[1]
        ph = water.analyze_photo(path, self._say, cfg.get("device", "cpu"), netcfg.model_dir(cfg), cancel=self.cancel)
        self.wt_cache = (key, ph)
        self.app.events.put(("call", lambda: self.wt_mask.configure(
            text=f"На фото: {water.TYPE_NAMES.get(ph['type'], 'вода')}, островов: {ph['islands']}. "
                 f"Синим показана вода, зелёным — линия воды.")))
        return ph

    def _ridge(self, path, say):
        """Горы на фото ищутся один раз на файл: окно разметки и поиск пользуются одним результатом."""
        import os
        key = (path, os.path.getmtime(path))
        c = getattr(self, "_ridge_cache", None)
        if c and c[0] == key:
            return c[1]
        cfg = self.app.cfg
        r = mount_seg.ridge(path, say, cfg.get("device", "cpu"), netcfg.model_dir(cfg))
        self._ridge_cache = (key, r)
        return r

    def _auto_ridge(self, path):
        """Горы для окна разметки. Нейросеть работает на уменьшенной копии, а окно показывает оригинал: координаты
        переводятся в пиксели оригинала (иначе отметки сбиваются в левый верхний угол)."""
        from PIL import Image, ImageOps
        r = self._ridge(path, lambda m, f=None: None)
        pts, W, H = r[0], r[1], r[2]
        with Image.open(path) as im0:
            ow = ImageOps.exif_transpose(im0).width
        k = ow / float(W)
        return {"marks": [(x * k, y * k) for x, y in pts], "W": W, "H": H}

    def _mt_line(self):
        photo = self._photo()
        if not photo:
            return self.app.toast("Сначала выберите фото")
        MarkTool(self.app, photo, self._mt_line_done, self._auto_ridge, (self.mt_line or {}).get("src"), line=True)

    def _mt_line_done(self, pts, W, H):
        pts = sorted(pts)
        sc = min(1.0, 1000.0 / W)
        dense = []
        for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):         # между кликами ставим точки, чтобы линия была сплошной
            n = max(1, int((x1 - x0) * sc / 8))
            dense += [((x0 + (x1 - x0) * k / n) * sc, (y0 + (y1 - y0) * k / n) * sc) for k in range(n)]
        dense.append((pts[-1][0] * sc, pts[-1][1] * sc))
        self.mt_line = {"src": pts, "pts": [[x, y] for x, y in dense], "W": int(W * sc), "H": int(H * sc)}
        self.mt_line_lbl.configure(text=f"линия задана вручную ({len(pts)} точек)")

    def _mt_reset(self):
        self.mt_line = None
        self.mt_line_lbl.configure(text="по умолчанию горы ищет нейросеть сама")


    # ------------------------------------------------------- следы самолётов ----
    def _fl_exif(self, photo):
        try:
            from core import exif, heading
            r = exif.read(photo, self.app.cfg.get("exiftool_path", ""))
            return r, heading.parse_focal35(r.raw)
        except Exception:  # noqa: BLE001
            return None, None

    def _fl_detect(self):
        photo = self._photo()
        if not photo:
            return self.app.toast("Сначала выберите фото")
        self.fl_lbl.configure(text="Ищу след на небе…", text_color=C["mute"])
        cfg = self.app.cfg

        def work():
            try:
                res = contrail.detect(photo, lambda m, f=None: None, cfg.get("device", "cpu"), netcfg.model_dir(cfg))
                self.app.events.put(("call", lambda: self._fl_detected(res)))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("contrail")
                msg = (str(e).splitlines() or [e.__class__.__name__])[0][:200]
                self.app.events.put(("call", lambda: self.fl_lbl.configure(text=msg, text_color=C["bad"])))
        threading.Thread(target=work, daemon=True).start()

    def _fl_detected(self, res):
        self.fl_det = res
        if res["lines"]:
            ln = res["lines"][0]
            self.fl_line = (ln["p0"], ln["p1"])
            self.fl_lbl.configure(text=f"Найдено следов: {len(res['lines'])}, взят самый заметный (красный). Небо найдено: {res['sky_by']}. "
                                       f"Если выбран не тот или линия сбита, проведите её вручную.", text_color=C["mute"])
            self._fl_show(res.get("overlay"))
        else:
            self.fl_line = None
            self.fl_lbl.configure(text="Следа на небе не найдено. Если он на фото есть, проведите линию вручную (две точки по следу).",
                                  text_color=C["warn"])

    def _fl_show(self, path):
        if not path:
            return
        try:
            im = Image.open(path).convert("RGB")
            im.thumbnail((520, 340))
            ci = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
            self._imgs.append(ci)
            self.fl_img.configure(image=ci)
            self.fl_img.pack(anchor="w", padx=18, after=self.fl_lbl)
        except Exception:  # noqa: BLE001
            pass

    def _fl_line(self):
        photo = self._photo()
        if not photo:
            return self.app.toast("Сначала выберите фото")
        MarkTool(self.app, photo, self._fl_line_done, lambda p: [], None, line=True, nmin=2,
                 title="Проведите линию вдоль следа",
                 hint="Поставьте две точки: начало и конец следа (можно больше, возьмутся крайние по горизонтали). Правый клик по точке удаляет её.")

    def _fl_line_done(self, pts, W, H):
        self.fl_line = (tuple(pts[0]), tuple(pts[-1]))
        self.fl_det = self.fl_det or {"W": W, "H": H}
        self.fl_det["W"], self.fl_det["H"] = W, H
        self.fl_lbl.configure(text="Линия следа задана вручную.", text_color=C["mute"])

    def _fl_head(self):
        photo = self._photo()
        if not photo:
            return self.app.toast("Сначала выберите фото")
        MarkTool(self.app, photo, self._fl_head_done, lambda p: [], None, line=True, nmin=1,
                 title="Отметьте самолёт",
                 hint="Один клик по самолёту (головная точка следа). Если самолёта не видно, этот шаг не нужен.")

    def _fl_head_done(self, pts, W, H):
        self.fl_head_pt = tuple(pts[0])
        self.fl_lbl.configure(text="Самолёт отмечен: так место определится точнее (нужен азимут камеры).", text_color=C["mute"])

    def _fl_csv(self):
        fs = filedialog.askopenfilenames(title="CSV с треками рейсов", filetypes=[("CSV", "*.csv *.txt"), ("Все файлы", "*.*")])
        if not fs:
            return
        tr, errs = [], []
        for f in fs:
            try:
                tr += flight_match.parse_csv(f)
            except Exception as e:  # noqa: BLE001
                errs.append(f"{f.split('/')[-1]}: {e}")
        self.fl_csv = tr
        txt = f"треков: {len(tr)}" + (f" · {errs[0]}" if errs else "")
        self.fl_csv_lbl.configure(text=txt, text_color=C["bad"] if errs and not tr else C["mute"])

    def _fl_utc(self, photo):
        """Время съёмки в UTC (unix). Берёт поля, недостающее — из EXIF и по часовому поясу центра."""
        ex, _f = self._fl_exif(photo)
        txt = self.fl_time.get().strip()
        tz = self.fl_tz.get().strip()
        if tz in ("Не знаю", "Авто"):
            tz = ""
        if not txt and ex and ex.taken:
            txt = ex.taken["local"].replace("T", " ")
            tz = tz or ex.taken.get("offset", "")
        if not txt:
            raise ValueError("Укажите время съёмки: в EXIF его нет.")
        try:
            dt = datetime.fromisoformat(txt.replace("T", " ")[:19])
        except ValueError:
            raise ValueError("Время в формате 2026-10-28 14:35") from None
        if not tz:
            ll = parse_latlon(self.center.get())
            if ll:
                try:
                    from zoneinfo import ZoneInfo
                    zn = self.app.get_gaz().timezone_at(*ll)
                    if zn:
                        return dt.replace(tzinfo=ZoneInfo(zn)).timestamp()
                except Exception:  # noqa: BLE001
                    pass
            raise ValueError("Укажите часовой пояс (например +03:00): его нет ни в EXIF, ни по центру.")
        m = re.match(r"^([+-])(\d{1,2})(?::?(\d{2}))?$", tz)
        if not m:
            raise ValueError("Часовой пояс в виде +03:00")
        off = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0)) * (1 if m.group(1) == "+" else -1)
        return (dt - off).replace(tzinfo=timezone.utc).timestamp()

    def _run_fl(self):
        photo = self._photo()
        if not photo:
            return self.app.toast("Сначала выберите фото")
        if not getattr(self, "fl_line", None):
            return self.app.toast("Сначала найдите след или проведите линию")
        ll = parse_latlon(self.center.get())
        if not ll:
            wc = self._where_centers(1)
            ll = wc[0] if wc else None
        if not ll:
            try:
                ll, _how = (lambda r: (r[0][0], r[1]))(self._auto_centers_quick(photo))
            except Exception:  # noqa: BLE001
                ll = None
        if not ll:
            return self.app.toast("Укажите центр поиска (широта, долгота) или GPS в фото")
        try:
            t_photo = self._fl_utc(photo)
        except ValueError as e:
            return self.app.toast(str(e), 5000)
        ex, f35 = self._fl_exif(photo)
        hd_txt = self.fl_head_e.get().strip().replace(",", ".")
        heading = None
        try:
            if hd_txt:
                heading = float(hd_txt) % 360
            elif ex and ex.gps and ex.gps.get("direction") is not None:
                heading = float(ex.gps["direction"]) % 360
        except (ValueError, TypeError):
            return self.app.toast("Азимут — число градусов")
        try:
            pitch = float(self.fl_pitch.get().strip().replace(",", ".") or 0)
        except ValueError:
            return self.app.toast("Наклон — число градусов, например 30")
        src = self.fl_src.get()
        if src == "CSV-файл" and not self.fl_csv:
            return self.app.toast("Выберите CSV с треками (или смените источник на OpenSky)")
        self.running, self.active = True, "fl"
        self.cancel = threading.Event()
        b = self.blocks["fl"]
        for x in self.blocks.values():
            x.go.configure(state="disabled")
        b.stop.configure(state="normal")
        self._clear(b)
        det = self.fl_det or {}
        W, H = det.get("W"), det.get("H")
        if not W:
            try:
                from PIL import ImageOps
                with Image.open(photo) as im0:
                    W, H = ImageOps.exif_transpose(im0).size
            except Exception:  # noqa: BLE001
                return self._done("fl", None, "Не удалось открыть фото")
        line, head_pt = self.fl_line, self.fl_head_pt
        radius = round(self.fl_rad.get())
        cfg = self.app.cfg
        want_q = bool(self.fl_quarters.get())
        csv_tracks = list(self.fl_csv)
        fp = contrail.focal_px(W, H, f35 or 26.0)
        note = "" if f35 else "Фокусное в EXIF не найдено, принято 26 мм (стандартная камера телефона). "
        if heading is None:
            note += "Азимут камеры неизвестен: он подбирается, результат менее надёжен. "

        def ui(fn):
            self.app.events.put(("call", fn))

        def work():
            t0 = datetime.now().timestamp()
            try:
                if src == "CSV-файл":
                    tracks = csv_tracks
                else:
                    kx = radius / (111.0 * max(0.2, __import__("math").cos(__import__("math").radians(ll[0]))))
                    bounds = (ll[1] - kx - 1.5, ll[0] - radius / 111.0 - 1.5, ll[1] + kx + 1.5, ll[0] + radius / 111.0 + 1.5)
                    tracks = flight_match.opensky_trino(t_photo - 900, t_photo + 120, bounds, self._say,
                                                        cfg.get("opensky_user", ""), cfg.get("opensky_pass", ""))
                    if not tracks:
                        raise RuntimeError("OpenSky не вернул ни одного рейса в этой области и времени. Проверьте время, "
                                           "часовой пояс и доступ к архиву в аккаунте OpenSky.")
                res = flight_match.solve(tracks, line, W, H, fp, t_photo, ll, radius, heading, head_pt, 0.0, top=3,
                                         progress=self._say, cancel=self.cancel, pitch=pitch)
                gaz = self.app.get_gaz()
                for r in res:
                    r["places"] = flight_match.places_along(r["track"], gaz, 6, (r["lat"], r["lon"]))
                    if want_q and not self.cancel.is_set():
                        flight_match.quarters(r["places"], self._say)
                ui(lambda: self._done("fl", {"results": res, "note": note, "secs": datetime.now().timestamp() - t0,
                                             "n_tracks": len(tracks), "t": t_photo, "heading": heading}, None))
            except flight_match.Cancelled:
                ui(lambda: self._done("fl", None, "Остановлено"))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("flights")
                msg = (str(e).splitlines() or [e.__class__.__name__])[0][:300]
                ui(lambda: self._done("fl", None, msg))
        threading.Thread(target=work, daemon=True).start()

    def _auto_centers_quick(self, photo):
        """Центр без GeoCLIP: точка анализа или GPS снимка."""
        pt = (self.app.sess or {}).get("point")
        if pt and pt.get("lat") is not None:
            return [(pt["lat"], pt["lon"])], "точка анализа"
        from core import exif
        g = exif.read(photo, self.app.cfg.get("exiftool_path", "")).gps
        if g and g.get("lat") is not None:
            return [(g["lat"], g["lon"])], "GPS снимка"
        raise RuntimeError("нет центра")

    def _show_fl(self, b, res):
        for w in b.res.winfo_children():
            w.destroy()
        rs = res["results"]
        when = datetime.fromtimestamp(res["t"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        if not rs:
            b.stat.configure(text=f"Готово за {res['secs']:.0f} с: рейсов {res['n_tracks']}, подходящих нет. Время {when}. "
                                  f"Проверьте время и пояс, увеличьте радиус, добавьте CSV соседних рейсов.", text_color=C["warn"])
            return
        b.stat.configure(text=f"Готово за {res['secs']:.0f} с: рейсов проверено {res['n_tracks']}, время {when}. {res['note']}"
                              f"Это гипотезы: след тянется вдоль трассы, поэтому точка съёмки известна только вдоль линии "
                              f"(погрешность километры), ветер сносит след, а азимут камеры даёт ошибку.", text_color=C["mute"])
        for i, r in enumerate(rs, 1):
            q = "хорошее" if r["err_deg"] < 1.0 else "среднее" if r["err_deg"] < 3.0 else "слабое"
            lines = [f"Рейс: {r['name']} · {r['mode']} · совпадение {q} (ошибка {r['err_deg']}° на небе)",
                     f"Азимут камеры: {r['heading']:.0f}° ({_compass(r['heading'])}). Ближайшая точка трека: ≈ {r['dist_km']} км."]
            pl = r.get("places") or []
            if pl:
                lines.append("Над чем шёл рейс: " + "; ".join(
                    (p.get("quarter") or p.get("city") or f"{p['lat']:.2f}, {p['lon']:.2f}") + f" ({p['alt'] / 1000:.1f} км)" for p in pl))
            self._card(b, f"Вариант {i}", None, lines, (r["lat"], r["lon"]), f"След самолёта, вариант {i}")


    def _run_st(self):
        photo = self._photo()
        if not photo or not self.marks:
            return self.app.toast("Выберите фото и отметьте элементы")
        if self.lm_building:
            tgt = self.lm_building
        else:
            ll = parse_latlon(self.center.get())
            if not ll:
                return self.app.toast("Нужно здание из блока выше или центр поиска")
            tgt = ll
        try:
            sp = float(self.st_sp.get().replace(",", ".")) if self.st_sp.get().strip() else None
        except ValueError:
            return self.app.toast("Шаг — число в метрах")
        self.running, self.active = True, "st"
        self.cancel = threading.Event()
        b = self.blocks["st"]
        for x in self.blocks.values():
            x.go.configure(state="disabled")
        b.stop.configure(state="normal")
        self._clear(b)
        url = self.app.cfg.get("overpass_url", "https://overpass-api.de/api/interpreter")
        m = self.marks

        def ui(fn):
            self.app.events.put(("call", fn))

        def work():
            try:
                res = structure_fit.run(photo, m["pts"], m["W"], m["H"], tgt, sp, url, 500.0, self._say, self.cancel)
                res["spacing_given"] = sp
                ui(lambda: self._done("st", res, None))
            except structure_fit.Cancelled:
                ui(lambda: self._done("st", None, "Остановлено"))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("structure")
                msg = (str(e).splitlines() or [e.__class__.__name__])[0][:240]
                ui(lambda: self._done("st", None, msg))
        threading.Thread(target=work, daemon=True).start()

    def _run(self, mode):
        if self.running:
            return self.app.toast("Поиск уже идёт")
        if mode == "soil":
            return self._run_soil()
        if mode == "st":
            return self._run_st()
        if mode == "fl":
            return self._run_fl()
        if mode == "tr":
            return self._run_tr()
        ll = parse_latlon(self.center.get())
        wc = [] if ll else self._where_centers(6 if mode == "mt" else 1)
        if not ll and wc and mode != "mt":
            ll = wc[0]
        link = ""
        if not ll and mode not in ("mt", "wt") and not (mode == "lm" and link):
            return self.app.toast("Укажите центр: широта, долгота")
        preset, query = self.preset.get(), self.q.get().strip()
        photo = self._photo()
        if mode == "lm" and not photo:
            return self.app.toast("Нужно фото здания")
        if mode == "mt" and not photo:
            return self.app.toast("Для гор нужно фото: линия горизонта берётся с него")
        if mode == "wt" and not photo:
            return self.app.toast("Для поиска по воде нужно фото: вода и берег берутся с него")
        if mode == "sat" and preset == satscan.AUTO and not photo:
            return self.app.toast("Выберите фото или укажите, что искать")
        if mode == "sat" and preset.startswith("Своё") and not query:
            return self.app.toast("Опишите по-английски, что искать")
        self.running, self.active = True, mode
        self.cancel = threading.Event()
        b = self.blocks[mode]
        for x in self.blocks.values():
            x.go.configure(state="disabled")
        b.stop.configure(state="normal")
        self._clear(b)
        cfg = self.app.cfg
        args = dict(lat=(ll or (0, 0))[0], lon=(ll or (0, 0))[1], radius_km=round(self.rad.get()), preset=preset, query=query,
                    zoom=int(self.zoom.get()), top=int(self.top.get()), multi_scale=bool(self.multi.get()),
                    device=cfg.get("device", "cpu"), threads=cfg.get("threads", 0), model_dir=netcfg.model_dir(cfg))
        mt = dict(lat=args["lat"], lon=args["lon"], km=round(self.mt_rad.get()), top=int(self.mt_top.get()))
        try:
            a_ = self.mt_alt.get().strip().replace(",", ".")
            f_ = self.mt_f35.get().strip().replace(",", ".")
            e_ = self.mt_eye.get().strip().replace(",", ".")
            mt["alt"] = (float(a_) - 350.0, float(a_) + 350.0) if a_ else None
            mt["f35"] = float(f_) if f_ else None
            mt["eye"] = max(0.0, float(e_)) if e_ else 2.0
        except ValueError:
            return self._done(mode, None, "Высота, фокусное и высота камеры — числа")
        if mode == "mt" and not mt["alt"] and photo:
            try:                      # GPS-высота снимка задаёт ориентир, даже если она неточная
                from core import exif
                g = exif.read(photo, cfg.get("exiftool_path", "")).gps
                if g and g.get("alt") is not None:
                    mt["alt"] = (float(g["alt"]) - 350.0, float(g["alt"]) + 350.0)
            except Exception:  # noqa: BLE001
                pass
        lm_km = 5
        # значения Tk-переменных читаем в главном потоке: из рабочего потока Tk отвечает «main thread is not in main loop»
        wt_km = round(self.wt_rad.get())
        wt_top = int(self.wt_top.get())
        try:
            wte = self.wt_eye.get().strip().replace(",", ".")
            wt_eye = max(0.0, float(wte)) if wte else 2.0
        except ValueError:
            return self.app.toast("Высота камеры над водой — число")
        center_txt = self.center.get().strip()

        def ui(fn):
            self.app.events.put(("call", fn))

        def work():
            try:
                if mode == "lm":
                    res = landmark_loc.locate(photo, ll, lm_km, link, cfg, self.app.get_locator, self._say, self.cancel)
                    return ui(lambda: self._done(mode, res, None))
                if mode == "wt":
                    if ll:
                        centers, how = [ll], ""
                    elif wc:
                        centers, how = [wc[0]], "Центр взят из выбранного региона."
                    else:
                        centers, how = self._auto_centers(photo, cfg)
                        centers, how = centers[:1], how + " Центр — догадка по фото; если регион другой, укажите его вручную."
                    c = centers[0]
                    self._say(f"Ищу воду вокруг {c[0]:.2f}, {c[1]:.2f}…", 0.01)
                    ph = self._wt_photo(photo, cfg)
                    res = water.scan(photo, c[0], c[1], wt_km, wt_top, self._say,
                                     self.cancel, cfg.get("device", "cpu"), netcfg.model_dir(cfg), photo=ph, eye=wt_eye)
                    res["note"] = (how + " " + res["note"]).strip()
                    return ui(lambda: self._done("wt", res, None))
                if mode == "mt":
                    ml = self.mt_line
                    from core import structure_fit
                    if ml:
                        up = None
                        try:                      # граница неба нужна и при ручной линии: по ней отсекаются места, где торчали бы горы
                            r0 = self._ridge(photo, self._say)
                            sc = ml["W"] / r0[1]
                            up = [[x * sc, y * sc] for x, y in r0[5]]
                        except Exception:  # noqa: BLE001
                            up = None
                        rg = (ml["pts"], ml["W"], ml["H"], structure_fit.exif_f35(photo), up)
                    else:
                        r0 = self._ridge(photo, self._say)
                        rg = (r0[0], r0[1], r0[2], r0[3], r0[5], r0[6])
                    pk = None
                    if not wc and (not ll or center_txt == getattr(self, "_auto_center", None)):
                        try:                      # известная вершина важнее центра, подставленного из другого места
                            found = peaks.identify(photo, self._say, cfg.get("device", "cpu"), netcfg.model_dir(cfg))
                            if found and found[0]["prob"] >= 0.4:
                                pk = found[0]
                        except Exception:  # noqa: BLE001
                            self.app.log.exception("terrain: узнавание вершины")
                    if pk:
                        centers, km = [(pk["lat"], pk["lon"])], max(mt["km"], 25)
                        how = f"Узнана вершина: {pk['ru']} ({pk['prob'] * 100:.0f}%), поиск вокруг неё, радиус {km} км."
                    elif ll:
                        centers, km, how = [ll], mt["km"], ""
                    elif wc:
                        centers, how, km = wc, "Центры взяты из выбранного региона.", max(mt["km"], 15)
                        try:                      # внутри региона GeoCLIP сам выбирает самые похожие на фото места
                            from core import regions as rg_mod
                            wh = self.where
                            rs = {"iso": (rg_mod.region_iso(wh) if wh.get("regions") else wh.get("country")),
                                  "regions": wh.get("regions") or None, "area": wh.get("area")}
                            self._say("Выбираю в регионе самые похожие на фото места (GeoCLIP)…", 0.01)
                            out = self.app.get_locator().predict(photo, top_k=15, restrict=rs)
                            cs = []
                            for p_ in out.get("candidates", []):
                                if all(abs(p_["lat"] - c[0]) * 111 > 40 or abs(p_["lon"] - c[1]) * 111 * 0.6 > 40 for c in cs):
                                    cs.append((p_["lat"], p_["lon"]))
                                if len(cs) >= 4:
                                    break
                            if cs:
                                centers, how = cs, "Центры выбраны в вашем регионе по сходству с фото (GeoCLIP)."
                        except Exception:  # noqa: BLE001
                            self.app.log.exception("terrain: GeoCLIP в регионе")
                    else:
                        xs = [q[0] for q in rg[0]]
                        sh = (max(xs) - min(xs)) / rg[1] if len(xs) > 1 else 0.0
                        if sh < 0.25:
                            raise RuntimeError(
                                f"Горы видны лишь на {sh * 100:.0f}% ширины кадра: по такому куску место без указанного региона "
                                f"не определить, любой ответ был бы выдумкой. Укажите центр поиска (город или район), "
                                f"тогда горы помогут исключить неподходящие места.")
                        centers, how = self._auto_centers(photo, cfg)
                        km = max(mt["km"], 15)
                    allr, note, last = [], "", None
                    for ci, c in enumerate(centers):
                        if self.cancel.is_set():
                            raise skyline.Cancelled()
                        self._say(f"Центр {ci + 1} из {len(centers)}: {c[0]:.2f}, {c[1]:.2f}", 0.0)
                        r1 = skyline.scan(photo, c[0], c[1], km, mt["top"], self._say, self.cancel, ridge=rg,
                                          alt_range=mt.get("alt"), f35_force=mt.get("f35"), eye=mt.get("eye", 2.0))
                        allr += r1["results"]
                        last, note = r1, r1["note"] or note
                    allr.sort(key=lambda r: r["rms"])
                    keep = []
                    for r in allr:
                        if all(abs(r["lat"] - k["lat"]) > 0.02 or abs(r["lon"] - k["lon"]) > 0.03 for k in keep):
                            keep.append(r)
                    for i, r in enumerate(keep[:mt["top"]], 1):
                        r["rank"] = i
                    res = dict(last, results=keep[:mt["top"]], note=(how + " " + note).strip())
                    return ui(lambda: self._done(mode, res, None))
                if args["preset"] == satscan.AUTO:
                    self._say("Смотрю, что на фото…", 0.01)
                    seen = satscan.describe_photo(photo, args["device"], args["threads"], args["model_dir"], self._say)
                    names = ", ".join(f"{n.lower()} {v * 100:.0f}%" for n, v in seen[:3])
                    if seen[0][0] == satscan.MOUNTAINS and seen[0][1] >= satscan.MIN_CONF:
                        ui(lambda: self.seen.configure(text=f"На фото, похоже: {names}. Запускаю блок «Горы».", text_color=C["mute"]))
                        ui(lambda: self._done(mode, None, "На фото горы: поиск идёт в блоке «Горы» ниже"))
                        ui(lambda: self._run("mt"))
                        return
                    if seen[0][1] < satscan.MIN_CONF:
                        # не стадион и не завод: возможно, это здание-достопримечательность (театр, собор, вокзал)
                        self._say("На фото здание или улица: ищу достопримечательность рядом…", 0.05)
                        try:
                            lmres = landmark_loc.locate(photo, ll, 5, "", cfg, self.app.get_locator, self._say, self.cancel)
                        except landmark_loc.Cancelled:
                            raise
                        except Exception:  # noqa: BLE001
                            self.app.log.exception("landmark in sat")
                            lmres = None
                        if lmres and lmres.get("building"):
                            bn = lmres["building"]["name"]
                            ui(lambda: self.seen.configure(text=f"На фото здание, похоже: {bn}. Это достопримечательность, "
                                                               f"по спутнику её искать не нужно.", text_color=C["mute"]))
                            ui(lambda: self._lm_in_sat(lmres))
                            return
                        txt = ("Спутнику здесь искать нечего (на фото не стадион, завод, мост…), и известной достопримечательности "
                               "рядом с центром поиска не узнано. Лучшее совпадение: "
                               + ", ".join(f"{n.lower()} {v * 100:.0f}%" for n, v in seen[:2])
                               + ". Выберите цель вручную в списке выше, увеличьте радиус или используйте Street и «Поиск по фото».")
                        ui(lambda: self.seen.configure(text=txt, text_color=C["warn"]))
                        ui(lambda: self._done(mode, None, "Поиск не запускался: на фото нет подходящего объекта"))
                        return
                    args["preset"] = seen[0][0]
                    ui(lambda: self.seen.configure(text="На фото, похоже: " + names, text_color=C["mute"]))
                res = satscan.scan(progress=self._say, cancel=self.cancel, **args)
                ui(lambda: self._done(mode, res, None))
            except (satscan.Cancelled, landmark_loc.Cancelled, skyline.Cancelled, water.Cancelled, terrain.Cancelled, _Stopped):
                ui(lambda: self._done(mode, None, "Остановлено"))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("terrain")
                msg = (str(e).splitlines() or [e.__class__.__name__])[0][:240]
                ui(lambda: self._done(mode, None, msg))

        threading.Thread(target=work, daemon=True).start()

    def _run_tr(self):
        """Блок «Местность по фото»: только рельеф (равнина / холмы / горы), без координат и карты."""
        photo = self._photo()
        if not photo:
            return self.app.toast("Сначала выберите фото")
        self._tr_path = photo
        self.running, self.active = True, "tr"
        self.cancel = threading.Event()
        b = self.blocks["tr"]
        for x in self.blocks.values():
            x.go.configure(state="disabled")
        b.stop.configure(state="normal")
        self._clear(b)
        cancel = self.cancel
        model_dir = netcfg.model_dir(self.app.cfg)

        def ui(fn):
            self.app.events.put(("call", fn))

        def work():
            try:
                self._say("Загружаю нейросеть (первый запуск скачивает модель, ~600 МБ)…", 0.1)
                self._say("Смотрю на рельеф…", 0.5)
                res = terrain.classify_relief(photo, model_dir, cancel)
                if cancel.is_set():
                    raise terrain.Cancelled()
                ui(lambda: self._done("tr", {"relief": res, "photo": photo}, None))
            except terrain.Cancelled:
                ui(lambda: self._done("tr", None, "Остановлено"))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("terrain: местность")
                msg = (str(e).splitlines() or [e.__class__.__name__])[0][:240]
                if isinstance(e, (OSError, ImportError)) and "clip" in msg.lower():
                    msg = "Не удалось загрузить модель CLIP (нужна сеть для первого запуска): " + msg
                ui(lambda: self._done("tr", None, msg))
        threading.Thread(target=work, daemon=True).start()

    def _show_tr(self, b, res, photo_path=None):
        photo_path = photo_path or (res or {}).get("photo")
        for w in b.res.winfo_children():
            w.destroy()
        self.tr_list, self.tr_where_lbl = None, None
        v = terrain.verdict(res["relief"])
        self.tr_verdict = v
        try:
            self.app.remember_photo(photo_path or getattr(self, "_tr_path", None), terrain=v)
        except Exception:  # noqa: BLE001
            self.app.log.exception("не запомнил местность для графа")
        rel = sorted(res["relief"].items(), key=lambda x: -x[1])
        k, p = v["class"], v["p"]
        if not v["sure"]:
            verdict = "Уверенно сказать нельзя"
            hint = f"Нейросеть колеблется между «{terrain.RU[k]}» и «{terrain.RU[v['second']]}». Ответ нигде не учитывается."
            color = C["warn"]
        else:
            verdict = terrain.RU[k].capitalize()
            hint = ("Уверенность высокая." if p >= 0.8 else "Уверенность средняя: сверьте с самим снимком.")
            color = C["mute"]
        b.stat.configure(text="Готово. Это оценка «по смыслу» кадра, а не измерение высот.", text_color=C["mute"])
        card = T.card(b.res)
        card.pack(fill="x", pady=(0, 10))
        T.label(card, f"{verdict}  ·  {p * 100:.0f}%", 18, weight="bold").pack(anchor="w", padx=16, pady=(14, 2))
        T.muted(card, hint, 12, wraplength=700).pack(anchor="w", padx=16, pady=(0, 8))
        for name, val in rel:
            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=16, pady=2)
            T.muted(row, terrain.RU[name].capitalize(), 12, width=170, anchor="w").pack(side="left")
            bar = T.progress(row, 300)
            bar.set(max(0.0, min(1.0, val)))
            bar.pack(side="left", padx=(0, 10))
            T.muted(row, f"{val * 100:.0f}%", 12).pack(side="left")
        self.seen.configure(text=f"Местность на фото: {verdict.lower()} {p * 100:.0f}%.", text_color=color)
        if not v["sure"]:
            return

        # ---- где бывает такой рельеф ----
        if self.app.cfg.get("offline"):
            return
        T.label(card, "Где бывает такая местность", 14, weight="bold").pack(anchor="w", padx=16, pady=(14, 2))
        r1 = ctk.CTkFrame(card, fg_color="transparent")
        r1.pack(fill="x", padx=16, pady=(8, 2))
        T.button(r1, "Страна, область, круг…", self._where, "ghost", width=190).pack(side="left")
        self.tr_where_lbl = T.muted(r1, "", 12, wraplength=420)
        self.tr_where_lbl.pack(side="left", padx=10)
        T.button(r1, "Сбросить", self._where_reset, "quiet", width=90).pack(side="left")
        self._tr_where_refresh()
        r2 = ctk.CTkFrame(card, fg_color="transparent")
        r2.pack(fill="x", padx=16, pady=(4, 2))
        T.muted(r2, "Часовой пояс", 12).pack(side="left")
        T.option_menu(r2, inputs.tz_values(), self.tr_tz, None, 190).pack(side="left", padx=8)
        T.muted(r2, "необязательно", 11).pack(side="left")
        r3 = ctk.CTkFrame(card, fg_color="transparent")
        r3.pack(fill="x", padx=16, pady=(8, 6))
        self.tr_go = T.button(r3, "Показать, где бывает", self._run_tr_where, "primary", width=210, height=36)
        self.tr_go.pack(side="left")
        self.tr_list = ctk.CTkFrame(card, fg_color="transparent")
        self.tr_list.pack(fill="x", padx=12, pady=(0, 14))

    def _run_tr_where(self):
        v = self.get_relief_verdict()
        if not v:
            return self.app.toast("Нет уверенного ответа о местности — искать нечего")
        if self.running:
            return self.app.toast("Поиск уже идёт")
        when = datetime.now()
        tz_txt = self.tr_tz.get().strip()
        tz_min = None
        if tz_txt:
            try:
                off = sun.parse_tz(tz_txt).utcoffset(when)
                tz_min = int(off.total_seconds() // 60) if off else 0
            except ValueError as e:
                return self.app.toast(str(e))
        w = dict(self.where or {})
        self.running, self.active = True, "tr"
        self.cancel = cancel = threading.Event()
        b = self.blocks["tr"]
        for x in self.blocks.values():
            x.go.configure(state="disabled")
        b.stop.configure(state="normal")
        try:
            self.tr_go.configure(state="disabled")
        except Exception:  # noqa: BLE001
            pass
        for wd in (self.tr_list.winfo_children() if self.tr_list is not None else []):
            wd.destroy()
        b.prog.set(0)
        target = v["class"]

        def ui(fn):
            self.app.events.put(("call", fn))

        def work():
            try:
                gaz = self.app.get_gaz()
                ok, force = regions.make_filter(w, gaz) if w else (None, None)
                isos = {w["country"]} if w.get("country") else ({force} if force else None)
                res, err = relief_atlas.where(gaz, target, isos=isos, ok=ok, tz_min=tz_min, when=when,
                                              by_admin1=bool(w.get("country") or w.get("regions")),
                                              cancel=cancel, progress=self._say)
                ui(lambda: self._tr_where_done(res, err, None, target, tz_txt))
            except terrain.Cancelled:
                ui(lambda: self._tr_where_done(None, "", "Остановлено", target, tz_txt))
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("terrain: где такая местность")
                msg = (str(e).splitlines() or [e.__class__.__name__])[0][:240]
                ui(lambda: self._tr_where_done(None, "", msg, target, tz_txt))
        threading.Thread(target=work, daemon=True).start()

    def _tr_where_done(self, rows, err, fail, target, tz_txt):
        b = self.blocks["tr"]
        self.running = False
        for x in self.blocks.values():
            x.go.configure(state="normal")
            x.stop.configure(state="disabled")
        if not self.soil_pt and "soil" in self.blocks:
            self.blocks["soil"].go.configure(state="disabled")
        try:
            self.tr_go.configure(state="normal")
        except Exception:  # noqa: BLE001
            pass
        if fail:
            b.prog.set(0)
            return b.stat.configure(text=fail, text_color=C["mute"] if fail == "Остановлено" else C["bad"])
        b.prog.set(1)
        host = self.tr_list
        try:
            if host is None or not host.winfo_exists():
                return
        except Exception:  # noqa: BLE001
            return
        good = [r for r in rows if r["score"] is not None and r["score"] >= relief_atlas.KEEP]
        bad = [r for r in rows if r["score"] is not None and r["score"] < relief_atlas.KEEP]
        unk = [r for r in rows if r["score"] is None]
        scope = terrain.RU[target] + (f", пояс {tz_txt}" if tz_txt else "")
        msg = f"Рельеф «{scope}»: подходит {len(good)}, не подходит {len(bad)}, не проверено {len(unk)}."
        if err:
            msg += f" Часть городов не проверена: {err}. Повторите поиск, когда появится сеть — проверенное уже запомнено."
        b.stat.configure(text=msg, text_color=C["warn"] if err else C["mute"])
        if not rows:
            return T.muted(host, "Под эти ограничения не нашлось ни одного города: смягчите страну или пояс.", 12
                           ).pack(anchor="w", padx=4)
        names = ", ".join(r["name"] for r in good)
        T.button(host, "Копировать список", lambda: (self.app.copy(names), self.app.toast("Скопировано")), "ghost",
                 width=170).pack(anchor="w", padx=4, pady=(0, 6))
        for r in good[:60]:
            c = T.card(host)
            c.pack(fill="x", pady=(0, 6))
            row = ctk.CTkFrame(c, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=8)
            col = ctk.CTkFrame(row, fg_color="transparent")
            col.pack(side="left", fill="x", expand=True)
            T.label(col, f"{r['name']}   подходит на {r['score'] * 100:.0f}%", 14, weight="bold", wraplength=520).pack(anchor="w")
            sh = r["shares"]
            T.muted(col, f"Городов проверено: {sh['n']}: равнина {round(sh['flat'] * sh['n'])} · холмы "
                         f"{round(sh['hilly'] * sh['n'])} · горы {round(sh['mountains'] * sh['n'])}", 11).pack(anchor="w")
            T.muted(col, ", ".join(f"{x['name']} ({terrain.RU.get(x['class'], '?')}"
                                   + (f", перепад {x['rng']} м" if x.get("rng") is not None else "") + ")"
                                   for x in r["cities"][:5]), 11, wraplength=520).pack(anchor="w", pady=(2, 0))
            if r["lat"] is not None:
                T.button(row, "На карте", lambda a=r: T.open_url(osm.osm_url(a["lat"], a["lon"], 7)), "ghost",
                         width=90, height=28).pack(side="right")
        if len(good) > 60:
            T.muted(host, f"Показаны первые 60 из {len(good)}.", 11).pack(anchor="w", padx=4)
        if bad:
            T.muted(host, "Не подходят по рельефу: " + ", ".join(r["name"] for r in bad[:25]) + ("…" if len(bad) > 25 else ""),
                    11, wraplength=700).pack(anchor="w", padx=4, pady=(6, 0))
        if unk:
            T.muted(host, "Рельеф не проверен (нет данных): " + ", ".join(r["name"] for r in unk[:25]), 11,
                    wraplength=700).pack(anchor="w", padx=4, pady=(4, 0))

    def _stop(self):
        if not self.running or not self.cancel or self.cancel.is_set():
            return
        mode, cancel = self.active, self.cancel
        self.cancel.set()
        b = self.blocks[mode]
        b.stat.configure(text="Останавливаю…", text_color=C["mute"])
        b.stop.configure(state="disabled")          # второй клик ничего не добавляет

        def slow():                                  # честно предупреждаем, если текущий шаг ещё не проверил отмену
            if self.running and self.active == mode and cancel.is_set():
                b.stat.configure(text="Останавливаю… жду, пока завершится текущий шаг", text_color=C["mute"])
        self.after(2500, slow)

    def _done(self, mode, res, err):
        b = self.blocks[mode]
        self.running = False
        for x in self.blocks.values():
            x.go.configure(state="normal")
            x.stop.configure(state="disabled")
        if not self.soil_pt and "soil" in self.blocks:
            self.blocks["soil"].go.configure(state="disabled")
        if err:
            b.prog.set(0)
            b.stat.configure(text=err, text_color=C["mute"] if err.startswith(("Остановлено", "На фото", "Поиск не")) else C["bad"])
            return
        b.prog.set(1)
        if mode == "lm":
            return self._show_lm(b, res)
        if mode == "st":
            return self._show_st(b, res)
        if mode == "fl":
            return self._show_fl(b, res)
        if mode == "wt":
            return self._show_wt(b, res)
        if mode == "tr":
            return self._show_tr(b, res)
        if mode == "soil":
            return self._show_soil(b, res)
        n = len(res["results"])
        if mode == "mt":
            b.stat.configure(
                text=f"Готово за {res['secs']:.0f} с: на фото найдено {res['ridge']} точек линии гор, фокус: {res['focal']}. "
                     f"{res['note']}", text_color=C["mute"])
        else:
            b.stat.configure(
                text=f"Готово за {res['secs']:.0f} с: клеток {res['cells']}, пустых снимков {res['blank']}. "
                     f"Показаны {n} самых похожих мест. Это порядок «насколько похоже», а не приговор: "
                     f"сверьте со снимком и с фото.", text_color=C["mute"])
        self._show(b, res)

    # ------------------------------------------------------------ результаты ----
    def _show(self, b, res):
        for w in b.res.winfo_children():
            w.destroy()
        if not res["results"]:
            T.muted(b.res, "Ничего подходящего не нашлось: попробуйте другое описание или область.", 13).pack(anchor="w", padx=4)
            return
        for r in res["results"]:
            card = T.card(b.res)
            card.pack(fill="x", pady=(0, 10))
            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=14)
            try:
                im = Image.open(r["image"]).convert("RGB")
                ci = ctk.CTkImage(light_image=im, dark_image=im, size=(260, 260) if "heading" not in r else (240, 160))
                self._imgs.append(ci)
                lb = ctk.CTkLabel(row, text="", image=ci, cursor="hand2")
                lb.pack(side="left", padx=(0, 16))
                lb.bind("<Button-1>", lambda e, p=r["image"], k=r["rank"]: self._open(p, k))
            except Exception:  # noqa: BLE001
                pass
            col = ctk.CTkFrame(row, fg_color="transparent")
            col.pack(side="left", fill="both", expand=True)
            if "heading" in r:
                if not res.get("informative", True):
                    q = "ничего не доказывает"
                else:
                    q = "хорошее" if r["rel"] <= 0.008 else "среднее" if r["rel"] <= 0.02 else "слабое"
                T.label(col, f"#{r['rank']}  совпадение: {q}", 15, weight="bold", wraplength=360).pack(anchor="w")
                T.muted(col, f"расхождение {r['rms']:.1f} px", 11).pack(anchor="w")
                T.muted(col, f"Смотрит на {r['heading']:.0f}° ({_compass(r['heading'])}), фокус ≈ {r['f35']:.0f} мм, высота места ≈ {r['ground']} м. Зелёная линия — горы с фото, красная — расчётная.", 12,
                        wraplength=330).pack(anchor="w", pady=(2, 0))
            else:
                T.label(col, f"#{r['rank']}   сходство {r['score'] * 100:.0f}%", 16, weight="bold").pack(anchor="w")
            coords = f"{r['lat']:.5f}, {r['lon']:.5f}"
            if "heading" in r:
                T.muted(col, "Предполагаемое место, откуда снято фото (не гора):", 11).pack(anchor="w", pady=(4, 0))
            T.label(col, coords, 14, mono=True).pack(anchor="w", pady=(2, 8))
            b1 = ctk.CTkFrame(col, fg_color="transparent")
            b1.pack(anchor="w")
            T.button(b1, "На карте", lambda a=r: T.open_url(osm.osm_url(a["lat"], a["lon"], 18)), "ghost", width=100
                     ).pack(side="left", padx=(0, 6))
            T.button(b1, "Street View", lambda a=r: T.open_url(osm.streetview_url(a["lat"], a["lon"])), "ghost",
                     width=110).pack(side="left", padx=(0, 6))
            T.button(b1, "Копировать", lambda c=coords: (self.app.copy(c), self.app.toast("Скопировано")), "ghost",
                     width=100).pack(side="left", padx=(0, 6))
            if self.app.sess:
                T.button(col, "Взять как точку анализа",
                         lambda a=r: self.app.confirm_point(a["lat"], a["lon"], f"Terrain #{a['rank']}"),
                         "quiet", width=190).pack(anchor="w", pady=(6, 0))

    def _show_wt(self, b, res):
        for w in b.res.winfo_children():
            w.destroy()
        ph = res.get("photo") or {}
        isl = int(res.get("islands", 0) or 0)
        isl_txt = f", островов на фото — {isl}" if isl else ""
        b.stat.configure(text=f"Готово за {res['secs']:.0f} с: тип воды — {water.TYPE_NAMES.get(res.get('type'), 'вода')}"
                              f"{isl_txt}, фокус: {res.get('focal')}. {res.get('note', '')}",
                         text_color=C["mute"])
        if ph.get("image"):
            lines = [f"На фото: {water.TYPE_NAMES.get(ph.get('type'), 'вода')}, вода занимает {ph.get('share', 0) * 100:.0f}% кадра."
                     + (f" Островов, окружённых водой: {isl}." if isl else ""),
                     "Синим показана вода, зелёным — линия воды, по которой идёт сравнение с картой."]
            self._card(b, "Вода на вашем фото", ph["image"], lines)
        rs = res.get("results") or []
        if not rs:
            T.muted(b.res, "Подходящих мест не нашлось: увеличьте радиус или проверьте, что центр поиска рядом с водой.", 13
                    ).pack(anchor="w", padx=4)
            return
        for r in rs:
            q = ("ничего не доказывает" if not res.get("informative", True) else
                 "хорошее" if r["rel"] <= 0.008 else "среднее" if r["rel"] <= 0.02 else "слабое")
            lines = [f"Совпадение: {q}. Тип воды здесь: {water.TYPE_NAMES.get(r.get('ctype'), 'вода')}.",
                     f"Направление взгляда: {r['heading']:.0f}° ({_compass(r['heading'])}), фокус ≈ {r['f35']:.0f} мм, "
                     f"высота места ≈ {r['ground']} м, расхождение линии воды {r['rms']:.1f} px.",
                     "Это гипотеза: сверьте берег со спутником и Street View."]
            self._card(b, f"Вариант {r['rank']}", r.get("image"), lines, (r["lat"], r["lon"]), f"Вода {r['rank']}")

    def _card(self, b, title, img_path, lines, pt=None, take=None):
        """Карточка результата блока «Здание»: картинка слева, заголовок, строки и кнопки справа."""
        card = T.card(b.res)
        card.pack(fill="x", pady=(0, 10))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=14)
        if img_path:
            try:
                im = Image.open(img_path).convert("RGB")
                im.thumbnail((300, 220))
                ci = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
                self._imgs.append(ci)
                lb = ctk.CTkLabel(row, text="", image=ci, cursor="hand2")
                lb.pack(side="left", padx=(0, 16))
                lb.bind("<Button-1>", lambda e, p=img_path, t=title: self._open(p, t))
            except Exception:  # noqa: BLE001
                pass
        col = ctk.CTkFrame(row, fg_color="transparent")
        col.pack(side="left", fill="both", expand=True)
        T.label(col, title, 16, weight="bold", wraplength=420).pack(anchor="w")
        for ln in lines:
            T.muted(col, ln, 12, wraplength=420).pack(anchor="w", pady=(2, 0))
        if pt:
            coords = f"{pt[0]:.5f}, {pt[1]:.5f}"
            T.label(col, coords, 14, mono=True).pack(anchor="w", pady=(6, 8))
            b1 = ctk.CTkFrame(col, fg_color="transparent")
            b1.pack(anchor="w")
            T.button(b1, "На карте", lambda a=pt: T.open_url(osm.osm_url(a[0], a[1], 18)), "ghost", width=100).pack(side="left", padx=(0, 6))
            T.button(b1, "Street View", lambda a=pt: T.open_url(osm.streetview_url(a[0], a[1])), "ghost", width=110).pack(side="left", padx=(0, 6))
            T.button(b1, "Копировать", lambda c=coords: (self.app.copy(c), self.app.toast("Скопировано")), "ghost", width=100).pack(side="left", padx=(0, 6))
            if self.app.sess and take:
                T.button(col, "Взять как точку анализа", lambda a=pt: self.app.confirm_point(a[0], a[1], take), "quiet",
                         width=190).pack(anchor="w", pady=(6, 0))

    def _lm_in_sat(self, res):
        """Итог распознавания здания в блоке спутника: завершает запуск и показывает карточки здания."""
        self.running = False
        for x in self.blocks.values():
            x.go.configure(state="normal")
            x.stop.configure(state="disabled")
        if not self.soil_pt and "soil" in self.blocks:
            self.blocks["soil"].go.configure(state="disabled")
        b = self.blocks["sat"]
        b.prog.set(1)
        self._show_lm(b, res)

    def _show_lm(self, b, res):
        for w in b.res.winfo_children():
            w.destroy()
        bd, cam = res.get("building"), res.get("camera")
        self.lm_building = (bd["lat"], bd["lon"]) if bd else None
        if not bd:
            tried = "; ".join(f"{t['name']} (совпавших точек {t.get('inliers') or 0})" for t in res.get("tried", []))
            b.stat.configure(text=f"Готово за {res['secs']:.0f} с. Здание не узнано: среди достопримечательностей рядом нет "
                                  f"подтверждённого совпадения. Ближайшие: {tried}. Вставьте ссылку на здание, если знаете его.",
                             text_color=C["warn"])
            return
        conf_txt = {"то же место": "подтверждено: на фото то же здание", "вероятно то же": "вероятно то же здание"}.get(
            res["verdict"], res["verdict"])
        b.stat.configure(text=f"Готово за {res['secs']:.0f} с (сравнение: {res['engine']}, снимков вокруг: {res.get('n_refs', 0)}).",
                         text_color=C["mute"])
        lines = [f"Источник: {bd['src']}. {conf_txt}."]
        if bd.get("inliers") is not None:
            lines.append(f"Совпавших ключевых точек с эталоном: {bd['inliers']}.")
        self._card(b, f"Здание: {bd['name']}", bd.get("image"), lines, (bd["lat"], bd["lon"]), f"Здание {bd['name']}")
        if cam:
            lines = [f"{cam['verdict']} · {cam['src']} · совпавших точек: {cam.get('inliers')}",
                     f"В {cam['dist_to_building']} м от здания. Это место, где сделан ближайший по виду снимок: точка съёмки "
                     f"вашего фото рядом с ней."]
            self._card(b, "Откуда снято (оценка)", cam["image"], lines, (cam["lat"], cam["lon"]), f"Съёмка у {bd['name']}")
        else:
            T.muted(b.res, "Снимков вокруг здания, которые совпали бы с вашим по виду, не нашлось: точка съёмки неизвестна, "
                           "искать надо у здания (смотрите «На карте» и Street View). Для точности добавьте токен Mapillary "
                           "в Настройках.", 12, wraplength=740).pack(anchor="w", padx=4, pady=(0, 6))

    def _show_st(self, b, res):
        for w in b.res.winfo_children():
            w.destroy()
        rs = res["results"]
        if not rs:
            b.stat.configure(text="Подходящих положений камеры не нашлось: проверьте отметки (одинаковые элементы, один ряд) "
                                  "или впишите шаг.", text_color=C["warn"])
            return
        extra = "" if res.get("spacing_given") else " Шаг не указан — результат менее надёжен."
        b.stat.configure(text=f"Готово за {res['secs']:.0f} с: отметок {res['n']}, линий OSM {res['lines']}, фокус: {res['focal']}."
                              f"{extra} Это гипотезы: бывает зеркальный вариант (камера по другую сторону линии) — сверьте со Street View.",
                         text_color=C["mute"])
        for i, r in enumerate(rs, 1):
            lines = [f"Линия: {r['line']} ({r['kind']}). Направление взгляда: {r['heading']:.0f}° ({_compass(r['heading'])}), "
                     f"фокус ≈ {r['f35']:.0f} мм, шаг ≈ {r['spacing']:.0f} м, невязка {r['score']}."]
            if r.get("spread_m", 0) > 60:
                lines.append(f"Положение размыто: близкие по качеству варианты рассеяны на ≈ {r['spread_m']} м.")
            self._card(b, f"Вариант {i}", None, lines, (r["lat"], r["lon"]), f"Точка съёмки по разметке {i}")

    def _open(self, path, rank):
        try:
            from .image_viewer import ImageViewer
            ImageViewer(self.winfo_toplevel(), path, f"Terrain #{rank}")
        except Exception:  # noqa: BLE001
            T.open_path(path)
