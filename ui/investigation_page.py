"""Страница «Расследование»: 5–20 фото одного места, общие кандидаты и пересечения."""
import threading
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image

from core import auto, conversation, investigation, logbus, osm, video
from . import theme as T
from .theme import C, PAD

log = logbus.get("ui")
MAX_PHOTOS = 20


class InvestigationPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        self.files = []
        self.media = []
        self.states = []
        self.cancel = None
        self.running = False

        T.title(self.body, "Расследование: несколько фото",
                sub="Добавьте 5–20 снимков одного места. GRASINT анализирует каждый и складывает "
                    "кандидатов в общие кластеры: GPS весит больше, гипотезы GeoCLIP — меньше.")

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        T.label(c, "HTML переписки", 14, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        T.muted(c, "Вставьте выгрузку чата: факты о пользователе, фото, пояс собеседника и кафе по расстоянию. "
                   "Это эвристика, а не точный вывод.", 11, wraplength=800).pack(anchor="w", padx=18)
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(8, 4))
        self.conv_btn = T.button(row, "Выбрать HTML…", self._pick_html, "ghost", width=150)
        self.conv_btn.pack(side="left")
        self.conv_dir_btn = T.button(row, "Папка выгрузки…", self._pick_dir, "ghost", width=160)
        self.conv_dir_btn.pack(side="left", padx=8)
        T.muted(row, "Мой пояс, ч", 11).pack(side="left", padx=(12, 4))
        self.conv_tz = T.entry(row, 70)
        self.conv_tz.insert(0, "+3")
        self.conv_tz.pack(side="left")
        T.muted(row, "Город", 11).pack(side="left", padx=(12, 4))
        self.conv_city = T.entry(row, 170, placeholder_text="например Москва")
        self.conv_city.pack(side="left")
        self.conv_go = T.button(row, "Разобрать", self._run_conv, "primary", width=120)
        self.conv_go.pack(side="left", padx=8)
        self.conv_info = T.muted(c, "файл не выбран", 11)
        self.conv_info.pack(anchor="w", padx=18, pady=(2, 4))
        self.conv_out = T.textbox(c, height=220, mono=False)
        self.conv_out.pack(fill="x", padx=18, pady=(0, 14))
        self._conv_file = None
        self._conv_dir = None

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(14, 8))
        T.button(row, "Добавить фото", self._add, "primary", width=170).pack(side="left")
        T.button(row, "Видео", self._add_video, "ghost", width=100).pack(side="left", padx=8)
        T.button(row, "Текущее из «Анализа»", self._add_current, "ghost", width=180).pack(side="left")
        T.button(row, "Очистить", self._clear, "quiet", width=100).pack(side="left", padx=8)
        self.count = T.muted(row, "0 фото", 12)
        self.count.pack(side="right")
        self.list_box = ctk.CTkScrollableFrame(c, fg_color="transparent", height=180,
                                                scrollbar_button_color=C["line"],
                                                scrollbar_button_hover_color=C["idle"])
        self.list_box.pack(fill="x", padx=18, pady=(0, 14))

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(16, 6))
        self.go = T.button(row, "Анализировать все", self._run, "primary", width=220, height=42)
        self.go.pack(side="left")
        self.stop = T.button(row, "Стоп", self._stop, "ghost", width=80, height=42)
        self.stop.pack(side="left", padx=8)
        self.stop.configure(state="disabled")
        self.prog = T.progress(c, 520)
        self.prog.set(0)
        self.prog.pack(anchor="w", padx=18, pady=(4, 2))
        self.status = T.muted(c, "Добавьте фото и нажмите «Анализировать все».", 12, wraplength=800)
        self.status.pack(anchor="w", padx=18, pady=(0, 14))

        c = T.card(self.body)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        row = ctk.CTkFrame(c, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(14, 4))
        self.auto_go = T.button(row, "Разобрать материал целиком", self._run_auto,
                               "ghost", width=280, height=40)
        self.auto_go.pack(side="left")
        T.muted(row, "переписка + фото + видео → 1–2 области", 11).pack(side="left", padx=12)
        T.muted(c, "Полный разбор: сам определяет дату, пояс и фильтры по переписке, "
                   "фото и видео. Результат ниже.", 11, wraplength=800).pack(anchor="w", padx=18)
        self.auto_out = T.textbox(c, height=240, mono=False)
        self.auto_out.pack(fill="x", padx=18, pady=(8, 14))
        self.auto_out.insert("1.0", "Здесь появится полный разбор материала.")
        self.auto_out.configure(state="disabled")

        self.results = ctk.CTkFrame(self.body, fg_color="transparent")
        self.results.pack(fill="x", padx=PAD, pady=(0, 12))

        self._render_files()

    # ------------------------------------------------------- переписка ----
    def _pick_html(self):
        p = filedialog.askopenfilename(title="HTML переписки",
                                       filetypes=[("HTML", "*.html *.htm"), ("Все файлы", "*.*")])
        if p:
            self._conv_file = p
            self.conv_info.configure(text=Path(p).name)

    def _pick_dir(self):
        p = filedialog.askdirectory(title="Папка выгрузки Telegram (files + HTML)")
        if not p:
            return
        self._conv_dir = p
        root = Path(p)
        htmls = sorted(root.rglob("*.html"), key=lambda x: x.stat().st_size, reverse=True)
        if htmls:
            self._conv_file = str(htmls[0])
        imgs = [str(x) for x in root.rglob("*")
                if x.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}]
        if imgs:
            self._add_paths(imgs)
        if htmls:
            self.conv_info.configure(text=f"{Path(self._conv_file).name} · папка: {root.name} · фото: {len(imgs)}")
        else:
            self.conv_info.configure(text=f"HTML в папке не найден · фото: {len(imgs)}")
            self.app.toast("В папке нет .html — выберите HTML вручную")

    def _run_conv(self):
        if not self._conv_file:
            return self.app.toast("Сначала выберите HTML-файл")
        try:
            tz = float(self.conv_tz.get().replace(",", "."))
        except ValueError:
            return self.app.toast("Пояс укажите числом, например +3")
        city = self.conv_city.get().strip()
        self.conv_go.configure(state="disabled")
        self.conv_info.configure(text="Разбираю…")
        set_text = lambda text: (self.conv_out.configure(state="normal"),
                                 self.conv_out.delete("1.0", "end"),
                                 self.conv_out.insert("1.0", text),
                                 self.conv_out.configure(state="disabled"))
        def work():
            try:
                r = conversation.analyze(self._conv_file, tz, city, gaz=self.app.gaz,
                                         media_dir=self._conv_dir)
                media = r.get("media") or []
                lines = [f"Символов: {r['chars']} · фото-ссылок: {len(r['photos'])} · "
                         f"файлов в папке: {len(media)} · фактов: {len(r['facts'])}",
                         "", "ФАКТЫ:"]
                lines += ["• " + x for x in r["facts"][:80]] or ["—"]
                if r["photos"]:
                    lines += ["", "ФОТО/ССЫЛКИ:"] + ["• " + x[:180] for x in r["photos"][:40]]
                if media:
                    lines += ["", "ФАЙЛЫ ИЗ ПАПКИ:"] + ["• " + Path(x).name for x in media[:60]]
                elif self._conv_dir is None:
                    lines += ["", "В HTML нет локальных фото. Нажми «Папка выгрузки…» и выбери папку Telegram export."]
                if r["tz"].get("hits"):
                    lines += ["", "ПОЯС СОБЕСЕДНИКА (приблизительно):"]
                    for h in r["tz"]["hits"][:5]:
                        lines.append(f"• через {h['hours']} ч, время {h['message_time']} → подъём "
                                     f"{h['wake']}, пояс ~{h['offset']:+.1f}")
                if r.get("walk"):
                    lines += ["", f"ПЕШКОМ: {r['walk'][0]}–{r['walk'][1]} м"]
                if r["cafes"]:
                    lines += ["", "КАФЕ В ЭТОМ РАДИУСЕ:"]
                    for c in r["cafes"][:40]:
                        lines.append(f"• {c['name']} — {c['dist_m']} м, {c['lat']:.6f}, {c['lon']:.6f}")
                elif city and r.get("walk"):
                    lines += ["", "Кафе не найдены или Overpass недоступен."]
                def done():
                    set_text("\n".join(lines))
                    if media:
                        self._add_paths(media)
                    self.conv_info.configure(text=f"Готово · фото добавлено: {len(media)}")
                    self.conv_go.configure(state="normal")
                self.app.events.put(("call", done))
            except Exception as e:  # noqa: BLE001
                log.exception("разбор переписки")
                self.app.events.put(("call", lambda e=e: (self.conv_info.configure(text=str(e)[:200]),
                                                         self.conv_go.configure(state="normal"))))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ файлы ----
    def _valid(self, path):
        p = Path(path)
        if p.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}:
            return False
        try:
            with Image.open(p) as im:
                im.verify()
            return True
        except Exception:  # noqa: BLE001
            return False

    def _add(self):
        paths = filedialog.askopenfilenames(title="Фото одного места",
                                            filetypes=[("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff")])
        self._add_paths(paths)

    def _add_video(self):
        paths = filedialog.askopenfilenames(
            title="Видео для полного разбора",
            filetypes=[("Видео", "*.mp4 *.mov *.m4v *.mkv *.avi *.webm *.3gp"),
                       ("Все файлы", "*.*")])
        for p in paths:
            if p not in self.media and video.is_video(p):
                self.media.append(p)
        self._render_files()

    def _add_current(self):
        f = (self.app.sess or {}).get("file")
        if f:
            self._add_paths([f])
        else:
            self.app.toast("На «Анализе» нет фото")

    def _add_paths(self, paths):
        for p in paths:
            if len(self.files) >= MAX_PHOTOS:
                self.app.toast(f"Не больше {MAX_PHOTOS} фото")
                break
            if not self._valid(p):
                self.app.toast(f"Пропущено (не изображение): {Path(p).name}")
                continue
            if p not in self.files:
                self.files.append(p)
        self._render_files()

    def _remove(self, path):
        if self.running:
            return
        self.files = [p for p in self.files if p != path]
        self._render_files()

    def reset(self):
        if self.cancel is not None:
            self.cancel.set()
        self.running = False
        self.files = []
        self.media = []
        self.states = []
        self._render_files()
        self._show_empty()

    def _clear(self):
        if self.running:
            return
        self.files = []
        self.media = []
        self.states = []
        self._render_files()
        self._show_empty()

    def _render_files(self):
        for w in self.list_box.winfo_children():
            w.destroy()
        if not self.files:
            T.muted(self.list_box, "Фото пока нет.", 12).pack(anchor="w", padx=10, pady=8)
        for i, p in enumerate(self.files, 1):
            row = ctk.CTkFrame(self.list_box, fg_color="transparent")
            row.pack(fill="x", pady=2)
            T.label(row, f"{i}. {Path(p).name}", 12).pack(side="left", padx=(6, 0))
            T.button(row, "Убрать", lambda q=p: self._remove(q), "quiet", width=70, height=24).pack(side="right")
        n_vid = len(self.media)
        self.count.configure(text=f"{len(self.files)} фото" +
                             (f", {n_vid} видео" if n_vid else ""))

    # ------------------------------------------------------------ запуск ----
    def _run(self):
        if self.running:
            return
        if self.app.busy:
            self.app.toast("Дождитесь окончания одиночного анализа")
            return
        if not self.files:
            self.app.toast("Добавьте фото")
            return
        self.running = True
        self.cancel = threading.Event()
        self.go.configure(state="disabled")
        self.auto_go.configure(state="disabled")
        self.stop.configure(state="normal")
        self.prog.set(0)
        self.status.configure(text="Начинаю…")
        for w in self.results.winfo_children():
            w.destroy()
        files = list(self.files)
        threading.Thread(target=self._work, args=(files, self.cancel), daemon=True).start()

    def _run_auto(self):
        if self.running:
            return
        if self.app.busy:
            self.app.toast("Дождитесь окончания одиночного анализа")
            return
        if not self.files and not self.media and not (self._conv_file or self._conv_dir):
            self.app.toast("Добавьте переписку, фото или видео")
            return
        opts = auto.AutoOptions(
            city=self.conv_city.get().strip(),
            tz=self.conv_tz.get().strip(),
            conversation=self._conv_file or "",
            media_dir=self._conv_dir or "",
            photos=list(self.files) + list(self.media),
        )
        self.running = True
        self.cancel = threading.Event()
        self.go.configure(state="disabled")
        self.auto_go.configure(state="disabled")
        self.stop.configure(state="normal")
        self.prog.set(0)
        self.status.configure(text="Полный разбор: переписка…")

        def say(msg, frac=None):
            self.app.events.put(("call", lambda m=msg, f=frac: self._progress(m, f)))

        def work():
            try:
                r = auto.analyze(opts.photos, self.app.cfg, self.app.get_locator,
                                 self.app.get_gaz, opts, progress=say, cancel=self.cancel)
            except Exception as e:  # noqa: BLE001
                log.exception("полный разбор")
                r = {"ok": False, "error": str(e)}
            self.app.events.put(("call", lambda r=r: self._auto_done(r)))

        threading.Thread(target=work, daemon=True).start()

    def _auto_done(self, r):
        self._finish()
        self.prog.set(1 if r.get("ok") else 0)
        self.status.configure(text="Полный разбор готов" if r.get("ok") else "Полный разбор: мало данных")
        text = self._auto_text(r)
        self.auto_out.configure(state="normal")
        self.auto_out.delete("1.0", "end")
        self.auto_out.insert("1.0", text)
        self.auto_out.configure(state="disabled")

    def _auto_text(self, r) -> str:
        if r.get("error"):
            return "Ошибка: " + str(r["error"])
        out = []
        conf = r.get("confidence") or {}
        if conf.get("level"):
            gap = conf.get("gap")
            out.append("Уверенность: " + str(conf["level"]) +
                       (f" · отрыв {gap:.1f}" if gap is not None else ""))
            for hint in conf.get("hints") or []:
                out.append("  → " + str(hint))
            out.append("")
        regions = r.get("regions") or []
        if regions:
            out.append("ВЕРОЯТНЫЕ ОБЛАСТИ:")
            for reg in regions:
                out.append(f"  {reg.get('label')} · балл {reg.get('score')}")
                for p in reg.get("points") or []:
                    bits = [p.get("city") or p.get("label") or "",
                            f"{float(p.get('lat')):.4f}, {float(p.get('lon')):.4f}"]
                    out.append("    • " + " · ".join(x for x in bits if x))
            out.append("")
        places = r.get("places") or []
        if places:
            out.append("ГОРОДА:")
            for p in places[:5]:
                out.append(f"  {p.get('city') or p.get('label') or '—'} · балл {p.get('score')}")
            out.append("")
        if r.get("date") or r.get("time"):
            out.append(f"Дата и время: {r.get('date') or '—'} {r.get('time') or ''}".rstrip())
        filters = r.get("filters") or []
        if filters:
            out.append("Отсекло фильтров: " + ", ".join(
                f"{f.get('name')} (убрано {f.get('dropped')})" for f in filters))
        for note in (r.get("notes") or [])[:5]:
            out.append("• " + str(note))
        skipped = r.get("skipped") or []
        if skipped:
            out.append("Пропущено: " + ", ".join(map(str, skipped[:5])))
        return "\n".join(out) or "Данных для вывода мало."

    def _stop(self):
        if self.cancel is not None:
            self.cancel.set()
        self.status.configure(text="Останавливаю…")

    def _work(self, files, cancel):
        def say(msg, frac=None):
            self.app.events.put(("call", lambda m=msg, f=frac: self._progress(m, f)))

        try:
            states = investigation.analyze(files, self.app.cfg, self.app.get_locator,
                                           gaz_fn=self.app.get_gaz, progress=say, cancel=cancel)
            clusters = investigation.consensus(states, get_gaz=self.app.get_gaz)
            shared = investigation.shared_ocr(states)
        except Exception as e:  # noqa: BLE001
            log.exception("мульти-фото")
            self.app.events.put(("call", lambda e=e: self._failed(str(e))))
            return
        self.app.events.put(("call", lambda: self._done(states, clusters, shared)))

    def _progress(self, msg, frac):
        self.status.configure(text=msg)
        if frac is not None:
            self.prog.set(max(0.0, min(1.0, float(frac))))

    def _finish(self):
        self.running = False
        self.cancel = None
        self.go.configure(state="normal")
        self.auto_go.configure(state="normal")
        self.stop.configure(state="disabled")

    def _failed(self, text):
        self._finish()
        self.status.configure(text=f"Ошибка: {text[:300]}")

    def _done(self, states, clusters, shared):
        self._finish()
        self.states = states
        self.prog.set(1.0)
        self.status.configure(text=f"Готово: {len(states)} фото, {len(clusters)} кластеров.")
        self._show(states, clusters, shared)

    # ------------------------------------------------------------ вывод ----
    def _show_empty(self):
        for w in self.results.winfo_children():
            w.destroy()
        c = T.card(self.results)
        c.pack(fill="x")
        T.muted(c, "Здесь появятся общие кандидаты по всем фото.", 13).pack(anchor="w", padx=18, pady=18)

    def _show(self, states, clusters, shared):
        for w in self.results.winfo_children():
            w.destroy()

        c = T.card(self.results)
        c.pack(fill="x", pady=(0, 10))
        T.label(c, "Итог", 15, weight="bold").pack(anchor="w", padx=18, pady=(14, 4))
        gps = sum(1 for s in states if (s.get("point") or {}).get("source") == "exif")
        T.muted(c, f"Фото: {len(states)}  ·  с GPS: {gps}  ·  кластеров: {len(clusters)}", 12).pack(
            anchor="w", padx=18, pady=(0, 12))

        for i, cl in enumerate(clusters, 1):
            card = T.card(self.results)
            card.pack(fill="x", pady=(0, 8))
            T.label(card, f"{i}. {cl['label'] or 'кандидат'}", 16, weight="bold").pack(
                anchor="w", padx=18, pady=(12, 2))
            T.label(card, f"{cl['lat']:.5f}, {cl['lon']:.5f}", 15, mono=True).pack(anchor="w", padx=18)
            T.muted(card, f"фото: {cl['photos']}  ·  вес: {cl['score']:.2f}  ·  разброс: "
                          f"{cl['spread_km']:.0f} км  ·  {', '.join(cl['sources'])}",
                    12, wraplength=800).pack(anchor="w", padx=18, pady=(2, 6))
            T.button(card, "OpenStreetMap", lambda la=cl["lat"], lo=cl["lon"]: T.open_url(osm.osm_url(la, lo)),
                     "ghost", width=150, height=28).pack(anchor="w", padx=18, pady=(0, 12))

        c = T.card(self.results)
        c.pack(fill="x")
        T.label(c, "По фото", 14, weight="bold").pack(anchor="w", padx=18, pady=(12, 4))
        for i, st in enumerate(states, 1):
            pt = st.get("point") or {}
            top = ((st.get("clip") or {}).get("places") or [{}])[0]
            label = pt.get("label") or top.get("city") or "—"
            if pt.get("lat") is not None:
                label += f"  ({pt['lat']:.4f}, {pt['lon']:.4f})"
            T.muted(c, f"{i}. {st.get('name', '')} — {label}", 12, wraplength=800).pack(
                anchor="w", padx=18, pady=2)
        if shared:
            T.muted(c, "Общие надписи: " + ", ".join(shared[:15]), 12, wraplength=800).pack(
                anchor="w", padx=18, pady=(8, 12))
        else:
            T.muted(c, " ", 8).pack(anchor="w")
