"""Страница «Авто»: загрузил материал — получил 1–2 области."""
from __future__ import annotations

import threading
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from core import (auto, case_report, geocode, heading, history, logbus, pipeline,
                  presets, regions, selfcheck, shadow_lat, video)
from . import theme as T
from .shadow_tool import ShadowTool
from .theme import C, PAD

log = logbus.get("ui.auto")


class AutoPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        self.files = []
        self.conv_file = None
        self.conv_dir = None
        self.pole = None
        self.shadow_ratio = None
        self.shadow_bearing = None
        self.sun_overhead = False
        self.no_shadow = False
        self.cancel = None
        self.running = False
        self.last_result = None
        self._t0 = None
        self._last_frac = 0.0
        self.deep = ctk.BooleanVar(value=True)
        self.deep_web = ctk.BooleanVar(value=True)
        self.deep_plants = ctk.BooleanVar(value=False)

        T.title(self.body, "Авто",
                sub="Переписка → EXIF → SunCalc → погода, местность, дороги → GeoCLIP/OCR → "
                    "точное солнце → 1–2 области → Mapillary, камеры, Google Lens, растения. "
                    "Стоимость: 10 токенов. На free — 1 раз в неделю.")
        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(14, 6))
        T.button(row, "Добавить фото", self._add_photos, "primary", width=150).pack(side="left")
        T.button(row, "Переписка HTML…", self._pick_html, "ghost", width=160).pack(side="left", padx=8)
        T.button(row, "Папка выгрузки…", self._pick_dir, "ghost", width=160).pack(side="left")
        T.button(row, "Очистить", self._clear, "quiet", width=90).pack(side="left", padx=8)
        self.count = T.muted(row, "0 фото", 11)
        self.count.pack(side="right")
        self.files_lbl = T.muted(c, "фото не выбраны", 11, wraplength=800)
        self.files_lbl.pack(anchor="w", padx=18, pady=(0, 10))

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "Что знаю (можно пропустить)", 14, weight="bold").pack(anchor="w", padx=18, pady=(12, 4))
        pr = ctk.CTkFrame(c, fg_color="transparent")
        pr.pack(fill="x", padx=18, pady=(0, 6))
        T.muted(pr, "Пресет дела:", 11).pack(side="left")
        self.preset_pick = T.option_menu(pr, presets.names(), None, width=190,
                                         command=self._apply_preset)
        self.preset_pick.pack(side="left", padx=8)
        T.button(pr, "Сохранить как…", self._save_preset, "quiet", width=130).pack(side="left")
        T.button(pr, "Удалить", self._delete_preset, "quiet", width=90).pack(side="left", padx=6)
        self.preset_note = T.muted(pr, "", 11)
        self.preset_note.pack(side="left", padx=8)
        g = ctk.CTkFrame(c, fg_color="transparent")
        g.pack(fill="x", padx=18, pady=(0, 8))
        self.fields = {}
        for i, (key, label, hint) in enumerate((
                ("country", "Страна", "Россия"),
                ("region", "Область", "Московская"),
                ("city", "Город", "Москва"),
                ("tz", "Пояс", "+3"),
                ("date", "Дата", "2026-11-04"),
                ("time", "Время", "14:30"),
                ("cam_heading", "Азимут камеры, °", "не обязательно"))):
            block = ctk.CTkFrame(g, fg_color="transparent")
            block.grid(row=i // 4 * 2, column=i % 4, sticky="w", padx=(0, 16), pady=(0, 6))
            T.muted(block, label, 10).pack(anchor="w")
            var = ctk.StringVar()
            T.entry(block, 190, textvariable=var, placeholder_text=hint).pack(anchor="w")
            self.fields[key] = var
        deep_row = ctk.CTkFrame(c, fg_color="transparent")
        deep_row.pack(anchor="w", padx=18, pady=(2, 10))
        for text, var in (("Mapillary + камеры", self.deep),
                          ("Google Lens и веб-поиск", self.deep_web),
                          ("Растения (PlantNet)", self.deep_plants)):
            ctk.CTkCheckBox(deep_row, text=text, variable=var, font=T.font(12),
                            text_color=C["text"], fg_color=C["accent"],
                            hover_color=C["accent_h"], border_color=C["line"],
                            checkmark_color="#0b0d12").pack(side="left", padx=(0, 18))

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(14, 6))
        T.label(c, "Столб и тень", 14, weight="bold").pack(anchor="w", padx=18, pady=(12, 2))
        T.muted(c, "Три клика: основание столба → верх → конец тени. Если тени нет — "
                   "нажми «Тени нет» или «Солнце сверху».", 11, wraplength=800).pack(anchor="w", padx=18)
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(8, 14))
        T.button(row, "Разметить…", self._mark, "ghost", width=140).pack(side="left")
        T.button(row, "Тени нет", self._no_shadow, "quiet", width=110).pack(side="left", padx=8)
        T.button(row, "Солнце сверху", self._overhead, "quiet", width=140).pack(side="left", padx=8)
        self.mark_lbl = T.muted(row, "", 11)
        self.mark_lbl.pack(side="left", padx=8)

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(16, 6))
        self.go = T.button(row, "Анализировать автоматически", self._run,
                           "primary", width=260, height=42)
        self.go.pack(side="left")
        self.stop = T.button(row, "Стоп", self._stop, "ghost", width=80, height=42)
        self.stop.pack(side="left", padx=8)
        self.stop.configure(state="disabled")
        self.report_btn = T.button(row, "Сохранить дело…", self._save_case, "ghost",
                                   width=180, height=42)
        self.report_btn.pack(side="left", padx=(4, 8))
        self.report_btn.configure(state="disabled")
        self.map_btn = T.button(row, "Карта вероятностей", self._show_map, "quiet",
                                width=170, height=42)
        self.map_btn.pack(side="left", padx=(0, 8))
        self.map_btn.configure(state="disabled")
        T.button(row, "Проверить установку", self._check_install, "quiet", width=170,
                 height=42).pack(side="right")
        self.prog = T.progress(c, 520)
        self.prog.set(0)
        self.prog.pack(anchor="w", padx=18, pady=(4, 2))
        self.status = T.muted(c, "Добавьте фото. Переписку и папку можно не добавлять.", 12, wraplength=800)
        self.status.pack(anchor="w", padx=18, pady=(0, 14))
        city_row = ctk.CTkFrame(self.body, fg_color="transparent")
        city_row.pack(fill="x", padx=PAD, pady=(0, 6))
        T.muted(city_row, "Город-кандидат:", 11).pack(side="left")
        self.city_pick = T.option_menu(city_row, ["—"], None, width=240,
                                       command=self._choose_city)
        self.city_pick.pack(side="left", padx=8)
        T.muted(city_row, "выбери и нажми анализ ещё раз", 10).pack(side="left")
        self.osm_btn = T.button(city_row, "Скачать город в кэш", self._download_city,
                                "quiet", width=180)
        self.osm_btn.pack(side="right")
        self.osm_lbl = T.muted(self.body, "", 11, wraplength=800)
        self.osm_lbl.pack(anchor="w", padx=PAD, pady=(0, 6))

        self.out = T.textbox(self.body, height=420, mono=False)
        self.out.pack(fill="x", padx=PAD, pady=(0, 20))
        for tag, color in (("head", C["accent"]), ("plus", C["text"]),
                           ("minus", C["bad"]), ("mute", C["mute"]), ("warn", C["warn"])):
            try:
                self.out.tag_config(tag, foreground=color)
            except Exception:  # noqa: BLE001
                pass
        try:
            self.out.tag_config("head", font=T.font(12, "bold"))
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------- вывод
    def _fill(self, lines):
        """lines: строки или (строка, тег)."""
        tb = self.out
        tb.configure(state="normal")
        tb.delete("1.0", "end")
        items = list(lines)
        for i, item in enumerate(items):
            text, tag = item if isinstance(item, tuple) else (item, "")
            tb.insert("end", str(text) + ("\n" if i < len(items) - 1 else ""),
                      (tag,) if tag else ())
        tb.configure(state="disabled")

    # ---------------------------------------------------------- материалы
    def _add_photos(self):
        paths = filedialog.askopenfilenames(
            title="Фото и видео для автоматического анализа",
            filetypes=[("Фото и видео", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff "
                                        "*.mp4 *.mov *.m4v *.mkv *.avi *.webm *.3gp"),
                       ("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff"),
                       ("Видео", "*.mp4 *.mov *.m4v *.mkv *.avi *.webm *.3gp"),
                       ("Все файлы", "*.*")])
        for p in paths:
            if p not in self.files:
                self.files.append(p)
        self._show_files()

    def _pick_html(self):
        p = filedialog.askopenfilename(title="HTML переписки",
                                       filetypes=[("HTML", "*.html *.htm"), ("Все файлы", "*.*")])
        if p:
            self.conv_file = p
            self._show_files()

    def _pick_dir(self):
        p = filedialog.askdirectory(title="Папка Telegram export")
        if p:
            self.conv_dir = p
            self._show_files()

    def _show_files(self):
        n_vid = sum(1 for p in self.files if video.is_video(p))
        n_img = len(self.files) - n_vid
        parts = []
        if n_img:
            parts.append(f"{n_img} фото")
        if n_vid:
            parts.append(f"{n_vid} видео")
        self.count.configure(text=", ".join(parts) or "0 фото")
        bits = [Path(p).name for p in self.files[:6]]
        if self.conv_file:
            bits.append("HTML: " + Path(self.conv_file).name)
        if self.conv_dir:
            bits.append("папка: " + Path(self.conv_dir).name)
        self.files_lbl.configure(text=" · ".join(bits) or "фото и видео не выбраны")

    def _clear(self):
        if self.running:
            return
        self.files, self.conv_file, self.conv_dir = [], None, None
        self.pole = None
        self._show_files()
        self._fill([])

    # ---------------------------------------------------------- разметка
    def _mark(self):
        if not self.files:
            return self.app.toast("Сначала добавьте фото или видео")
        target = self.files[0]
        if video.is_video(target):
            items = video.frames(target, max_n=1)
            if not items:
                return self.app.toast("Не удалось извлечь кадр из видео")
            target = items[0]["path"]

        def done(h_px, l_px):
            try:
                self.shadow_ratio = float(l_px) / float(h_px) if h_px else None
            except (TypeError, ZeroDivisionError):
                self.shadow_ratio = None
            self.no_shadow = self.sun_overhead = False
            bits = []
            if self.shadow_ratio:
                bits.append(f"тень/высота {self.shadow_ratio:.2f}")
            if self.shadow_bearing is not None:
                bits.append(f"азимут тени {self.shadow_bearing:.0f}°")
            self.mark_lbl.configure(text=" · ".join(bits) or "разметка сохранена")

        def geom(g):
            try:
                cam = self.fields["cam_heading"].get().strip()
                if cam:
                    res = heading.shadow_azimuth((g["base"][0], g["base"][1]),
                                                 (g["tip"][0], g["tip"][1]),
                                                 g["W"], g["H"], 50.0, float(cam))
                    self.shadow_bearing = res[0] if res else None
            except Exception:  # noqa: BLE001
                self.shadow_bearing = None

        ShadowTool(self.app, target, done, on_geom=geom)

    def _no_shadow(self):
        self.shadow_ratio = self.shadow_bearing = None
        self.no_shadow = True
        self.sun_overhead = False
        self.mark_lbl.configure(text="тени нет")

    def _overhead(self):
        self.shadow_ratio = self.shadow_bearing = None
        self.sun_overhead = True
        self.no_shadow = False
        self.mark_lbl.configure(text="солнце сверху")

    # ---------------------------------------------------------- запуск
    def _stop(self):
        if self.cancel:
            self.cancel.set()
            self.status.configure(text="Останавливаю…")

    def _validate(self) -> str:
        import datetime as _dt
        import re as _re
        f = {k: v.get().strip() for k, v in self.fields.items()}
        gaz = self.app.get_gaz()
        if f["country"] and gaz:
            names = {str(v).lower() for v in gaz.countries.values()}
            isos = {str(k).lower() for k in gaz.countries}
            code = regions.country_iso(f["country"]).lower()
            if f["country"].lower() not in names and f["country"].lower() not in isos and code not in isos:
                return "Страна не найдена. Выберите из справочника."
        if f["region"]:
            names = {str(v).lower() for v in regions.RU_REGIONS.values()}
            if f["region"].lower() not in names:
                return "Область не найдена. Выберите из списка."
        if f["city"] and gaz:
            city = f["city"].lower()
            found = city in {str(k).lower() for k in getattr(gaz, "cyr_cities", {})} or any(
                str(c.get("name") or "").lower() == city
                for lst in gaz.cities.values() for c in lst)
            if not found:
                return "Город не найден. Проверьте написание."
        if f["date"]:
            try:
                _dt.datetime.strptime(f["date"], "%Y-%m-%d")
            except ValueError:
                return "Дата должна быть в формате ГГГГ-ММ-ДД."
        if f["time"]:
            if not _re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", f["time"]):
                return "Время должно быть в формате ЧЧ:ММ."
        if f["tz"]:
            try:
                from zoneinfo import ZoneInfo
                if not _re.fullmatch(r"[+-]?\d{1,2}(:\d{2})?", f["tz"]):
                    ZoneInfo(f["tz"])
            except Exception:  # noqa: BLE001
                return "Часовой пояс: +03:00, -5 или Europe/Moscow."
        if f["cam_heading"]:
            try:
                h = float(f["cam_heading"].replace(",", "."))
            except ValueError:
                return "Азимут камеры должен быть числом 0–360."
            if not 0 <= h <= 360:
                return "Азимут камеры должен быть 0–360."
        return ""

    def _run(self):
        if self.running:
            return
        if not self.files and not (self.conv_file and self.conv_dir):
            return self.app.toast("Добавьте фото, видео или папку переписки")
        problem = self._validate()
        if problem:
            self.status.configure(text=problem, text_color=C["bad"])
            return self.app.toast(problem)
        opts = auto.AutoOptions(
            country=self.fields["country"].get().strip(),
            region=self.fields["region"].get().strip(),
            city=self.fields["city"].get().strip(),
            tz=self.fields["tz"].get().strip(),
            date_s=self.fields["date"].get().strip(),
            time_s=self.fields["time"].get().strip(),
            conversation=self.conv_file or "",
            media_dir=self.conv_dir or "",
            photos=list(self.files),
            pole=self.pole,
            shadow_ratio=self.shadow_ratio,
            shadow_bearing=self.shadow_bearing,
            sun_overhead=self.sun_overhead,
            no_shadow=self.no_shadow,
            deep=bool(self.deep.get()),
            deep_web=bool(self.deep_web.get()),
            plants=bool(self.deep_plants.get()),
        )
        try:
            gaz0 = self.app.get_gaz()
            if opts.country:
                opts.country_iso = regions.country_iso(opts.country)
                for iso, name in gaz0.countries.items():
                    if name.lower() == opts.country.lower() or iso.lower() == opts.country.lower():
                        opts.country_iso = iso
                        break
            if opts.region:
                rev = {v.lower(): k for k, v in regions.RU_REGIONS.items()}
                opts.region_code = rev.get(opts.region.lower(), "")
        except Exception:  # noqa: BLE001
            pass
        self.running = True
        self.cancel = threading.Event()
        self.last_result = None
        self._t0 = None
        self._last_frac = 0.0
        self.report_btn.configure(state="disabled")
        self.map_btn.configure(state="disabled")
        self.go.configure(state="disabled")
        self.stop.configure(state="normal")
        self.prog.set(0)
        self._show_progress("Переписка…", 0.02)

        def say(msg, frac=None):
            self.app.events.put(("call", lambda: self._show_progress(msg, frac)))

        def work():
            try:
                r = auto.analyze(opts.photos, self.app.cfg, self.app.get_locator,
                                 self.app.get_gaz, opts, progress=say,
                                 cancel=self.cancel)
            except Exception as e:  # noqa: BLE001
                log.exception("авто")
                r = {"ok": False, "error": str(e), "regions": [], "places": [],
                     "skipped": [], "notes": []}
            self.app.events.put(("call", lambda: self._done(r)))

        threading.Thread(target=work, daemon=True).start()

    def _show_progress(self, msg, frac):
        import time
        if self._t0 is None:
            self._t0 = time.time()
        if frac is not None:
            self._last_frac = max(self._last_frac, max(0.0, min(1.0, float(frac))))
            self.prog.set(self._last_frac)
        eta = ""
        if self._t0 and 0.02 < self._last_frac < 0.99:
            elapsed = time.time() - self._t0
            remain = elapsed / self._last_frac * (1 - self._last_frac)
            if 3 <= remain <= 900:
                eta = f" · осталось ~{int(remain)} с"
        self.status.configure(text=str(msg) + eta)

    def _denied(self, message):
        self.running = False
        self.go.configure(state="normal")
        self.stop.configure(state="disabled")
        self.prog.set(0)
        self.status.configure(text="Недостаточно токенов", text_color=C["warn"])
        self._fill([(message, "warn")])

    def _done(self, r):
        self.running = False
        self.go.configure(state="normal")
        self.stop.configure(state="disabled")
        self.prog.set(1 if r.get("ok") else 0)
        self.last_result = r if r.get("ok") else None
        self.report_btn.configure(state="normal" if self.last_result else "disabled")
        self.map_btn.configure(state="normal" if self.last_result else "disabled")
        self.status.configure(text="Готово" if r.get("ok") else "Недостаточно данных")
        self._fill(self._report(r))
        self._publish_state(r)
        self.app.refresh_side_status()

    def _choose_city(self, name):
        if name and name != "—":
            self.fields["city"].set(name)
            self.status.configure(text=f"Выбран город: {name}. Нажми «Анализировать»")

    # ---------------------------------------------------------- кэш OSM
    def _download_city(self):
        pick = self.city_pick.get()
        name = pick if pick not in ("", "—", None) else self.fields["city"].get().strip()
        if not name:
            return self.app.toast("Укажи город или выбери кандидата")
        try:
            center = geocode.find_city(name, self.app.get_gaz())
        except Exception:  # noqa: BLE001
            center = None
        if not center:
            return self.app.toast(f"Город «{name}» не найден в справочнике")
        if getattr(self, "_osm_busy", False):
            return
        self._osm_busy = True
        self.osm_btn.configure(state="disabled")
        self.osm_lbl.configure(text=f"OSM: качаю {name}…")
        cancel = threading.Event()
        self._osm_cancel = cancel

        def say(msg, frac=None):
            self.app.events.put(("call", lambda: self.osm_lbl.configure(text=str(msg)[:140])))

        def work():
            try:
                from core import osm_cache
                r = osm_cache.download(float(center["lat"]), float(center["lon"]), 25.0,
                                       name, str(center.get("admin1") or ""),
                                       progress=say, cancel=cancel)
            except Exception as e:  # noqa: BLE001
                log.exception("кэш OSM")
                r = {"ok": False, "error": str(e)}
            self.app.events.put(("call", lambda: self._osm_done(name, r)))

        threading.Thread(target=work, daemon=True).start()

    def _osm_done(self, name, r):
        self._osm_busy = False
        self.osm_btn.configure(state="normal")
        if r.get("ok"):
            tail = " (частично, сервер обрезал)" if r.get("partial") else ""
            self.osm_lbl.configure(
                text=f"OSM: {name} — {r.get('count', 0)} объектов в кэше{tail}. "
                     f"Теперь поиск кафе и улиц работает без сети.")
        else:
            self.osm_lbl.configure(text=f"OSM: {name} — не скачалось: {r.get('error')}")

    # ---------------------------------------------------------- офлайн
    def apply_offline(self):
        """В офлайне сетевые кнопки не показываются вообще."""
        off = bool(self.app.cfg.get("offline"))
        try:
            if off:
                self.osm_btn.pack_forget()
                self.osm_lbl.pack_forget()
            else:
                self.osm_btn.pack(side="right")
                self.osm_lbl.pack(anchor="w", padx=PAD, pady=(0, 6), before=self.out)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------- пресеты дела
    def _apply_preset(self, name):
        p = presets.get(name)
        if not p:
            return
        for k, v in (p.get("fields") or {}).items():
            if k in self.fields:
                self.fields[k].set(str(v or ""))
        mode = p.get("shadow") or "auto"
        if mode == "none":
            self._no_shadow()
        elif mode == "overhead":
            self._overhead()
        elif mode == "skip":
            self._skip_mark()
        note = p.get("note") or ""
        self.preset_note.configure(text=note)
        self.status.configure(text=f"Пресет «{name}»: условия подставлены. "
                                   f"Добавьте материал и нажмите «Анализировать».")

    def _save_preset(self):
        dlg = ctk.CTkInputDialog(text="Название пресета дела:", title="Сохранить пресет")
        name = (dlg.get_input() or "").strip()
        if not name:
            return
        mode = "overhead" if self.sun_overhead else "none" if self.no_shadow else \
            "skip" if self.shadow_ratio is None and not self.pole else "auto"
        fields = {k: self.fields[k].get().strip() for k in presets.FIELDS}
        if presets.save(name, fields, mode):
            self.preset_pick.configure(values=presets.names())
            self.preset_pick.set(name)
            self.preset_note.configure(text="Пресет сохранён")
            self.app.toast(f"Пресет «{name}» сохранён")

    def _delete_preset(self):
        name = self.preset_pick.get()
        if not name or presets.is_builtin(name):
            return self.app.toast("Встроенный пресет удалить нельзя")
        if presets.delete(name):
            self.preset_pick.configure(values=presets.names())
            self.preset_pick.set(presets.names()[0])
            self.preset_note.configure(text=f"Пресет «{name}» удалён")

    # ---------------------------------------------------------- проверка
    def _check_install(self):
        self.status.configure(text="Проверяю установку…")
        self._fill([("Проверка установки…", "mute")])

        def work():
            try:
                r = selfcheck.run(self.app.cfg)
            except Exception as e:  # noqa: BLE001
                log.exception("самопроверка")
                r = {"items": [], "summary": f"ошибка: {e}", "ok": False}
            self.app.events.put(("call", lambda: self._check_done(r)))

        threading.Thread(target=work, daemon=True).start()

    def _check_done(self, r):
        marks = {"ok": "✓", "warn": "≈", "fail": "✗"}
        tags = {"ok": "plus", "warn": "warn", "fail": "minus"}
        lines = [(f"ПРОВЕРКА УСТАНОВКИ: {r.get('summary')}", "head"), ""]
        for i in r.get("items") or []:
            text = f"{marks.get(i['status'], '?')}  {i['name']}: {i['detail']}"
            if i["status"] != "ok" and i.get("fix"):
                text += f"  →  {i['fix']}"
            lines.append((text, tags.get(i["status"], "")))
        self._fill(lines)
        self.status.configure(text=str(r.get("summary") or "Готово"))

    # ---------------------------------------------------------- отчёт-дело
    def _save_case(self):
        if not self.last_result:
            return self.app.toast("Сначала запустите анализ")
        from datetime import datetime
        path = filedialog.asksaveasfilename(
            title="Сохранить дело", defaultextension=".html",
            initialfile=f"delo_{datetime.now():%Y%m%d_%H%M}.html",
            filetypes=[("HTML (самодостаточный)", "*.html"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            saved = case_report.save(self.last_result, path)
        except Exception as e:  # noqa: BLE001
            log.exception("отчёт-дело")
            return self.app.toast(f"Не удалось сохранить дело: {e}")
        self.status.configure(text=f"Дело сохранено: {saved}")
        self.app.toast("Дело сохранено: " + Path(saved).name)

    def _show_map(self):
        if not self.last_result:
            return self.app.toast("Сначала запустите анализ")
        try:
            from core import prob_map
            svg = prob_map.svg(self.last_result.get("places") or [])
            if not svg:
                return self.app.toast("Нет координат для карты")
            out = Path.home() / ".cache" / "GRASINT" / "prob_map.svg"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(svg, encoding="utf-8")
            T.open_path(out)
        except Exception as e:  # noqa: BLE001
            log.exception("карта вероятностей")
            self.app.toast(f"Не удалось показать карту: {e}")

    def _publish_state(self, r):
        """Отдать результат графу/истории, чтобы «Граф связей» не был пустым."""
        try:
            states = r.get("states") or []
            top = (r.get("places") or [{}])[0]
            if not states or not top:
                return
            st = states[0]
            if top.get("lat") is not None:
                st["point"] = pipeline.make_point(
                    top["lat"], top["lon"],
                    top.get("city") or top.get("label") or "авто", "auto")
            if not st.get("clip") and r.get("places"):
                st["clip"] = {"places": r["places"]}
            st["ocr"] = st.get("ocr") or {"tokens": r.get("ocr") or []}
            st["auto"] = {k: r.get(k) for k in
                          ("regions", "places", "pois", "date", "time", "tz_offset",
                           "weather", "terrain", "road", "skipped", "notes",
                           "filters", "confidence", "videos", "shadow_band", "time_check",
                           "weather_check")}
            for key in ("mapillary", "webcams", "web_search", "plants"):
                if r.get(key):
                    st[key] = r[key]
            self.app.sess = st
            path = st.get("file")
            if path:
                self.app.photo_graphs[path] = {
                    "path": path, "name": st.get("name") or Path(path).name,
                    "point": st.get("point"), "clip": st.get("clip"),
                    "ocr": st.get("ocr"), "exif": st.get("exif"),
                    "mapillary": st.get("mapillary"), "webcams": st.get("webcams"),
                    "web_search": st.get("web_search"),
                    "updated": __import__("time").time(),
                }
            history.save(st)
            page = self.app.pages.get("notebook")
            if page is not None:
                page._refresh()
            cities = []
            for p in r.get("places") or []:
                c = p.get("city") or ""
                if c and c not in cities:
                    cities.append(c)
            if cities:
                self.city_pick.configure(values=cities[:20])
                self.city_pick.set(cities[0])
        except Exception:  # noqa: BLE001
            log.exception("не удалось передать результат в граф")

    def _report(self, r):
        """Список строк или (строка, тег): теги plus / minus / head / mute / warn."""
        if r.get("error"):
            return [("Ошибка: " + r["error"], "warn")]
        lines = []
        conf = r.get("confidence") or {}
        if conf.get("level"):
            gap = conf.get("gap")
            tail = f" · отрыв {gap:.1f} балла" if gap is not None else ""
            tag = {"высокая": "plus", "средняя": "mute"}.get(conf["level"], "warn")
            lines.append((f"УВЕРЕННОСТЬ: {conf['level']}{tail}", tag))
            if conf["level"] == "низкая":
                lines.append(("Данных мало: топ-2 почти равны. Укажи область или город, "
                              "добавь фото — тогда ответ станет точнее.", "mute"))
            for hint in conf.get("hints") or []:
                lines.append(("   → " + hint, "mute"))
            lines.append("")

        regions = r.get("regions") or []
        if regions:
            lines.append(("ВЕРОЯТНЫЕ ОБЛАСТИ", "head"))
            for i, reg in enumerate(regions, 1):
                lines.append((f"{i}. {reg['label']} · балл {reg['score']}", ""))
                for p in reg["points"]:
                    bits = [p.get("city") or p.get("label") or "",
                            f"{p['lat']:.4f}, {p['lon']:.4f}"]
                    if p.get("sun"):
                        bits.append("солнце " + str(p["sun"].get("status")))
                    if p.get("score") is not None:
                        bits.append(f"балл {p['score']}")
                    if p.get("shadow_lat") in ("ok", "near", "far"):
                        bits.append("широта по тени " + str(p["shadow_lat"]))
                    lines.append(("   • " + " · ".join(x for x in bits if x), "mute"))
                lines.append("")
        else:
            lines += [("Области не определились.", "mute"), ""]

        places = r.get("places") or []
        why_places = [p for p in places if p.get("why")]
        if why_places:
            lines.append(("ПОЧЕМУ ЭТОТ ГОРОД", "head"))
            for i, p in enumerate(why_places[:3], 1):
                name = p.get("city") or p.get("label") or f"{p['lat']:.3f}, {p['lon']:.3f}"
                lines.append((f"{i}. {name} · балл {p.get('score')}", ""))
                items = [w for w in p["why"] if abs(float(w.get("delta") or 0)) > 0.001]
                items.sort(key=lambda w: -abs(float(w["delta"])))
                for w in items[:8]:
                    d = float(w["delta"])
                    lines.append((f"   {d:+.1f}  {w['label']}", "plus" if d > 0 else "minus"))
                lines.append("")

        filters = r.get("filters") or []
        if filters:
            lines.append(("ЧТО ОТСЕКЛО", "head"))
            for f in filters:
                note = f" · {f['note']}" if f.get("note") else ""
                lines.append((f"• {f['name']}: убрано {f['dropped']} из {f['before']}, "
                              f"осталось {f['kept']}{note}", "mute"))
            lines.append("")

        sband = r.get("shadow_band")
        if sband:
            lines.append(("ШИРОТА ПО ТЕНИ", "head"))
            lines.append((shadow_lat.text(sband), "mute"))
            lines.append(("Проверка по времени и поясу; долгота берётся по меридиану пояса.", "mute"))
            lines.append("")

        videos = r.get("videos") or []
        if videos:
            lines.append(("ВИДЕО", "head"))
            for v in videos:
                dur = float(v.get("duration") or 0)
                bits = [f"{int(dur) // 60}:{int(dur) % 60:02d}"]
                if v.get("width"):
                    bits.append(f"{v['width']}×{v['height']}")
                if v.get("fps"):
                    bits.append(f"{v['fps']:g} к/с")
                bits.append("со звуком" if v.get("has_audio") else "без звука")
                lines.append((f"• {v.get('name')} · " + " · ".join(bits), ""))
                if v.get("created"):
                    lines.append((f"   снято (в контейнере): {v['created']}", "mute"))
                gps = v.get("gps") or {}
                if gps.get("lat") is not None:
                    lines.append((f"   GPS: {gps['lat']:.5f}, {gps['lon']:.5f}", "plus"))
                if v.get("make") or v.get("model"):
                    lines.append(("   камера: " + " ".join(
                        x for x in (v.get("make"), v.get("model")) if x), "mute"))
                fr = v.get("frames") or []
                if fr:
                    lines.append((f"   кадров: {len(fr)} · " +
                                  ", ".join(str(f.get("time") or "") for f in fr[:12]), "mute"))
                if v.get("contact_sheet"):
                    lines.append((f"   лист кадров: {v['contact_sheet']}", "mute"))
            lines.append("")

        lines.append((f"Дата: {r.get('date') or '—'}  Время: {r.get('time') or '—'}  "
                      f"Пояс: {r.get('tz_offset') if r.get('tz_offset') is not None else '—'}", ""))
        tcheck = r.get("time_check") or {}
        if tcheck.get("sources"):
            lines.append(("СВЕРКА ВРЕМЕНИ", "head"))
            for s in tcheck["sources"]:
                lines.append((f"• {s.get('source')}: {s.get('date') or '—'} "
                              f"{s.get('time') or '—'}", "mute"))
            for c in tcheck.get("conflicts") or []:
                lines.append(("   ✗ " + c, "minus"))
            lines.append("")
        wcheck = r.get("weather_check") or {}
        if wcheck.get("total"):
            ok = wcheck.get("matched", 0)
            tag = "plus" if ok == wcheck["total"] else "warn" if ok else "minus"
            lines.append((f"СВЕРКА ПОГОДЫ: «{wcheck.get('label')}» подходит "
                          f"{ok} из {wcheck['total']} кандидатов", tag))
            lines.append("")
        if r.get("weather", {}).get("label"):
            lines.append((f"Погода из переписки: {r['weather']['label']} {r['weather']['temp']}", ""))
        if r.get("terrain"):
            lines.append(("Рельеф фото: " + ", ".join(f"{k} {v * 100:.0f}%" for k, v in
                                                      sorted(r["terrain"].items(), key=lambda x: -x[1])), ""))
        if r.get("road"):
            lines.append(("Дорога: " + ", ".join(f"{k} {v * 100:.0f}%" for k, v in
                                                 sorted(r["road"].items(), key=lambda x: -x[1])[:4]), ""))
        if r.get("ocr"):
            lines.append(("Надписи: " + ", ".join(r["ocr"][:20]), ""))
        mp = r.get("mapillary") or {}
        if mp.get("items"):
            lines += [("", ""), ("MAPILLARY: снимки рядом", "head")]
            for it in mp["items"][:6]:
                lines.append((f"• схожесть {float(it.get('sim') or 0) * 100:.0f}% · "
                              f"{it.get('dist_m', '?')} м · {it.get('verdict', '')}", "mute"))
        cams = r.get("webcams") or {}
        if cams.get("items"):
            lines += [("", ""), (f"КАМЕРЫ РЯДОМ: {len(cams['items'])}", "head")]
            for it in cams["items"][:5]:
                lines.append((f"• {it.get('verdict') or it.get('name') or 'камера'} · "
                              f"{it.get('dist_m', '?')} м", "mute"))
        ws = r.get("web_search") or {}
        if ws.get("candidates"):
            lines += [("", ""), ("ПОХОЖИЕ ФОТО В СЕТИ", "head")]
            for c in ws["candidates"][:6]:
                bits = [f"схожесть {float(c.get('sim') or 0) * 100:.0f}%"]
                if c.get("address"):
                    bits.append(str(c["address"]))
                if c.get("page") or c.get("source"):
                    bits.append(str(c.get("page") or c.get("source"))[:80])
                lines.append(("• " + " · ".join(bits), "mute"))
        plants = r.get("plants") or {}
        pls = [p for p in (plants.get("plants") or []) if p.get("top")]
        if pls:
            lines += [("", ""), ("РАСТЕНИЯ", "head")]
            for p in pls[:5]:
                top = p.get("top") or {}
                lines.append((f"• {top.get('scientificName', '?')} "
                              f"{float(top.get('score') or 0) * 100:.0f}%"
                              + (f" · {p['local']['name']}" if p.get("local") else ""), "mute"))
        if r.get("pois"):
            lines += [("", ""), ("НАЙДЕННЫЕ КАФЕ / МАГАЗИНЫ / УЛИЦЫ:", "head")]
            for h in r["pois"][:8]:
                addr = h.get("address") or h.get("street") or "адрес не указан"
                lines.append((f"• «{h['name']}» — {h.get('city') or ''}, {addr} · "
                              f"совпадение {h['score'] * 100:.0f}% · {h['dist_m']} м от центра", ""))
        if r.get("skipped"):
            lines.append(("Пропущено: " + ", ".join(r["skipped"]), "mute"))
        if r.get("notes"):
            lines.append(("Заметки: " + "; ".join(r["notes"][:8]), "mute"))
        if r.get("conversation"):
            facts = r["conversation"].get("facts") or []
            if facts:
                lines += [("", ""), ("ИЗ ПЕРЕПИСКИ:", "head")] + [("• " + x[:180], "")
                                                                 for x in facts[:10]]
        return lines
