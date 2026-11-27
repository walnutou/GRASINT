"""Страница «Растения»: справочник видов РФ, ареалы, PlantNet."""
import threading
from pathlib import Path
from tkinter import filedialog
from .image_viewer import ImageViewer
import customtkinter as ctk
from PIL import Image, ImageOps
import time
from core import plant_auto, vegetation
from core.paths import CACHE_DIR
from . import inputs
from . import theme as T
from .theme import C, PAD


class PlantsPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        b = self.body
        T.title(b, "Растения и ареалы")
        row = ctk.CTkFrame(b, fg_color="transparent")
        row.pack(fill="x", padx=PAD, pady=(0, 12))
        T.button(row, "← В Местность", lambda: self.app.goto("terrain"), "ghost", width=160).pack(side="left")

        # ---- поиск по каталогу ----
        c = T.card(b)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        r = ctk.CTkFrame(c, fg_color="transparent")
        r.pack(fill="x", padx=18, pady=(14, 8))
        self.q = ctk.StringVar()
        self.q.trace_add("write", lambda *_: self._filter())
        pq = T.entry(r, 420, textvariable=self.q, placeholder_text="Поиск по названию или латыни…")
        inputs.name(pq, max_len=40)
        pq.pack(side="left")
        r2 = ctk.CTkFrame(c, fg_color="transparent")
        r2.pack(fill="x", padx=18, pady=(0, 14))
        self.active_lbl = T.muted(r2, "Вид не выбран — поиск по растениям не ограничивается.", 12)
        self.active_lbl.pack(side="left")
        T.button(r2, "Снять вид", self._clear_active, "quiet", width=120).pack(side="right")

        # ---- список видов ----
        c = T.card(b)
        c.pack(fill="x", padx=PAD, pady=(0, 12))
        th = ctk.CTkFrame(c, fg_color="transparent")
        th.pack(fill="x", padx=18, pady=(14, 6))
        T.label(th, "Виды", 14, weight="bold").pack(side="left")
        self.cnt = T.muted(th, "", 12)
        self.cnt.pack(side="left", padx=10)
        self.list_box = ctk.CTkScrollableFrame(c, fg_color="transparent", height=260,
                                                scrollbar_button_color=C["line"],
                                                scrollbar_button_hover_color=C["idle"])
        self.list_box.pack(fill="x", padx=18, pady=(0, 14))

        # ---- детали выбранного вида ----
        self.detail_card = T.card(b)
        self.detail_card.pack(fill="x", padx=PAD, pady=(0, 12))

        # ---- Определить растение по фото ----
        c = T.card(b)
        c.pack(fill="x", padx=PAD, pady=(0, 24))
        head = ctk.CTkFrame(c, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(14, 6))
        T.label(head, "Определить растение по фото", 14, weight="bold").pack(side="left")
        self.pn_btn = T.button(head, "Определить через PlantNet", self._identify, "primary", width=240)
        self.pn_btn.pack(side="right")
        self.pn_auto = ctk.CTkSwitch(head, text="Найти растения на фото сам (ИИ)", font=T.font(12))
        self.pn_auto.select()
        self.pn_auto.pack(side="right", padx=(0, 14))

        # дроп-зона
        self.pn_drop = ctk.CTkFrame(c, height=380, fg_color=C["card2"], corner_radius=2,
                                     border_width=2, border_color=C["line"])
        self.pn_drop.pack(fill="x", padx=18, pady=(4, 8))
        self.pn_drop.pack_propagate(False)
        self.pn_drop.drop_handler = self._pn_drop_file               # файл, брошенный сюда, — фото растения (не анализ)
        self.pn_inner = ctk.CTkFrame(self.pn_drop, fg_color="transparent")
        self.pn_inner.place(relx=0.5, rely=0.5, anchor="center")
        self.pn_prev = ctk.CTkLabel(self.pn_inner, text="", fg_color="transparent")
        self.pn_title = T.label(self.pn_inner, "Перетащите изображение сюда", 18, weight="bold", anchor="center")
        self.pn_title.pack()
        self.pn_hint = T.muted(
            self.pn_inner,
            "или нажмите  ·  Ctrl+V — вставить",
            12, anchor="center", justify="center")
        self.pn_hint.pack(pady=(6, 0))
        for w in (self.pn_drop, self.pn_inner, self.pn_prev, self.pn_title, self.pn_hint):
            w.bind("<ButtonPress-1>", self._pn_press)
            w.bind("<ButtonRelease-1>", self._pn_release)
            w.bind("<Double-Button-1>", self._pn_double)
            try:
                w.configure(cursor="hand2")
            except Exception:  # noqa: BLE001
                pass
        self._pn_click_timer = None
        self._pn_press_pos = None
    
        # источник под дроп-зоной
        src_row = ctk.CTkFrame(c, fg_color="transparent")
        src_row.pack(fill="x", padx=18, pady=(0, 4))
        self.pn_src = T.muted(src_row, "", 11)
        self.pn_src.pack(side="left")
        T.button(src_row, "Сбросить на Analysis", self._pn_reset_to_analysis, "quiet",
                 width=170, height=24).pack(side="right")

        self.pn_status = T.muted(c, "", 12, wraplength=780)
        self.pn_status.pack(anchor="w", padx=18, pady=(4, 4))
        self.pn_results = ctk.CTkFrame(c, fg_color="transparent", height=0)
        self.pn_results.pack(fill="x", padx=18, pady=(4, 14))

        self._detail_img = None
        self._plants = []
        self._selected = None
        self._own_photo = None

        self._filter()
        self._show_empty()
        self._update_pn_preview()

    # ---------- список видов ----------
    def _filter(self):
        for w in self.list_box.winfo_children():
            w.destroy()
        self._plants = vegetation.search(self.q.get())
        self.cnt.configure(text=f"{len(self._plants)} из {len(vegetation.load())}")
        if not self._plants:
            T.muted(self.list_box, "Ничего не найдено", 12).pack(anchor="w", padx=12, pady=8)
            return
        by_kind = {}
        for p in self._plants:
            by_kind.setdefault(vegetation.KIND_RU.get(p.get("kind", ""), "Другое"), []).append(p)
        for kind, items in by_kind.items():
            T.label(self.list_box, kind, 13, C["accent"], weight="bold").pack(anchor="w", padx=8, pady=(8, 4))
            row = ctk.CTkFrame(self.list_box, fg_color="transparent")
            row.pack(fill="x", padx=4, pady=1)
            for i, p in enumerate(items):
                T.button(row, p["name"], lambda x=p: self._show(x), "quiet",
                         width=340, height=28, anchor="w").grid(
                    row=i // 2, column=i % 2, sticky="ew", padx=2, pady=1)
            row.grid_columnconfigure(0, weight=1)
            row.grid_columnconfigure(1, weight=1)

    def _show_empty(self):
        for w in self.detail_card.winfo_children():
            w.destroy()
        T.muted(self.detail_card, "Выберите вид из списка выше — появятся фото, описание и ареал.",
                13).pack(anchor="w", padx=18, pady=20)

    def _show(self, plant: dict):
        self._selected = plant
        for w in self.detail_card.winfo_children():
            w.destroy()

        head = ctk.CTkFrame(self.detail_card, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(16, 4))
        T.label(head, plant["name"], 20, weight="bold").pack(anchor="w")
        T.muted(head, f"{plant.get('latin', '')}  ·  {vegetation.KIND_RU.get(plant.get('kind', ''), '')}",
                12).pack(anchor="w")

        T.button(self.detail_card, "Использовать для поиска (сузить регионы)",
                 lambda: self._apply(plant), "primary", width=340).pack(anchor="w", padx=18, pady=(10, 8))

        self._detail_img = self._load_image(plant.get("photo"), 500,
                                            plant_id=plant["id"], latin=plant.get("latin"))
        if self._detail_img:
            ctk.CTkLabel(self.detail_card, image=self._detail_img, text="").pack(anchor="w", padx=18, pady=(6, 10))
        else:
            T.muted(self.detail_card, "Фото не загрузилось (нет сети или вид не найден в Wikimedia).",
                    11, wraplength=760, justify="left").pack(anchor="w", padx=18, pady=(6, 10))

        for title, key in (("Как выглядит", "look"), ("Как опознать", "identify"), ("Где растёт", "habitat")):
            v = plant.get(key)
            if v:
                T.label(self.detail_card, title, 13, weight="bold").pack(anchor="w", padx=18, pady=(10, 2))
                T.muted(self.detail_card, v, 12, wraplength=860, justify="left").pack(anchor="w", padx=18)

        names = vegetation.region_names(plant["id"])
        T.label(self.detail_card, f"Регионы РФ ({len(names)})", 13, weight="bold").pack(
            anchor="w", padx=18, pady=(12, 2))
        T.muted(self.detail_card, ", ".join(names), 12, wraplength=860, justify="left").pack(
            anchor="w", padx=18, pady=(0, 16))
    def paste_from_clipboard(self):
        """Ctrl+V на странице Plants: берём картинку из буфера, кладём в своё фото, показываем в дроп-зоне."""
        try:
            from PIL import ImageGrab
        except ImportError:
            self.pn_status.configure(text="Вставка из буфера недоступна (нет ImageGrab).", text_color=C["bad"])
            return
        try:
            data = ImageGrab.grabclipboard()
        except Exception as e:  # noqa: BLE001
            self.pn_status.configure(text=f"Ошибка доступа к буферу: {e}", text_color=C["bad"])
            return
        if isinstance(data, list):
            # список путей — берём первый
            if not data:
                self.pn_status.configure(text="В буфере нет файлов.", text_color=C["warn"])
                return
            self._own_photo = str(data[0])
            self._update_pn_preview()
            self.pn_status.configure(text="")
            return
        if data is None:
            self.pn_status.configure(text="В буфере обмена нет картинки.", text_color=C["warn"])
            return
        # это PIL.Image — сохраняем во временный файл
        f = CACHE_DIR / f"clipboard_plants_{time.strftime('%Y%m%d_%H%M%S')}.png"
        try:
            data.save(f)
        except Exception as e:  # noqa: BLE001
            self.pn_status.configure(text=f"Не удалось сохранить: {e}", text_color=C["bad"])
            return
        self._own_photo = str(f)
        self._update_pn_preview()
        self.pn_status.configure(text="")
    # ---------- клики по дроп-зоне ----------
    def _pn_press(self, e):
        self._pn_press_pos = (e.x_root, e.y_root)

    def _pn_release(self, e):
        if self._pn_press_pos is None:
            return
        dx = e.x_root - self._pn_press_pos[0]
        dy = e.y_root - self._pn_press_pos[1]
        self._pn_press_pos = None
        if abs(dx) > 4 or abs(dy) > 4:
            return  # drag — не клик
        # откладываем действие, чтобы отменить его если придёт двойной клик
        if self._pn_click_timer is not None:
            self.after_cancel(self._pn_click_timer)
        self._pn_click_timer = self.after(250, self._pn_open_fullscreen)

    def _pn_double(self, e):
        if self._pn_click_timer is not None:
            self.after_cancel(self._pn_click_timer)
            self._pn_click_timer = None
        self._pn_pick_file()

    def _pn_open_fullscreen(self):
        self._pn_click_timer = None
        path, _ = self._current_photo()
        if not path:
            self._pn_pick_file()
            return
        try:
            ImageViewer(self.winfo_toplevel(), path)
        except Exception as e:  # noqa: BLE001
            self.pn_status.configure(text=f"Не удалось открыть фото: {e}", text_color=C["bad"])

    def _pn_pick_file(self):
        p = filedialog.askopenfilename(
            title="Выберите фото растения",
            filetypes=[("Изображения", "*.jpg *.jpeg *.png *.webp *.bmp"), ("Все файлы", "*.*")])
        if p:
            self._own_photo = p
            self._update_pn_preview()

    def _pn_drop_file(self, path):
        self._own_photo = path
        self._update_pn_preview()

    def _pn_reset_to_analysis(self):
        self._own_photo = None
        self._update_pn_preview()

    # ---------- источник фото и превью ----------
    def _current_photo(self):
        if self._own_photo and Path(self._own_photo).exists():
            return self._own_photo, "своё фото"
        st = self.app.sess or {}
        f = st.get("file")
        if f and Path(f).exists():
            return f, "фото из Analysis"
        return None, ""

    def _update_pn_preview(self):
        path, src = self._current_photo()
        if path:
            try:
                im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
                im.thumbnail((560, 280))
                img = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
                self.pn_prev.configure(image=img, text="")
                self.pn_prev.image = img
                self.pn_prev.pack(before=self.pn_title, pady=(0, 10))
                self.pn_title.configure(text=Path(path).name)
                self.pn_hint.configure(
                    text="1 клик — открыть на весь экран  ·  2 клика подряд — выбрать другое фото")
                self.pn_src.configure(text=f"Источник: {src}")
            except Exception:  # noqa: BLE001
                self.pn_prev.pack_forget()
                self.pn_title.configure(text="Ошибка чтения фото")
                self.pn_src.configure(text="Источник: ошибка")
        else:
            self.pn_prev.pack_forget()
            self.pn_title.configure(text="Перетащите изображение сюда")
            self.pn_hint.configure(
                text="или нажмите, чтобы выбрать  ·  Ctrl+V — вставить из буфера\n"
                     "1 клик — открыть на весь экран  ·  2 клика подряд — выбрать другое фото")
            self.pn_src.configure(text="")

    # ---------- PlantNet ----------
    def _identify(self):
        path, src = self._current_photo()
        if not path:
            self.pn_status.configure(text="Сначала загрузите фото: нажмите на окно выше или загрузите на Analysis.",
                                     text_color=C["warn"])
            return
        key = (self.app.cfg.get("plantnet_key") or "").strip()
        if not key:
            self.pn_status.configure(text="Нужен ключ PlantNet: Настройки → Токены и ключи API.",
                                     text_color=C["warn"])
            return
        self.pn_btn.configure(state="disabled")
        self.pn_status.configure(text=f"Отправляю в PlantNet ({src})…", text_color=C["mute"])
        for w in self.pn_results.winfo_children():
            w.destroy()
        if self.pn_auto.get():
            return self._identify_auto(path, key)

        def work():
            res = vegetation.identify_by_photo(path, key)

            def done():
                self.pn_btn.configure(state="normal")
                if res is None:
                    self.pn_status.configure(text="PlantNet не ответил. Проверьте ключ и интернет.",
                                             text_color=C["bad"])
                    return
                if not res:
                    self.pn_status.configure(text="PlantNet не распознал растение.", text_color=C["warn"])
                    return
                top = res[0]
                local = vegetation.match_local(top["scientificName"])
                bits = [f"{x['scientificName']} {x['score']*100:.0f}%" for x in res[:5]]
                self.pn_status.configure(text="PlantNet: " + "  ·  ".join(bits), text_color=C["ok"])
                if local:
                    r = ctk.CTkFrame(self.pn_results, fg_color=C["card2"], corner_radius=8)
                    r.pack(fill="x", pady=2)
                    r.grid_columnconfigure(0, weight=1)
                    T.label(r, f"В базе РФ: {local['name']}", 13, C["ok"], weight="bold").grid(
                        row=0, column=0, sticky="w", padx=12, pady=(6, 0))
                    T.muted(r, f"регионов: {len(local['regions'])}", 11).grid(
                        row=1, column=0, sticky="w", padx=12, pady=(0, 6))
                    T.button(r, "Использовать", lambda lid=local["id"]: self._apply_by_id(lid),
                             "ghost", width=120, height=28).grid(row=0, column=1, rowspan=2, padx=10)
                else:
                    T.label(self.pn_results, "В базе РФ совпадение не найдено.", 12, C["warn"]).pack(anchor="w")

            self.app.events.put(("call", done))

        threading.Thread(target=work, daemon=True).start()

    # ---------- автоматически: Grounding DINO + SAM 2 + PlantNet ----------
    def _identify_auto(self, path, key):
        cfg = self.app.cfg
        from core import netcfg

        def say(msg, frac=None):
            self.app.events.put(("call", lambda: self.pn_status.configure(text=msg, text_color=C["mute"])))

        def work():
            try:
                res = plant_auto.run(path, key, say, None, cfg.get("device", "cpu"), netcfg.model_dir(cfg))
                err = None
            except Exception as e:  # noqa: BLE001
                self.app.log.exception("plant_auto")
                res, err = None, (str(e).splitlines() or [e.__class__.__name__])[0][:200]
            self.app.events.put(("call", lambda: self._auto_done(res, err)))
        threading.Thread(target=work, daemon=True).start()

    def _auto_done(self, res, err):
        self.pn_btn.configure(state="normal")
        for w in self.pn_results.winfo_children():
            w.destroy()
        if err:
            return self.pn_status.configure(text=f"Ошибка: {err}", text_color=C["bad"])
        found = [p for p in res["plants"] if p["top"]]
        txt = f"Растений найдено: {len(res['plants'])}, определено: {len(found)} (за {res['secs']:.0f} с)."
        if res["notes"]:
            txt += " " + " ".join(res["notes"])
        self.pn_status.configure(text=txt, text_color=C["ok"] if found else C["warn"], wraplength=780)
        self._pn_imgs = []
        for p in res["plants"]:
            row = ctk.CTkFrame(self.pn_results, fg_color=C["card2"], corner_radius=8)
            row.pack(fill="x", pady=3)
            try:
                im = Image.open(p["crop"]).convert("RGB")
                im.thumbnail((170, 170))
                ci = ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
                self._pn_imgs.append(ci)
                ctk.CTkLabel(row, text="", image=ci).pack(side="left", padx=10, pady=8)
            except Exception:  # noqa: BLE001
                pass
            col = ctk.CTkFrame(row, fg_color="transparent")
            col.pack(side="left", fill="both", expand=True, pady=8)
            top = p["top"]
            if top:
                T.label(col, f"{top['scientificName']}  ·  {top['score'] * 100:.0f}%", 14, C["ok"], weight="bold").pack(anchor="w")
                T.muted(col, f"Семейство: {top.get('family') or '—'}  ·  кадр: {p['variant']}", 11).pack(anchor="w")
                more = [f"{x['scientificName']} {x['score'] * 100:.0f}%" for x in p["species"][1:4]]
                if more:
                    T.muted(col, "Ещё варианты: " + "  ·  ".join(more), 11, wraplength=520).pack(anchor="w")
                loc = p["local"]
                if loc:
                    T.label(col, f"В базе РФ: {loc['name']}", 12, C["ok"]).pack(anchor="w", pady=(4, 0))
                    T.button(col, "Использовать", lambda lid=loc["id"]: self._apply_by_id(lid), "ghost", width=120,
                             height=28).pack(anchor="w", pady=(2, 0))
            else:
                T.muted(col, f"Растение {p['index']}: вид не определён.", 12).pack(anchor="w")

    def _apply_by_id(self, pid):
        p = vegetation.by_id(pid)
        if not p:
            return
        self.app.set_pre(plant=pid)
        self.active_lbl.configure(text=f"Активно: {p['name']}  ·  регионов: {len(p.get('regions') or [])}")
        self.app.toast(f"Вид «{p['name']}» учтён при поиске")
        self._show(p)

    # ---------- загрузка картинок вида ----------
    @staticmethod
    def _load_image(url, side=500, plant_id=None, latin=None):
        import io
        import requests

        cache_dir = CACHE_DIR / "plants"
        cache_dir.mkdir(exist_ok=True)
        cache_file = cache_dir / f"{plant_id}.jpg" if plant_id else None
        ua = {"User-Agent": "GRASINT/1.0 (personal research tool)"}

        if cache_file and cache_file.exists():
            try:
                im = Image.open(cache_file).convert("RGB")
                im.thumbnail((side, side))
                return ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
            except Exception:  # noqa: BLE001
                cache_file.unlink(missing_ok=True)

        data = None
        if url:
            try:
                r = requests.get(url, timeout=12, headers=ua)
                if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image/"):
                    data = r.content
            except Exception:  # noqa: BLE001
                pass
        if data is None and latin:
            try:
                r = requests.get("https://commons.wikimedia.org/w/api.php", params={
                    "action": "query", "format": "json", "generator": "search",
                    "gsrsearch": latin, "gsrnamespace": 6, "gsrlimit": 3,
                    "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 640,
                }, timeout=15, headers=ua)
                if r.status_code == 200:
                    pages = (r.json().get("query") or {}).get("pages") or {}
                    for p in pages.values():
                        ii = (p.get("imageinfo") or [{}])[0]
                        u = ii.get("thumburl") or ii.get("url")
                        if not u:
                            continue
                        r2 = requests.get(u, timeout=20, headers=ua)
                        if r2.status_code == 200 and r2.headers.get("Content-Type", "").startswith("image/"):
                            data = r2.content
                            break
            except Exception:  # noqa: BLE001
                pass

        if data is None:
            return None
        if cache_file:
            try:
                cache_file.write_bytes(data)
            except OSError:
                pass
        try:
            im = Image.open(io.BytesIO(data)).convert("RGB")
            im.thumbnail((side, side))
            return ctk.CTkImage(light_image=im, dark_image=im, size=im.size)
        except Exception:  # noqa: BLE001
            return None

    # ---------- применение вида ----------
    def _apply(self, plant: dict):
        self.app.set_pre(plant=plant["id"])
        self.active_lbl.configure(text=f"Активно: {plant['name']}  ·  регионов: {len(plant.get('regions') or [])}")
        self.app.toast(f"Вид «{plant['name']}» учтён при поиске")

    def _clear_active(self):
        self.app.set_pre(plant="")
        self.active_lbl.configure(text="Вид не выбран — поиск по растениям не ограничивается.")
        self.app.toast("Вид снят")

    def _render_active(self):
        pid = (self.app.pre or {}).get("plant") or ""
        if pid:
            p = vegetation.by_id(pid)
            if p:
                self.active_lbl.configure(text=f"Активно: {p['name']}  ·  регионов: {len(p.get('regions') or [])}")

    def reset(self):
        pass

    def render(self):
        self._render_active()
        self._update_pn_preview()