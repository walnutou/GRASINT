"""GRASINT — определение места съёмки по фото.
Шаг 0 ExifTool  →  шаг 1 GeoCLIP  →  шаг 2 карта (OSM/Overpass)  →  шаг 3 SunCalc.
Запуск:  python app.py
"""
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

# В onefile-сборке ускоритель загрузок hf_xet падает с Errno 22 —
# отключаем его, huggingface_hub качает обычным HTTP.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
from dataclasses import asdict
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image
from tkinterdnd2 import DND_FILES, TkinterDnD

from core import (ai_status, city_search, exif, export, geocode, history, i18n, logbus,
                  mapillary, netcfg, netguard, ocr, osm, photo_match, pipeline, safety,
                  street_search, sun_scan, thermal, updates, web_search, webcams)
from core import i18n as _i18n
_i18n.install()
from core.version import __version__
from core.gazetteer import Gazetteer
from core.paths import CACHE_DIR, CONFIG_PATH
from core.geoclip import GeoCLIPLocator
from ui import brand
from ui import theme as T
from ui.analyze import AnalyzePage
from ui.describe_page import DescribePage
from ui.exif_page import ExifPage
from ui.logs_page import LogsPage
from ui.map_page import MapPage
from ui.overlay import OverlayManager
from ui.plants_page import PlantsPage
from ui.settings_page import SettingsPage
from ui.sun_page import SunPage
from ui.terrain_page import TerrainPage
from ui.weather_page import WeatherPage
from ui.investigation_page import InvestigationPage
from ui.notebook_page import NotebookPage
from ui.infra_page import RoadPage
from ui.report_page import ReportPage
from ui.tools_page import ToolsPage
from ui import icons
from ui.theme import C

MODEL_ID = "geoclip"
StreetCLIP = GeoCLIPLocator  # чтобы не переписывать остальной код

IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
try:  # HEIC (фото с iPhone) — только если установлен pillow-heif
    import pillow_heif

    pillow_heif.register_heif_opener()
    IMG_EXT |= {".heic", ".heif"}
except Exception:  # noqa: BLE001
    pass

DEFAULT_CFG = {
    "lang": "en",
    "prefer_russia": True,
    "exiftool_path": "", "clip_top_k": 10, "device": "cpu",
    "threads": max(1, (os.cpu_count() or 4) // 2), "model_id": MODEL_ID,
    "overpass_url": "https://overpass-api.de/api/interpreter",
    "ocr_enabled": True, "ocr_langs": "en,ru", "ocr_backend": "auto", "ocr_gpu": True, "ocr_space_key": "", "auto_start": False, "auto_overpass": True, "text_radius": 5000,
    "reverse_geocode": True, "mapillary_token": "", "mapillary_radius": 300, "mapillary_limit": 40,
    "hf_mirror": "auto", "hf_endpoint": "", "proxy": "", "model_dir": "",
    # приватность
    "keep_history": True, "keep_logs": True, "clear_on_new": True, "encrypt_history": False,
    # проверки и поиск
    "gps_check": True, "gps_verify_clip": True, "scan_on": True, "hide_bad": True, "auto_relax": True,
    "ws_street_only": True,
    "search_radius_km": 5, "tol_el": 6, "tol_az": 25, "show_city": True,
    "terrain_check": True, "levels_tol": 1, "windy_key": "", "cam_commons": True,
    "tz_card": True, "thermal_on": True, "thermal_limit": 90,
    "match_model": "auto", "match_place": 15,
    "plantnet_key": "", "opensky_user": "", "opensky_pass": "",
    "ais_provider": "aisstream", "aisstream_key": "", "ais_radius_km": 20,
    # обновления с GitHub Releases
    "update_repo": "walnutou/GRASINT",
    "check_updates": True,
}
MAX_FILES = 1
# Все инструменты остаются в боковой панели, но сгруппированы.
SIDEBAR_GROUPS = [
    ("", [("analyze", "Авто", "analyze"), ("map", "Точка", "map")]),
    ("ПОИСК", [("describe", "Что на фото", "describe"), ("plants", "Растения", "leaf"),
               ("weather", "Погода", "cloud"), ("road", "Дорога", "road"),
               ("terrain", "Местность", "terrain"), ("sun", "Солнце и тень", "sun")]),
    ("СБОР", [("investigation", "Расследование", "investigation"), ("notebook", "Граф", "graph"),
              ("exif", "EXIF", "exif"), ("report", "Отчёт", "report")]),
    ("СИСТЕМА", [("logs", "Логи", "terminal")]),
]
SIDEBAR_BOTTOM = [("settings", "Настройки", "settings")]
# Порядок страниц для анимации перехода.
NAV = [
    ("analyze", "Авто"), ("map", "Точка"), ("tools", "Инструменты"),
    ("notebook", "Граф"), ("report", "Отчёт"),
    ("describe", "Что на фото"), ("weather", "Погода"),
    ("road", "Дорога"), ("terrain", "Местность"), ("sun", "Солнце и тень"),
    ("investigation", "Расследование"), ("exif", "EXIF"), ("logs", "Логи"),
    ("settings", "Настройки"),
    ("plants", "Растения"),
]
RAIL_FOR = {key: key for key, _name in NAV}


def validate_image(path):
    """Пускаем только настоящие изображения: проверяем и расширение, и содержимое."""
    p = Path(path)
    if p.is_dir():
        return False, f"«{p.name}» — это папка. Перетащите файл-изображение."
    ok, msg = safety.check_image(p)
    if not ok:
        return False, msg
    if p.suffix.lower() not in IMG_EXT:
        return False, (f"«{p.name}» отклонён: принимаются только изображения "
                       f"({', '.join(sorted(e.strip('.').upper() for e in IMG_EXT if e not in ('.jpeg', '.tif')))})")
    try:
        with Image.open(p) as im:
            im.verify()
    except Exception:  # noqa: BLE001
        return False, f"«{p.name}» повреждён или не является изображением (расширение не совпадает с содержимым)."
    return True, ""





class App(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self):
        super().__init__()
        self.TkdndVersion = TkinterDnD._require(self)
        logbus.setup()
        netguard.install()
        self.log = logbus.get("ui")
        ctk.set_appearance_mode("dark")
        self.title(f"GRASINT {__version__}")
        brand.apply_icon(self)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = max(1000, min(1600, sw - 80))
        h = max(650, min(900, sh - 80))
        self.geometry(f"{w}x{h}")
        self._min_w = min(1280, sw - 40)
        self._min_h = min(800, sh - 40)
        self.minsize(self._min_w, self._min_h)
        self._min_guard = False
        self._target_size = (w, h)
        self.bind("<Configure>", self._enforce_min_size)
        self.configure(fg_color=C["bg"])
        self._splash = None
        self._splash_job = None
        self.withdraw()

        self.cfg = self._load_cfg()
        i18n.set_lang(self.cfg.get("lang", "en"))
        T.apply_accent(self.cfg.get("accent", "olive"))
        netcfg.apply(self.cfg)
        history.set_enabled(self.cfg["keep_history"])
        history.set_encryption(self.cfg.get("encrypt_history", False))
        logbus.set_enabled(self.cfg["keep_logs"])
        try:
            _ret = int(self.cfg.get("retention_days") or 0)
            if _ret > 0:
                history.prune(_ret)
                logbus.prune(_ret)
        except Exception:  # noqa: BLE001 — очистка не должна мешать запуску
            pass
        self.sess = None
        self.busy = False
        self.ws_local = None          # результаты сравнения, когда фото анализа нет (поиск по своему фото)
        self.extra_local = {}         # Mapillary и камеры для своего фото, когда сессии Analysis нет
        self.shared_photo = None      # последнее фото, выбранное вручную в любом блоке Street: остальные блоки берут его же
        self.gaz = None
        self.locator = None
        self._loc_key = None
        self._gaz_lock = threading.Lock()
        self.events = queue.Queue()
        self.photo_exif = None          # EXIF любого выбранного/вставленного фото, не только из «Анализа»
        self._exif_cache = {}
        self.photo_graphs = {}          # путь -> данные для отдельного графа (EXIF, погода, точка)
        self._photo_hash = {}           # путь -> (mtime, размер, sha1): одинаковые фото не дублируются

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self._anim_job = None
        self._anim_token = 0
        self._fade_label = None
        self._fade_img = None
        self._fade_top = None
        self._build_sidebar()
        self.topbar = ctk.CTkFrame(self, height=56, fg_color=C["chrome"], corner_radius=0)
        self.topbar.grid(row=0, column=1, sticky="ew")
        self.topbar.grid_propagate(False)
        ctk.CTkFrame(self.topbar, height=1, fg_color=C["line_soft"]).pack(side="top", fill="x")
        ctk.CTkFrame(self.topbar, height=2, fg_color=C["bg_deep"]).pack(side="bottom", fill="x")
        self.crumb = T.label(self.topbar, "СТРАНА", 12, C["text"], weight="bold", mono=True)
        self.crumb.pack(side="left", padx=18)
        self.container = ctk.CTkFrame(self, fg_color=C["bg"])
        self.container.grid(row=1, column=1, sticky="nsew")
        self.container.grid_rowconfigure(0, weight=1)
        self.container.grid_columnconfigure(0, weight=1)
        self._build_statusbar()

        self.pages = {}
        import datetime as _dt
        self.pre = {"shot": "auto", "sub": "", "terrain": "", "country": None, "city": "", "surface": "", "vegetation": "",
                    "regions": [], "area": None, "tz_mode": "soft",
                    "conv_date": _dt.date.today().isoformat(),
                    "conv_tz": "Не знаю", "conv_temp": "Не знаю", "conv_weather": "Не знаю",
                    "plant": ""}
        for key, cls in (("analyze", AnalyzePage), ("sun", SunPage), ("describe", DescribePage),
                         ("plants", PlantsPage), ("weather", WeatherPage),
                         ("investigation", InvestigationPage), ("notebook", NotebookPage),
                         ("exif", ExifPage), ("map", MapPage), ("road", RoadPage),
                         ("terrain", TerrainPage),
                         ("logs", LogsPage),
                         ("tools", ToolsPage), ("report", ReportPage),
                         ("settings", SettingsPage)):
            page = cls(self.container, self)
            page.grid(row=0, column=0, sticky="nsew")
            page.grid_remove()
            self.pages[key] = page

        # оверлеи — один раз, после страниц, чтобы хост был поверх всего
        for _pg in self.pages.values():
            _sf = getattr(_pg, "sf", None)
            if _sf is not None:
                self._install_scroll_throttle(_sf)
        self.overlays = OverlayManager(self)
        self.toast_label = None

        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_all(seq, self._on_wheel, add="+")
        for seq in ("<Control-v>", "<Control-V>", "<Control-Cyrillic_em>", "<Control-Cyrillic_EM>"):
            try:
                self.bind(seq, self._paste)          # Ctrl+V и Ctrl+М (русская раскладка)
            except tk.TclError:
                pass
            try:
                self.bind_all(seq, self._paste, add="+")
            except tk.TclError:
                pass
        # прогресс распознавания надписей (из рабочего потока → в интерфейс через очередь событий)
        ocr.HOOK[0] = lambda msg, frac: self.events.put(("call", lambda: self.pages["describe"].ocr_progress(msg, frac)))
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.goto("analyze")
        self.after(150, self._register_dnd)
        self._poll_id = self.after(100, self._poll)

        self.log.info("GRASINT %s запущен. Настройки: %s", __version__, CONFIG_PATH)
        threading.Thread(target=self._warmup, daemon=True).start()
        self.update_model_status()
        self.apply_privacy()
        self.apply_limits()
        self.refresh_side_status()
        self.after(1200, self._check_updates_async)
        self.after(60000, self._side_refresh_tick)
        self._open_latest()
        try:
            self.side.grid_remove()
            self.container.grid_remove()
        except Exception:
            pass
        self._build_splash()
        self.deiconify()
        if self._splash is not None:
            self._splash.lift()
        self.after(100, self._apply_window_size)
        self.after_idle(lambda: self.after(900, self._hide_splash))


    def restart(self):
        """Перезапустить приложение после обновления."""
        try:
            self.destroy()
        except Exception:  # noqa: BLE001
            pass
        os.execv(sys.executable, [sys.executable] + sys.argv)

    def _apply_window_size(self):
        try:
            w, h = self._target_size
            self.geometry(f"{max(w, self._min_w)}x{max(h, self._min_h)}")
        except Exception:  # noqa: BLE001
            pass

    def _enforce_min_size(self, event):
        if event.widget is not self or self._min_guard:
            return
        w, h = int(event.width), int(event.height)
        if w >= self._min_w and h >= self._min_h:
            return
        self._min_guard = True
        try:
            self.geometry(f"{max(w, self._min_w)}x{max(h, self._min_h)}")
        finally:
            self.after(50, lambda: setattr(self, "_min_guard", False))

    # ---------- EXIF любого фото ----------
    def photo_digest(self, path):
        """SHA-1 содержимого: одно и то же фото из буфера может лежать под разными именами."""
        key = str(path)
        try:
            st = os.stat(key)
        except OSError:
            return None
        cached = self._photo_hash.get(key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
        try:
            h = hashlib.sha1(usedforsecurity=False)
            with open(key, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            digest = h.hexdigest()
        except OSError:
            return None
        self._photo_hash[key] = (st.st_mtime_ns, st.st_size, digest)
        return digest

    def _stable_photo(self, path):
        """Фото из буфера живёт в cache и чистится; для графа храним свою копию."""
        try:
            p = Path(path)
        except TypeError:
            return path
        if "clipboard" not in p.name.lower() and "clipboard" not in str(p.parent).lower():
            return path
        digest = self.photo_digest(p)
        if not digest:
            return path
        dst = CACHE_DIR / "graph_photos" / f"{digest[:16]}{p.suffix.lower() or '.png'}"
        if not dst.is_file():
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
            except OSError:
                return path
        return str(dst)

    def remember_photo(self, path, **data):
        """Запоминает фото для «Графа связей»: у каждого свой EXIF, погода и точка."""
        if not path:
            return None
        path = self._stable_photo(path)
        key = str(path)
        digest = self.photo_digest(key)
        sig = photo_match.fingerprint(key)
        twin = None
        if digest:
            twin = next((p for p, e in self.photo_graphs.items()
                         if p != key and e.get("hash") == digest), None)
        if twin is None and sig:
            twin = next((p for p, e in self.photo_graphs.items()
                         if p != key and photo_match.same_photo(sig, e.get("sig"))), None)
        if twin:
            entry = self.photo_graphs.pop(twin)
            entry["path"] = key
            if not Path(key).name.startswith("clipboard"):
                entry["name"] = Path(key).name
            self.photo_graphs[key] = entry
            if self.photo_exif and self.photo_exif.get("path") == twin:
                self.photo_exif["path"] = key
        entry = self.photo_graphs.get(key)
        if entry is None:
            entry = {"path": key, "name": Path(key).name}
            self.photo_graphs[key] = entry
        if digest:
            entry["hash"] = digest
        if sig:
            entry["sig"] = sig
        entry.update({k: v for k, v in data.items() if v is not None})
        entry["updated"] = time.time()
        while len(self.photo_graphs) > 8:
            oldest = min(self.photo_graphs, key=lambda p: self.photo_graphs[p].get("updated", 0))
            self.photo_graphs.pop(oldest, None)
        return entry

    def note_photo(self, path):
        """Любое выбранное или вставленное фото проверяется на EXIF, на любой вкладке."""
        if not path:
            return
        key = str(path)
        self.remember_photo(key)
        if self.photo_exif and self.photo_exif.get("path") == key:
            return
        cached = self._exif_cache.get(key)
        if cached is not None:
            self._apply_photo_exif(cached)
            return
        threading.Thread(target=self._exif_work, args=(key,), daemon=True, name="exif-quick").start()

    def _exif_work(self, path):
        try:
            res = exif.read(path, self.cfg.get("exiftool_path", ""))
            data = {"path": path, "name": Path(path).name, "data": asdict(res)}
        except Exception:  # noqa: BLE001
            self.log.exception("быстрый EXIF")
            return
        self._exif_cache[path] = data
        self.events.put(("call", lambda: self._apply_photo_exif(data)))

    def _apply_photo_exif(self, data):
        entry = self.remember_photo(data.get("path"), exif=data.get("data"))
        if entry:
            data["path"] = entry.get("path", data.get("path"))
            data["name"] = entry.get("name", data.get("name"))
        self.photo_exif = data
        pages = getattr(self, "pages", None)
        if not pages:
            return
        for key in ("exif", "notebook"):
            if getattr(self, "current", None) == key and key in pages:
                try:
                    pages[key].render()
                except Exception:  # noqa: BLE001
                    self.log.exception("перерисовка %s после EXIF", key)

    # ---------- конфиг ----------
    def _load_cfg(self):
        cfg = dict(DEFAULT_CFG)
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001
            logbus.get("ui").warning("config.json повреждён — использую значения по умолчанию")
        return cfg

    def save_cfg(self):
        try:
            tmp = CONFIG_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(CONFIG_PATH)
            try:
                os.chmod(CONFIG_PATH, 0o600)
            except OSError:
                pass
        except OSError:
            self.log.exception("не удалось сохранить config.json")

    # ---------- интерфейс ----------

    def _build_splash(self):
        frame = ctk.CTkFrame(self, fg_color=C["bg"], corner_radius=0)
        frame.place(x=0, y=0, relwidth=1, relheight=1)
        frame.lift()
        self._splash = frame

        box = ctk.CTkFrame(frame, fg_color="transparent")
        box.place(relx=0.5, rely=0.5, anchor="center")
        logo = brand.logo(190)
        if logo:
            ctk.CTkLabel(box, text="", image=logo).pack(pady=(0, 20))
        else:
            T.label(box, "GRASINT", 28, C["text"], weight="bold").pack(pady=(0, 20))

        cv = tk.Canvas(box, width=72, height=72, bg=C["bg"], highlightthickness=0)
        cv.pack()
        arc = cv.create_arc(10, 10, 62, 62, start=0, extent=100,
                            style=tk.ARC, outline=C["text"], width=3)
        self._splash_canvas = cv
        self._splash_arc = arc
        self._splash_angle = 0
        ctk.CTkLabel(box, text="Загрузка интерфейса…", font=("Noto Sans", 11),
                     text_color=C["mute"]).pack(pady=(12, 0))
        self._splash_animate()

    def _splash_animate(self):
        if self._splash is None:
            return
        try:
            self._splash_angle = (self._splash_angle + 18) % 360
            self._splash_canvas.itemconfigure(self._splash_arc, start=self._splash_angle)
            self._splash_job = self.after(40, self._splash_animate)
        except Exception:
            pass

    def _hide_splash(self):
        if self._splash_job is not None:
            try:
                self.after_cancel(self._splash_job)
            except Exception:
                pass
            self._splash_job = None
        if self._splash is not None:
            try:
                self._splash.destroy()
            except Exception:
                pass
            self._splash = None
        try:
            self.side.grid()
            self.container.grid()
        except Exception:
            pass

    def _build_sidebar(self):
        side = ctk.CTkFrame(self, width=228, fg_color=C["side"], corner_radius=0)
        self.side = side
        side.grid(row=0, column=0, rowspan=3, sticky="nsw")
        side.grid_propagate(False)

        head = ctk.CTkFrame(side, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(14, 10))
        emblem = brand.emblem(32)
        if emblem:
            ctk.CTkLabel(head, text="", image=emblem).pack(side="left")
        word = ctk.CTkLabel(head, text="GRASINT", font=T.font(15, "bold", mono=True),
                            text_color=C["text"])
        word.pack(side="left", padx=(10, 0))

        self.nav = {}

        def add_row(parent, key, name, icon_name):
            row = ctk.CTkFrame(parent, fg_color="transparent", height=30, corner_radius=6)
            row.pack(fill="x", pady=0)
            row.pack_propagate(False)
            bar = ctk.CTkFrame(row, width=3, height=16, fg_color="transparent", corner_radius=2)
            bar.pack(side="left", padx=(0, 7))
            bar.pack_propagate(False)
            img = icons.icon(icon_name, 15, C["mute"])
            ilbl = ctk.CTkLabel(row, text="", image=img, width=20, cursor="hand2")
            ilbl.pack(side="left", padx=(4, 7))
            lbl = ctk.CTkLabel(row, text=name, anchor="w", font=T.font(12),
                               text_color=C["mute"], cursor="hand2")
            lbl.pack(side="left")
            for w in (row, lbl, ilbl):
                w.bind("<Button-1>", lambda _e, k=key: self.goto(k))
                w.bind("<Enter>", lambda _e, k=key: self._nav_hover(k, True))
                w.bind("<Leave>", lambda _e, k=key: self._nav_hover(k, False))
            self.nav[key] = {"row": row, "bar": bar, "label": lbl, "icon": ilbl,
                             "icon_name": icon_name, "parent": parent}

        nav_top = ctk.CTkFrame(side, fg_color="transparent")
        nav_top.pack(fill="x", padx=10)
        for group, items in SIDEBAR_GROUPS:
            box = ctk.CTkFrame(nav_top, fg_color="transparent")
            box.pack(fill="x")
            if group:
                T.dim(box, group, 8, mono=True).pack(anchor="w", padx=(14, 0), pady=(6, 1))
            for key, name, icon_name in items:
                add_row(box, key, name, icon_name)

        nav_bottom = ctk.CTkFrame(side, fg_color="transparent")
        nav_bottom.pack(side="bottom", fill="x", padx=10, pady=(0, 10))
        ctk.CTkFrame(nav_bottom, height=1, fg_color=C["line_soft"]).pack(fill="x", pady=(0, 8))
        for key, name, icon_name in SIDEBAR_BOTTOM:
            add_row(nav_bottom, key, name, icon_name)

    def _build_statusbar(self):
        bar = ctk.CTkFrame(self, height=28, fg_color=C["bg_deep"], corner_radius=0)
        self.statusbar = bar
        bar.grid(row=2, column=1, sticky="ew")
        bar.grid_propagate(False)

        def clickable(label):
            label.configure(cursor="hand2")
            label.bind("<Button-1>", lambda _e: self.goto("settings"))
            return label

        left = ctk.CTkFrame(bar, fg_color="transparent")
        left.pack(side="left", padx=12)
        T.dim(left, f"v{__version__}", 10, mono=True).pack(side="left", padx=(0, 14))
        self.st_api = T.label(left, "", 11, C["mute"], mono=True)
        self.st_api.pack(side="left", padx=(0, 14))
        self.st_ai = T.label(left, "", 11, C["mute"], mono=True)
        self.st_ai.pack(side="left", padx=(0, 14))
        for lbl, kind in ((self.st_api, "api"), (self.st_ai, "ai")):
            lbl.configure(cursor="hand2")
            lbl.bind("<Button-1>", lambda _e, k=kind: self.show_missing(k))
        # скрытые совместимые метки: их обновляют старые методы, но внизу
        # показываем только версию + состояние API/ИИ.
        self.st_exif = T.dim(bar, "", 10)
        self.st_model = T.dim(bar, "", 10)
        self.st_tokens = T.label(bar, "", 10, C["accent"], mono=True)
        self._api_missing = []
        self._ai_missing = []

        right = ctk.CTkFrame(bar, fg_color="transparent")
        right.pack(side="right", padx=12)
        self.st_update = clickable(T.dim(right, "", 10))
        self.st_update.pack(side="right", padx=(12, 0))
        self._pending_update = None

    def open_palette(self):
        try:
            from ui.command_palette import CommandPalette
            CommandPalette(self)
        except Exception as e:  # noqa: BLE001
            self.log.exception("командная палитра")
            self.toast(f"Палитра недоступна: {e}")

    def _palette_key(self, _e=None):
        self.open_palette()
        return "break"

    def _rail_key(self, name):
        return RAIL_FOR.get(name, "tools")

    def _paint_nav(self, active):
        for k, item in self.nav.items():
            on = k == active
            try:
                item["row"].configure(fg_color=C["surface2"] if on else "transparent")
                item["bar"].configure(fg_color=C["accent"] if on else "transparent")
                item["label"].configure(text_color=C["accent"] if on else C["mute"])
                img = icons.icon(item["icon_name"], 16, C["accent"] if on else C["mute"])
                if img:
                    item["icon"].configure(image=img)
            except Exception:  # noqa: BLE001
                pass

    def _nav_hover(self, key, inside):
        item = self.nav.get(key)
        if not item:
            return
        if key == self._rail_key(getattr(self, "current", "")):
            return
        item["row"].configure(fg_color=C["surface"] if inside else "transparent")
        item["label"].configure(text_color=C["text"] if inside else C["mute"])
        img = icons.icon(item["icon_name"], 16, C["accent"] if inside else C["mute"])
        if img:
            item["icon"].configure(image=img)

    def _hide_pages(self):
        if self._fade_top is not None:
            try:
                self._fade_top.destroy()
            except Exception:
                pass
            self._fade_top = None
        if self._fade_label is not None:
            try:
                self._fade_label.destroy()
            except Exception:
                pass
            self._fade_label = None
        for p in self.pages.values():
            try:
                p.place_forget()
            except Exception:
                pass
            try:
                p.grid_remove()
            except Exception:
                pass

    def _animate(self, old, new, sign):
        """Мгновенная смена страницы внутри контейнера.

        Раньше здесь создавался отдельный Toplevel с затемнением: он жил
        поверх окна, не двигался вместе с приложением и ломал интерфейс.
        """
        self._hide_pages()
        new.grid()
        try:
            self.update_idletasks()
        except Exception:  # noqa: BLE001
            pass

    # Погода работает офлайн на нейросети; сеть нужна только для архива Open-Meteo.
    def goto(self, name):
        old_name = getattr(self, "current", None)
        old = self.pages.get(old_name)
        new = self.pages[name]
        if self._anim_job is not None:
            self.after_cancel(self._anim_job)
            self._anim_job = None
            self._anim_token += 1
            self._hide_pages()
            old = None
        self.current = name
        self._paint_nav(self._rail_key(name))
        try:
            self.crumb.configure(text=dict(NAV).get(name, name).upper())
        except Exception:  # noqa: BLE001
            pass
        new.render()
        if old is None or old is new:
            self._hide_pages()
            new.grid()
        else:
            order = [k for k, _ in NAV]
            try:
                sign = -1 if order.index(name) < order.index(old_name) else 1
            except ValueError:
                sign = 1
            self._anim_token += 1
            self._animate(old, new, sign)
        new.scroll_top()
        self.after(70, new.rewrap)
        self.after(120, new.refresh_scroll)
        if name == "analyze":
            self.after(50, self._register_dnd)

    def show_overlay(self, overlay_cls, **kwargs):
        """Открывает модальный оверлей поверх окна (визуально как в Happ)."""
        return self.overlays.show(overlay_cls, **kwargs)

    def _install_scroll_throttle(self, sf):
        """Скроллбар: склеиваем частые перетаскивания в один кадр (~60 fps)."""
        canvas = getattr(sf, "_parent_canvas", None)
        bar = getattr(sf, "_scrollbar", None)
        if canvas is None or bar is None:
            return
        orig = canvas.yview
        state = {"args": None, "job": None}
        def _apply():
            state["job"] = None
            args = state["args"]
            state["args"] = None
            if args is not None:
                try:
                    orig(*args)
                    canvas.update_idletasks()
                except Exception:  # noqa: BLE001
                    pass
        def _command(*args):
            if not args:
                return orig()
            state["args"] = args
            if state["job"] is None:
                state["job"] = canvas.after(16, _apply)
        try:
            bar.configure(command=_command)
        except Exception:  # noqa: BLE001
            pass

    def _on_wheel(self, event):
        if getattr(self, "overlays", None) is not None and self.overlays.active:
            # диалог открыт: страница под ним не листается, а список в самом диалоге прокручиваем сами
            # (на Linux Tk шлёт колесо как Button-4/5, а CTkScrollableFrame ждёт только MouseWheel — сам он не крутится)
            num, delta = getattr(event, "num", 0), getattr(event, "delta", 0)
            step = -1 if num == 4 else 1 if num == 5 else (-1 if delta > 0 else 1) if delta else 0
            if not step:
                return
            try:
                x = self.winfo_containing(event.x_root, event.y_root)
            except Exception:  # noqa: BLE001
                x = None
            while x is not None and not isinstance(x, str):
                if isinstance(x, tk.Listbox):
                    return                      # обычный список прокручивает себя сам
                canvas = getattr(x, "_parent_canvas", None)
                if canvas is not None and isinstance(x, ctk.CTkScrollableFrame):
                    try:
                        canvas.yview_scroll(step * 3, "units")
                    except Exception:  # noqa: BLE001
                        pass
                    return "break"              # один раз: чтобы встроенный обработчик не прокрутил второй раз
                x = getattr(x, "master", None)
            return
        from ui.floating import InWindow

        if any(isinstance(w, InWindow) for w in self.winfo_children()):      # открыт просмотрщик фото: страница под ним не листается
            return "break"
        page = self.pages.get(getattr(self, "current", None))
        sf = getattr(page, "sf", None)
        if sf is None:
            return
        num, delta = getattr(event, "num", 0), getattr(event, "delta", 0)
        if num == 4:
            step = -1
        elif num == 5:
            step = 1
        elif delta:
            step = -1 if delta > 0 else 1
        else:
            return
        try:
            w = self.winfo_containing(event.x_root, event.y_root)
        except Exception:  # noqa: BLE001
            w = None
        if w is None or isinstance(w, str):
            return
        x, inside = w, False
        while x is not None:
            if x is page:
                inside = True
                break
            if isinstance(x, (tk.Text, tk.Listbox)):          # внутренний прокручиваемый список — колесо ему
                try:
                    first, last = x.yview()
                    if (step < 0 and first > 0.0) or (step > 0 and last < 1.0):
                        return
                except Exception:  # noqa: BLE001
                    return
            x = getattr(x, "master", None)
        if not inside:
            return
        in_map = getattr(page, "_in_map", None)
        if in_map and in_map(w):
            return
        try:
            _c = sf._parent_canvas
            # bbox("all") на каждом тике — пересчёт геометрии всего холста:
            # на длинных страницах колесо начинает «дёргаться». Берём готовый
            # scrollregion, он обновляется самим CTkScrollableFrame.
            _sr = str(_c.cget("scrollregion") or "").split()
            _vh = _c.winfo_height()
            if len(_sr) == 4:
                try:
                    _ch = float(_sr[3]) - float(_sr[1])
                except ValueError:
                    _ch = 0.0
                if _ch and _ch <= _vh + 2:
                    _c.yview_moveto(0)
                    return "break"
            _inc = int(float(_c.cget("yscrollincrement")) or 0)
            _px = max(48, min(96, int(max(1, _vh) * 0.10)))
            _units = max(1, _px // _inc) if _inc > 0 else 1
            # Склеиваем тики колеса в один кадр: Tk успевает перерисовать
            # страницу целиком, без прыжков между отдельными событиями.
            self._wheel_pending = getattr(self, "_wheel_pending", 0) + step * _units
            if getattr(self, "_wheel_job", None) is None:
                self._wheel_canvas = _c
                self._wheel_job = self.after(16, self._apply_wheel)
        except Exception:  # noqa: BLE001
            pass
        return "break"

    def _apply_wheel(self):
        self._wheel_job = None
        cv = getattr(self, "_wheel_canvas", None)
        delta = getattr(self, "_wheel_pending", 0)
        self._wheel_pending = 0
        if cv is None or not delta:
            return
        try:
            cv.yview_scroll(int(delta), "units")
        except Exception:  # noqa: BLE001
            pass

    def show_examples(self):
        self.goto("settings")
        self.pages["settings"].open_examples()

    def refresh(self):
        self.pages["sun"].ensure_prefill()
        cur = getattr(self, "current", None)
        if cur in self.pages:
            self.pages[cur].render()
            self.after(50, self.pages[cur].rewrap)

    def toast(self, text, ms=2200):
        text = i18n.tr(text)
        if self.toast_label is not None:
            self.toast_label.destroy()
        self.toast_label = ctk.CTkLabel(self, text="  " + text + "  ", fg_color=C["card2"], text_color=C["text"],
                                        corner_radius=2, height=36, font=T.font(13))
        self.toast_label.place(relx=1, rely=1, x=-24, y=-24, anchor="se")
        lab = self.toast_label
        self.after(ms, lambda: lab.destroy() if lab.winfo_exists() else None)

    def copy(self, text):
        """Копирование в буфер. На Linux (особенно Wayland/Hyprland через XWayland) буфер, которым владеет Tk, другим
        программам отдаётся только пока цикл событий свободен, и вставка в браузер или чат зависает. Поэтому сначала буфер
        передаётся системной утилите (wl-copy / xclip / xsel): она отвечает на вставку сама. Tk — запасной путь."""
        tool = self._copy_external(text)
        if tool:
            self.log.info("буфер обмена: %d символов через %s", len(text), tool)
        else:
            try:
                self.clipboard_clear()
                self.clipboard_append(text)
                self.update()
            except tk.TclError:
                self.log.warning("буфер Tk недоступен")
            if sys.platform.startswith("linux"):
                self.log.warning("буфер обмена: нет wl-copy/xclip — копирую средствами Tk, вставка в другие программы может "
                                 "зависать. Arch: sudo pacman -S wl-clipboard; Debian/Ubuntu: sudo apt install wl-clipboard")
                return self.toast("Скопировано средствами Tk — для вставки в другие программы нужен wl-clipboard", 5000)
        self.toast("Скопировано")

    @staticmethod
    def _copy_external(text):
        if not sys.platform.startswith("linux"):
            return None
        wayland = bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland")
        tools = ([["wl-copy"]] if wayland else []) + [["xclip", "-selection", "clipboard", "-i"],
                                                      ["xsel", "--clipboard", "--input"]]
        for cmd in tools:
            if not shutil.which(cmd[0]):
                continue
            try:
                pr = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                pr.communicate(text.encode("utf-8"), timeout=3)
                if pr.returncode == 0:
                    return cmd[0]
            except Exception:  # noqa: BLE001
                continue
        return None

    def copy_point(self):
        pt = (self.sess or {}).get("point")
        if pt:
            self.copy(f"{pt['lat']:.6f}, {pt['lon']:.6f}")

    # ---------- перетаскивание ----------
    def _register_dnd(self):
        def reg(w):
            if isinstance(w, (tk.Menu, tk.Toplevel)):
                return
            try:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self._on_drop_event)
                w.dnd_bind("<<DropEnter>>", self._drop_enter)
                w.dnd_bind("<<DropLeave>>", self._drop_leave)
            except Exception:  # noqa: BLE001
                return
            for ch in w.winfo_children():
                reg(ch)

        reg(self)

    def _drop_enter(self, e):
        self.pages["analyze"].drop.configure(border_color=C["accent"])
        return e.action

    def _drop_leave(self, e):
        self.pages["analyze"].drop.configure(border_color=C["line"])
        return e.action

    def _on_drop_event(self, e):
        self._drop_leave(e)
        paths = list(self.tk.splitlist(e.data))
        self.log.info("перетащено объектов: %d", len(paths))
        try:                                    # файл, брошенный на блок со своим фото (Street, Plants), идёт в этот блок
            widget = self.winfo_containing(e.x_root, e.y_root)
        except Exception:  # noqa: BLE001
            widget = None
        w = widget
        while w is not None:
            h = getattr(w, "drop_handler", None)
            if callable(h):
                img = self.first_image(paths)
                if img:
                    h(img)
                return e.action
            w = getattr(w, "master", None)
        self.start_files(paths)
        return e.action

    def first_image(self, paths):
        """Первый настоящий файл-изображение из списка (папки раскрываются) или None с подсказкой."""
        for p in self.expand_paths(paths):
            ok, msg = validate_image(p)
            if ok:
                return p
        self.toast("Нужен файл-изображение")
        return None

    def pick_file(self):
        p = filedialog.askopenfilename(title="Выберите изображение", filetypes=[
            ("Изображения", " ".join("*" + e for e in sorted(IMG_EXT))), ("Все файлы", "*.*")])
        if p:
            self.start_files([p])

    @staticmethod
    def _paste_handler_at(widget):
        """Блок под указателем мыши, который умеет принимать картинку (у него есть paste_handler), или None."""
        w = widget
        while w is not None:
            h = getattr(w, "paste_handler", None)
            if callable(h):
                return h
            w = getattr(w, "master", None)
        return None

    def _paste(self, _e=None):
        """Ctrl+V: картинка идёт в блок, над которым стоит указатель мыши; текст — в поле, где стоит курсор ввода."""
        try:
            typing = isinstance(self.focus_get(), (tk.Entry, tk.Text))
        except Exception:  # noqa: BLE001  — например, открыт выпадающий список
            typing = False
        try:
            x, y = self.winfo_pointerxy()
            widget = self.winfo_containing(x, y)
        except Exception:  # noqa: BLE001
            widget = None

        # вставка идёт в главный блок текущей вкладки, а не в то, над чем стоит мышь
        current = getattr(self, "current", None)
        page = self.pages.get(current) if current else None
        handler = None
        if page is not None:
            if current == "sun" and hasattr(page, "paste_image_at"):
                handler = lambda: page.paste_image_at(widget)
            elif callable(getattr(page, "paste_handler", None)):
                handler = page.paste_handler
        if handler is None:
            handler = self._paste_handler_at(widget)

        # Ctrl+C по файлу в проводнике кладёт в буфер список путей, а не
        # картинку: такие файлы сразу отправляем в анализ.
        try:
            from PIL import ImageGrab

            clip = ImageGrab.grabclipboard()
        except Exception:  # noqa: BLE001
            clip = None
        if isinstance(clip, list) and clip:
            self.start_files([str(p) for p in clip if str(p).strip()])
            return "break"

        if handler is not None:
            if typing:                      # курсор в поле ввода: если в буфере текст, он вставится туда сам
                try:
                    from PIL import ImageGrab

                    if ImageGrab.grabclipboard() is None:
                        return
                except Exception:  # noqa: BLE001
                    return
            handler()
            return "break"
        if typing:
            return

        if getattr(self, "current", None) in ("plants", "map"):
            page = self.pages.get(self.current)
            if page and hasattr(page, "paste_from_clipboard"):
                page.paste_from_clipboard()
                return

        try:
            from PIL import ImageGrab

            data = ImageGrab.grabclipboard()
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, list):
            self.start_files(data)
        elif data is not None:
            f = CACHE_DIR / f"clipboard_{time.strftime('%Y%m%d_%H%M%S')}.png"
            data.save(f)
            self.start_files([str(f)])
        else:
            self.toast("В буфере обмена нет изображения")

    # ---------- приватность и очистка ----------
    def apply_limits(self):
        ocr.configure(self.cfg)
        thermal.configure(self.cfg)
        self.apply_nav_visibility()
        self.refresh_side_status()

    def _nav_hidden(self):
        hidden = set()
        if not self.cfg.get("keep_logs", True):
            hidden.add("logs")
        return hidden

    def apply_nav_visibility(self):
        """Скрывать недоступное полностью, а не показывать «недоступно в офлайне»."""
        hidden = self._nav_hidden()
        for key, item in self.nav.items():
            if key in hidden:
                item["row"].pack_forget()
            elif not item["row"].winfo_manager():
                item["row"].pack(in_=item["parent"], fill="x", pady=2)
        cur = getattr(self, "current", None)
        if cur in hidden:
            self.goto("analyze" if "analyze" not in hidden else "settings")

    def apply_privacy(self):
        history.set_enabled(self.cfg.get("keep_history", True))
        history.set_encryption(self.cfg.get("encrypt_history", False))
        logbus.set_enabled(self.cfg.get("keep_logs", True))
        self.apply_nav_visibility()
        self.pages["analyze"].render()

    def reset_workspace(self, logs=True):
        if not self.cfg.get("clear_on_new", True):
            return
        # поля-подсказки: страна, город, области, покрытие, растение
        self.pre.update({"country": None, "city": "", "regions": [], "area": None,
                         "sub": "", "surface": "", "vegetation": "", "terrain": "",
                         "plant": "", "shot": "auto"})
        self.extra_local.clear()
        for key in ("analyze", "sun", "describe", "weather", "investigation", "map", "exif"):
            try:
                self.pages[key].reset()
            except Exception:  # noqa: BLE001
                self.log.exception("не удалось очистить страницу %s", key)
        try:
            for f in mapillary.THUMB_DIR.glob("*"):
                f.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            web_search.cleanup()
        except Exception:  # noqa: BLE001
            pass
        if logs:
            logbus.clear()
            self.pages["logs"].clear_all()

    def clear_history_now(self):
        n = history.clear_all()
        self.pages["analyze"].render()
        self.toast(f"История очищена: {n}")

    def _purge_cache(self, only=None):
        """Удаляет временные файлы, которые больше не нужны. Возвращает (файлов, байт).
        only — какие группы чистить: compare (найденные фото и снимки страниц), mapillary, webcams, tmp (эмбеддинги,
        служебные файлы), clipboard (вставленное из буфера). None — всё, кроме clipboard.
        Не трогает: профиль браузера (в нём запомнены капча и cookie), эмбеддинги ориентиров, погоду, растения,
        модель, историю. Файлы probe_fail_*.json и diag_*.json — диагностика плиток Google — остаются до ручной очистки."""
        groups = set(only) if only else {"compare", "mapillary", "webcams", "tmp"}
        freed = removed = 0

        def wipe(path):
            nonlocal freed, removed
            try:
                size = path.stat().st_size
                path.unlink()
                freed += size
                removed += 1
            except OSError:
                pass

        def files(folder, pattern="*"):
            try:
                return [f for f in folder.glob(pattern) if f.is_file()]
            except OSError:
                return []

        if "clipboard" in groups:
            for f in files(CACHE_DIR, "clipboard_*.png"):
                wipe(f)
        if "compare" in groups:
            for f in files(CACHE_DIR / "compare"):
                if not f.name.startswith(("probe_fail_", "diag_")):
                    wipe(f)
        for d in ("mapillary", "webcams"):
            if d in groups:
                for f in files(CACHE_DIR / d):
                    wipe(f)
        if "tmp" in groups:
            for pat in ("txt_*.npy", "*.args"):
                for f in files(CACHE_DIR, pat):
                    wipe(f)
        if removed:
            self.log.info("кэш очищен: %d файлов, %.1f МБ", removed, freed / (1024 * 1024))
        return removed, freed

    def clear_temp_now(self):
        """Кнопка в настройках: временные файлы, буфер, диагностика и __pycache__. Историю, логи, растения,
        погоду и профиль браузера не трогает."""
        import shutil

        removed, freed = self._purge_cache({"compare", "mapillary", "webcams", "tmp", "clipboard"})
        for f in list((CACHE_DIR / "compare").glob("probe_fail_*.json")) + list((CACHE_DIR / "compare").glob("diag_*.json")):
            try:
                freed += f.stat().st_size
                f.unlink()
                removed += 1
            except OSError:
                pass
        for pc in Path(__file__).parent.rglob("__pycache__"):
            try:
                for f in pc.iterdir():
                    if f.is_file():
                        try:
                            freed += f.stat().st_size
                            removed += 1
                        except OSError:
                            pass
                shutil.rmtree(pc, ignore_errors=True)
            except OSError:
                pass
        mb = freed / (1024 * 1024)
        self.toast(f"Очищено: {removed} файлов, освобождено {mb:.1f} МБ", 4000)
        self.log.info("очистка временных файлов: %d файлов, %.1f МБ", removed, mb)

    def clear_logs_now(self):
        logbus.clear()
        self.pages["logs"].clear_all()
        self.toast("Логи очищены")

    # ---------- запуск анализа ----------
    def start_files(self, paths):
        ap = self.pages["analyze"]
        self.goto("analyze")
        if self.busy:
            ap.flash_error("Идёт анализ — дождитесь завершения.")
            return
        good, bad = [], []
        expanded = self.expand_paths(paths) if (len(paths) == 1 and Path(paths[0]).is_dir()) or len(paths) > 1 else paths
        if len(expanded) > MAX_FILES:
            self.toast(f"Обрабатываю только один файл из {len(expanded)}")
            expanded = expanded[:MAX_FILES]
        for p in expanded:
            ok, msg = validate_image(p)
            (good if ok else bad).append(p if ok else msg)
        for msg in bad:
            self.log.warning("файл отклонён: %s", msg)
        if not good:
            ap.flash_error(bad[0] if bad else "Нет файлов.")
            return
        if bad:
            ap.flash_error(bad[0])
        if self.cfg.get("auto_start", False):
            self.begin_analysis(good[0])
        else:
            ap.stage_photo(good[0])               # фото показано, анализ — по кнопке «Искать»

    def begin_analysis(self, path):
        self.shared_photo = None                    # новый анализ: общее фото Street больше не нужно
        self._purge_cache()                         # результаты прошлого фото заменяются новыми — их файлы больше не нужны
        self.reset_workspace()
        self.sess = pipeline.new_state(path, self.pre)
        self._apply_pre_to_state(self.sess)
        self.busy = True
        ap = self.pages["analyze"]
        ap._clear_err()
        ap.show_preview(path)
        self.refresh()
        threading.Thread(target=self._worker, args=(self.sess,), daemon=True).start()

    def _apply_pre_to_state(self, st):
        pre = st.get("pre") or {}
        if pre.get("country"):
            st["hints"]["country"] = pre["country"]
        if pre.get("city"):
            st["city"] = pre["city"]
        st["pre"] = dict(pre)
        try:
            self.pages["describe"].apply_pre(pre)
        except Exception:  # noqa: BLE001
            self.log.exception("не удалось перенести отметки на страницу «Что на фото»")

    def set_pre(self, **kw):
        old = dict(self.pre)
        self.pre.update(kw)
        st = self.sess
        if not st or self.busy or not st.get("clip") or old == self.pre:
            return
        st["pre"] = dict(self.pre)
        self._apply_pre_to_state(st)
        if old.get("city") != self.pre.get("city"):
            st["city"] = self.pre.get("city") or None             # город из «Где искать» (в том числе очистка)
        if any(old.get(k) != self.pre.get(k) for k in ("shot", "sub", "country", "city", "regions", "area", "tz_mode",
                                                        "conv_date", "conv_tz", "conv_temp", "conv_weather",
                                                        "plant")):
            self._run_bg(pipeline.rerun_clip, st, self.cfg, self.get_locator, self._emit)
        else:
            history.save(st)
            self.refresh()

    def _worker(self, state):
        try:
            pipeline.run_auto(state, self.cfg, self.get_locator, lambda *a: self.events.put(("render",)),
                              gaz_fn=self.get_gaz)
        except Exception:  # noqa: BLE001
            self.log.exception("необработанная ошибка анализа")
            for i, s in enumerate(state["steps"]):
                if s["status"] == "running":
                    pipeline.set_step(state, i, "fail", "внутренняя ошибка, см. «Логи»")
            history.save(state)
        finally:
            self.events.put(("done",))
            self.events.put(("call", self._after_analysis))

    def _remember_session(self):
        st = self.sess or {}
        if st.get("file"):
            self.remember_photo(st["file"], point=st.get("point"), clip=st.get("clip"),
                                ocr=st.get("ocr"), exif=st.get("exif"))

    def _after_analysis(self):
        """«Местность» с выбранным типом: анализ дал точку — тип сразу ищется на вкладке Terrain."""
        self._remember_session()
        t = self.pre.get("terrain")
        st = self.sess
        if self.pre.get("shot") != "terrain" or not t or not st or not st.get("file") or not st.get("point"):
            return
        try:
            self.goto("terrain")
            self.pages["terrain"].start_for(t)
        except Exception:  # noqa: BLE001
            self.log.exception("не удалось запустить поиск местности")

    # ---------- общие объекты ----------
    def get_gaz(self):
        with self._gaz_lock:
            if self.gaz is None:
                self.gaz = Gazetteer()
            return self.gaz

    def get_locator(self):
        gaz = self.get_gaz()
        key = (self.cfg["device"], self.cfg["model_id"], self.cfg["threads"], self.cfg.get("model_dir", ""))
        if self.locator is None or self._loc_key != key:
            self.locator = StreetCLIP(gaz, device=self.cfg["device"], model_id=self.cfg["model_id"],
                                      threads=self.cfg["threads"], model_dir=netcfg.model_dir(self.cfg))
            self._loc_key = key
        if not self.locator.loaded:
            self.events.put(("model", "ИИ-модель · загрузка…"))
        return self.locator

    def _warmup(self):
        try:
            self.get_gaz()
            self.events.put(("call", self._after_gaz))
        except Exception:  # noqa: BLE001
            self.log.exception("не удалось загрузить справочник городов (pip install geonamescache)")
        self.refresh_exif_status()

    def _after_gaz(self):
        if self.current == "sun":
            self.pages["sun"].render()
        elif self.current == "settings":
            self.pages["settings"].render()

    def refresh_exif_status(self):
        exe = exif.find_exiftool(self.cfg["exiftool_path"])
        if exe:
            v = exif.exiftool_version(exe)
            txt = f"ExifTool · {v or 'найден'}"
        else:
            txt = "ExifTool · не найден (режим Pillow)"
        self.events.put(("call", lambda: self.st_exif.configure(
            text=txt, text_color=C["mute"] if exe else C["warn"])))

    def _side_line(self, label, text, color):
        label.configure(text=text, text_color=color)

    def show_missing(self, kind):
        """Перейти в настройки и подсветить недостающие API/ИИ."""
        names = self._api_missing if kind == "api" else self._ai_missing
        self.goto("settings")
        self.after(120, lambda: self.pages["settings"].flash_missing(kind, names))

    def refresh_side_status(self):
        """Внизу — версия и состояние API/ИИ."""
        try:
            miss_tok = ai_status.missing_tokens(self.cfg)
            self._api_missing = miss_tok
            if miss_tok:
                self._side_line(self.st_api, f"API: {len(miss_tok)} нет", C["bad"])
            else:
                self._side_line(self.st_api, "API: всё настроено", C["mute"])
            miss_ai = ai_status.missing_names(self.cfg)
            self._ai_missing = miss_ai
            if miss_ai:
                self._side_line(self.st_ai, f"Модели: {len(miss_ai)} не скачаны", C["bad"])
            else:
                self._side_line(self.st_ai, "Модели: всё скачано", C["mute"])
        except Exception:  # noqa: BLE001
            self.log.exception("статус в статусбаре")

    def _side_refresh_tick(self):
        try:
            self.refresh_side_status()
        finally:
            try:
                self.after(60000, self._side_refresh_tick)
            except tk.TclError:
                pass

    def _check_updates_async(self):
        cfg = dict(self.cfg)
        if cfg.get("offline_mode") or cfg.get("check_updates") is False:
            return

        def work():
            body = None
            try:
                body = updates.check(cfg)
            except Exception:  # noqa: BLE001
                self.log.debug("проверка обновлений не удалась", exc_info=True)
            self.events.put(("call", lambda: self._update_available(body)))

        threading.Thread(target=work, daemon=True).start()
        try:
            self.after(5 * 60 * 1000, self._check_updates_async)
        except tk.TclError:
            pass

    def _update_available(self, body):
        self._pending_update = body
        if body:
            self.st_update.configure(
                text=f"Вышло обновление v{body['version']} · обновиться",
                text_color=C["ok"])
            if not self.st_update.winfo_manager():
                self.st_update.pack(side="right", padx=(12, 0))
            self.toast(f"Вышло обновление v{body['version']} — Настройки → Скачать для работы", 7000)
        else:
            self.st_update.pack_forget()

    def update_model_status(self):
        if self.locator is not None and self.locator.loaded:
            self.st_model.configure(text=f"ИИ-модель · готова ({self.locator.actual_device})")
        else:
            self.st_model.configure(text="ИИ-модель · загрузится при анализе", text_color=C["mute"])

    # ---------- действия с состоянием ----------
    def _can_edit(self):
        if not self.sess:
            self.toast("Сначала загрузите фото")
            return False
        if self.busy:
            self.toast("Дождитесь окончания анализа")
            return False
        return True

    def select_hypothesis(self, i):
        if not self._can_edit():
            return
        st = self.sess
        p = st["clip"]["places"][i]
        label = f"{p['city']}, {p['country']}" if p.get("city") else f"{p['lat']:.4f}, {p['lon']:.4f}"
        st["point"] = pipeline.make_point(p["lat"], p["lon"], label, "geoclip", hyp=i)
        st["sun"] = None
        st["city"] = None
        pipeline.set_step(st, 1, "ok", label)
        pipeline.set_step(st, 2, "action", "Это координаты, не улица. Откройте «Что на фото» и укажите, что видите")
        pipeline.set_step(st, 3, "pending", "")
        history.save(st)
        self.refresh()

    def confirm_point(self, lat, lon, label, go=False):
        if not self._can_edit():
            return
        st = self.sess
        hyp = (st.get("point") or {}).get("hyp")
        label = label or f"{lat:.5f}, {lon:.5f}"
        st["point"] = pipeline.make_point(lat, lon, label, "manual", hyp=hyp)
        st["sun"] = None
        pipeline.set_step(st, 2, "ok", f"{label}  ·  {lat:.5f}, {lon:.5f}")
        pipeline.set_step(st, 3, "action", "Введите время и тень, затем нажмите «Проверить»")
        history.save(st)
        self.refresh()
        self.ensure_address()
        if go:
            self.goto("sun")

    def start_place(self, city, iso=None):
        """Страна и город выбраны без фото: создаём «место без фото» — точка в центре города, дальше работают
        «Что на фото», карта, Street. Анализа фото нет (шаги ExifTool и GeoCLIP пропущены)."""
        city = (city or "").strip()
        if not city:
            return
        if self.busy:
            self.toast("Дождитесь окончания анализа")
            return
        gaz = self.get_gaz()
        query = f"{city}, {gaz.countries.get(iso, '')}" if iso and "," not in city else city
        self.toast(f"Ищу «{query}»…")

        def work():
            try:
                res, err = geocode.find_city(query, gaz), None
            except Exception as e:  # noqa: BLE001
                res, err = None, str(e)
                self.log.warning("город «%s» не найден: %s", query, e)

            def apply():
                if self.busy or self.sess:                       # пока искали, начался анализ или открыли запись
                    return
                if not res:
                    self.toast(f"Город «{query}» не найден" + (" (нет сети?)" if err else "") +
                               " — впишите по-английски, например Madrid", 5000)
                    return
                st = pipeline.new_state(None, self.pre, name=f"Место: {res['label']}")
                st["city"] = city
                if iso:
                    st["hints"]["country"] = iso
                st["point"] = pipeline.make_point(res["lat"], res["lon"], res["label"], "city")
                pipeline.set_step(st, 0, "skipped", "нет фото — место выбрано вручную")
                pipeline.set_step(st, 1, "skipped", "нет фото — место выбрано вручную")
                pipeline.set_step(st, 2, "action", "Это центр города, не улица. Откройте «Что на фото» и укажите, что видите")
                self._keep_photos = True                          # фото, выбранные вручную, остаются
                try:
                    self.reset_workspace(logs=False)
                finally:
                    self._keep_photos = False
                self.sess = st
                history.save(st)
                self.toast(f"Поиск идёт вокруг: {res['label']}")
                self.refresh()
                self.ensure_address()

            self.events.put(("call", apply))

        threading.Thread(target=work, daemon=True).start()

    def set_city(self, text):
        st = self.sess
        if not st:
            return
        new = (text or "").strip()
        base = pipeline.city_info({**st, "city": None})[0]
        override = None if (not new or new == base) else new
        if override == (st.get("city") or None):
            self.refresh()
            return
        if self.busy:
            self.toast("Дождитесь окончания анализа")
            self.refresh()
            return
        st["city"] = override
        history.save(st)
        if override:
            self.log.info("город для поиска: «%s» — ищу координаты", override)
            self._move_to_city(override)
        else:
            self._restore_clip_point()
        self.refresh()

    def _move_to_city(self, name):
        st = self.sess
        self.toast(f"Ищу «{name}»…")

        def work():
            try:
                res = geocode.find_city(name, self.get_gaz())
                err = None
            except Exception as e:  # noqa: BLE001
                res, err = None, str(e)
                self.log.warning("город «%s» не найден: %s", name, e)

            def apply():
                if self.sess is not st or (st.get("city") or "") != name:
                    return
                if not res:
                    self.toast(f"Город «{name}» не найден" + (" (нет сети?)" if err else "") +
                               " — впишите по-английски, например Madrid, Spain", 5000)
                    return
                hyp = (st.get("point") or {}).get("hyp")
                st["point"] = pipeline.make_point(res["lat"], res["lon"], res["label"], "city", hyp=hyp)
                st["sun"] = None
                st["address"] = None
                pipeline.set_step(st, 2, "action", "Это центр города, не улица. Откройте «2. Что на фото» и укажите, что видите")
                pipeline.set_step(st, 3, "pending", "")
                history.save(st)
                self.toast(f"Поиск перенесён: {res['label']}")
                self.refresh()
                self.ensure_address()

            self.events.put(("call", apply))

        threading.Thread(target=work, daemon=True).start()

    def _restore_clip_point(self):
        st = self.sess
        idx, p = pipeline.clip_place(st)
        if not p:
            return
        label = f"{p['city']}, {p['country']}" if p.get("city") else f"{p['lat']:.4f}, {p['lon']:.4f}"
        st["point"] = pipeline.make_point(p["lat"], p["lon"], label, "geoclip", hyp=idx)
        st["sun"] = None
        st["address"] = None
        pipeline.set_step(st, 2, "action", "Это координаты, не улица. Откройте «Что на фото» и укажите, что видите")
        pipeline.set_step(st, 3, "pending", "")
        history.save(st)
        self.toast(f"Точка вернулась к координатам ИИ: {label}")
        self.ensure_address()

    def record_sun(self, res):
        st = self.sess
        st["sun"] = res
        pipeline.set_step(st, 3, {"ok": "ok", "warn": "warn", "fail": "fail", "none": "action"}[res["status"]],
                          res["headline"])
        history.save(st)
        self.refresh()

    def reject_and_next(self):
        if not self._can_edit():
            return
        st = self.sess
        hyp = (st.get("point") or {}).get("hyp")
        if hyp is None:
            return
        if hyp not in st["rejected"]:
            st["rejected"].append(hyp)
        self.log.info("гипотеза %d отклонена проверкой SunCalc", hyp)
        nxt = next((i for i in range(len(st["clip"]["places"])) if i not in st["rejected"]), None)
        if nxt is None:
            st["sun"] = None
            history.save(st)
            self.refresh()
            self.toast("Все гипотезы отклонены")
            self.goto("analyze")
            return
        self.select_hypothesis(nxt)
        self.goto("map")

    # ---------- фоновые задачи ----------
    def _run_bg(self, fn, *args):
        self.busy = True
        self.refresh()

        def work():
            try:
                fn(*args)
            except Exception:  # noqa: BLE001
                self.log.exception("ошибка фоновой задачи")
            finally:
                self.events.put(("done",))

        threading.Thread(target=work, daemon=True).start()

    def _emit(self, *_a):
        self.events.put(("render",))

    def set_hints(self, side, script, country=None):
        if not self._can_edit():
            return
        st = self.sess
        st["hints"] = {"side": side, "script": script, "country": country}
        self._run_bg(pipeline.rerun_clip, st, self.cfg, self.get_locator, self._emit)

    def run_ocr(self, photo=None, at=None, on_done=None):
        if photo and os.path.isfile(photo):                 # своё фото из блока: результат не относится к сессии Analysis
            if self.busy:
                self.toast("Дождитесь окончания поиска")
                return on_done and on_done()
            self.busy = True
            self.refresh()

            def work():
                o = {"error": "", "items": [], "tokens": [], "hits": [], "script": None}
                try:
                    o = ocr.read_text(photo, self.cfg.get("ocr_langs", "en,ru"), self.cfg.get("ocr_backend", "auto"))
                    if at and o.get("tokens"):
                        o["hits"] = osm.search_text(
                            o["tokens"], at[0], at[1], radius=self.cfg.get("text_radius", 5000),
                            url=self.cfg.get("overpass_url", "https://overpass-api.de/api/interpreter"))
                except ocr.OCRUnavailable as e:
                    o["error"] = str(e)
                except Exception as e:  # noqa: BLE001
                    self.log.exception("OCR своего фото: ошибка")
                    o["error"] = str(e) or e.__class__.__name__
                finally:
                    self.extra_local["ocr"] = o
                    self.events.put(("done",))
                self.events.put(("call", lambda: on_done and on_done()))

            threading.Thread(target=work, daemon=True).start()
            return
        if not self._can_edit():
            return
        if not self.sess.get("file"):
            return self.toast("У этого места нет фото: выберите его кнопкой «Выбрать фото…» в блоке")
        self._run_bg(pipeline.run_ocr_manual, self.sess, self.cfg, self._emit)

    # ---------- сравнение URL (ручной режим) ----------
    def _area_for_compare(self):
        """«Где искать» (области РФ / круг на карте) → функция «точка в области?» для сравнения найденных фото."""
        pre = (self.sess or {}).get("pre") or self.pre
        if not (pre.get("regions") or pre.get("area")):
            return None
        from core import regions

        gaz = self.get_gaz()
        ok, _ = regions.make_filter(pre, gaz)

        def inside(lat, lon):
            near = gaz.nearest(lat, lon)
            return ok({"lat": lat, "lon": lon, "admin1": near.get("admin1", ""), "iso": near.get("iso", "")})

        return {"ok": inside, "hide": self.cfg.get("hide_bad", True)}

    def _sun_for_compare(self):
        """Данные SunCalc для проверки найденных фото: только если проверка включена в настройках и на вкладке
        «Солнце» указаны дата, время и высота+тень или азимут. Иначе None (сравнение идёт без неё)."""
        if not self.cfg.get("scan_on", True):
            return None
        try:
            sv = self.pages["sun"].v
            inp = sun_scan.parse_inputs(sv["date"].get(), sv["time"].get(), sv["h"].get(), sv["l"].get(),
                                        sv["bear"].get(), sv["tel"].get(), sv["taz"].get())
        except Exception:  # noqa: BLE001  — поля не заполнены или страницы нет
            return None
        if inp["ratio"] is None and inp["bearing"] is None:
            return None
        return {"inp": inp, "tz_of": lambda la, lo: self.get_gaz().timezone_at(la, lo), "fallback_tz": sv["tz"].get() or "UTC",
                "hide_bad": self.cfg.get("hide_bad", True)}

    def run_compare_urls(self, urls, on_progress, on_done, page=None, photo=None, engines=None, place=None):
        st = self.sess
        if self.busy:
            self.toast("Дождитесь окончания анализа")
            return on_done("Дождитесь окончания анализа")
        own = bool(photo and os.path.isfile(photo))
        if not own and not (st and st.get("file")):
            return on_done("Выберите фото для поиска или загрузите фото на вкладке Analysis.")
        try:
            web_search.set_known_cities(self.get_gaz().cyr_cities)      # русские названия городов: узнаём «чужой» город в описании
        except Exception:  # noqa: BLE001
            self.log.debug("справочник русских названий городов недоступен", exc_info=True)
        self.busy = True
        self._purge_cache({"compare"})              # прошлые найденные фото заменяются новыми
        web_search.CANCEL.clear()
        path = photo if own else st["file"]     # фото для поиска или фото из анализа
        sun = self._sun_for_compare()
        area = self._area_for_compare()
        hints = []                                          # куда смотреть Википедии: точка на карте и гипотезы GeoCLIP
        try:
            pt = (st or {}).get("point")
            if pt:
                hints.append({"lat": pt["lat"], "lon": pt["lon"], "label": pt.get("label", "")})
            for pl in (((st or {}).get("clip") or {}).get("places") or [])[:3]:
                hints.append({"lat": pl["lat"], "lon": pl["lon"],
                              "label": ", ".join(x for x in (pl.get("city"), pl.get("country")) if x)})
        except Exception:  # noqa: BLE001
            hints = []

        place_arg = self._place_arg(place) if place else None
        web_search.MATCH.update(model=self.cfg.get("match_model", "auto"), device=self.cfg.get("device", "cpu"),
                                threads=int(self.cfg.get("threads") or 0), model_dir=netcfg.model_dir(self.cfg),
                                place_thr=int(self.cfg.get("match_place", 15)) / 100)
        thermal.configure(self.cfg)

        def work():
            err = ""
            try:
                res = web_search.compare_urls(
                    path, urls, locator=self.get_locator(), page=page, sun=sun, area=area,
                    engines=engines, hints=hints, place=place_arg,
                    street_only=self.cfg.get("ws_street_only", True),
                    on_progress=lambda m, f: self.events.put(("call", lambda: on_progress(m, f))))
                if st:
                    st["web_search"] = res
                    history.save(st)
                else:                                   # фото анализа нет — результаты держим отдельно, в историю не пишем
                    self.ws_local = {"web_search": res}
            except Exception as e:  # noqa: BLE001
                if web_search.CANCEL.is_set():
                    self.log.info("поиск остановлен пользователем")
                    err = "Поиск остановлен."
                else:
                    self.log.exception("сравнение URL: ошибка")
                    err = logbus.redact(str(e) or e.__class__.__name__)
            finally:
                self.events.put(("done",))              # busy сбрасывается при любом исходе, иначе кнопки остаются серыми
            self.events.put(("call", lambda: on_done(err)))

        threading.Thread(target=work, daemon=True).start()

    def stop_search(self):
        """Кнопка «Остановить»: поиск прерывается на ближайшей проверке, окно браузера закрывается."""
        web_search.CANCEL.set()
        self.toast("Останавливаю…")

    def _place_arg(self, spec):
        """spec из панели: {region: код|None, city: str, small: bool, max: int, per_city: int} → аргумент для web_search."""
        code, name = spec.get("region"), (spec.get("city") or "").strip()
        small, cap = bool(spec.get("small")), int(spec.get("max") or 25)
        url = self.cfg.get("overpass_url", "https://overpass-api.de/api/interpreter")
        conv = {k: (spec.get("conv") or {}).get(k) for k in ("conv_date", "conv_tz", "conv_temp", "conv_weather")}
        conv = {k: v for k, v in conv.items() if v}       # свои условия этого поиска — вкладку Analysis они не трогают
        stats = {}

        def resolve(say):
            gaz = self.get_gaz()
            notes = []
            if name:
                c = city_search.find_one(gaz, name, [code] if code else None)
                if not c:
                    return [], [f"Город «{name}» не найден."]
                cities = [c]
            else:
                cities, notes = city_search.towns_in_regions(gaz, [code], small=small, url=url, say=say)
                stats["total"] = len(cities)
                before = list(cities)
                cities, note = city_search.narrow_by_conversation(cities, conv, say)
                stats["after_weather"] = len(cities)
                if note:
                    notes.append(note)
                if not cities and before:
                    # условия (погода/температура на дату) не подошли ни одному городу: выбираем по ним ничего нельзя,
                    # но искать дом в области всё равно нужно — продолжаем по всем городам, не бросаем поиск
                    if self.cfg.get("auto_relax", True):
                        cities = before
                        stats["relaxed"] = True
                    else:
                        notes.append(f"По условиям погоды не подошёл ни один из {len(before)} городов "
                                     f"(ослабьте условия или включите «ослаблять условия» в настройках).")
                if len(cities) > cap:
                    stats["capped"] = cap
                    cities = cities[:cap]
            return cities, notes

        return {"resolve": resolve, "per_city": int(spec.get("per_city") or 30), "threshold": 0.70, "stats": stats,
                "city_name": name, "overpass_url": url}

    def ensure_address(self):
        st, pt = self.sess, (self.sess or {}).get("point")
        if not (self.cfg.get("reverse_geocode", True) and pt):
            return
        a = st.get("address")
        if a and abs(a["lat"] - pt["lat"]) < 1e-5 and abs(a["lon"] - pt["lon"]) < 1e-5:
            return
        sid, lat, lon = st["id"], pt["lat"], pt["lon"]

        def work():
            try:
                addr = export.reverse_geocode(lat, lon)
            except Exception as e:  # noqa: BLE001
                self.log.warning("адрес не определён: %s", e)
                return
            def apply():
                if self.sess is st and st["id"] == sid:
                    st["address"] = addr
                    history.save(st)
                    self.refresh()
            self.events.put(("call", apply))

        threading.Thread(target=work, daemon=True).start()

    # ---------- экспорт ----------
    def export_one(self, kind):
        st = self.sess
        if not st or not st.get("point"):
            self.toast("Пока нечего экспортировать — нет точки")
            return
        try:
            f = {"html": export.save_report, "kml": lambda s: export.save_kml([s], s["id"]),
                 "csv": lambda s: export.save_csv([s], s["id"])}[kind](st)
        except Exception:  # noqa: BLE001
            self.log.exception("экспорт не удался")
            self.toast("Экспорт не удался, см. «Логи»")
            return
        self.toast(f"Сохранено: reports/{f.name}")
        if kind == "html":
            T.open_path(f)

    # ---------- Mapillary ----------
    def _own_target(self, photo, at, on_done):
        """Куда писать результат Mapillary/камер.
        photo — фото, выбранное вручную в блоке: тогда работаем с ним и с координатами из «Текущей точки»,
        результат кладём в extra_local (сессии Analysis он не принадлежит).
        Иначе берём сессию Analysis, как раньше.
        Возвращает (путь_к_фото, (lat, lon), словарь_для_результата, сессия_или_None) или None (on_done уже вызван)."""
        st = self.sess
        if self.busy:
            self.toast("Дождитесь окончания поиска")
            on_done("")
            return None
        if photo and os.path.isfile(photo):
            pt = (st or {}).get("point")
            if not at and pt:
                at = (pt["lat"], pt["lon"])
            if not at:
                on_done("Укажите широту и долготу в блоке «Текущая точка» выше.")
                return None
            return photo, (at[0], at[1]), self.extra_local, None
        if not st:
            on_done("Выберите фото: кнопка «Выбрать фото…» в этом блоке или вкладка Analysis.")
            return None
        pt = st.get("point")
        if not st.get("file"):
            on_done("У этого места нет фото: выберите его кнопкой «Выбрать фото…» в этом блоке.")
            return None
        if not pt:
            on_done("Сначала выберите точку.")
            return None
        return st["file"], (pt["lat"], pt["lon"]), st, st

    def run_mapillary(self, radius, limit, on_progress, on_done, photo=None, at=None):
        tg = self._own_target(photo, at, on_done)
        if not tg:
            return
        path, (lat, lon), target, st = tg
        if not self.cfg.get("mapillary_token"):
            return on_done("Нужен токен Mapillary: Настройки → Автоматизация.")
        self.busy = True

        def work():
            err = ""
            try:
                items = street_search.find_similar(self.cfg["mapillary_token"], lat, lon, radius, limit,
                                                   self.get_locator(), path, cfg=self.cfg,
                                                   on_progress=lambda m, f: self.events.put(("call", lambda: on_progress(m, f))))
                target["mapillary"] = {"lat": lat, "lon": lon, "radius": radius,
                                       "items": [{k: v for k, v in it.items() if k != "thumb"} for it in items]}
                if st:
                    history.save(st)
            except Exception as e:  # noqa: BLE001
                self.log.exception("Mapillary: ошибка")
                err = logbus.redact(str(e) or e.__class__.__name__)
            finally:
                self.events.put(("done",))
            self.events.put(("call", lambda: on_done(err)))

        threading.Thread(target=work, daemon=True).start()

    def run_webcams(self, radius_km, on_progress, on_done, at=None, photo=None):
        st = self.sess
        if at and st and not photo:                         # координаты заданы явно (страница «Описание»)
            if not self._can_edit():
                return on_done("")
            path, (lat, lon), target, street = st["file"], (at[0], at[1]), st, (at[2] or "")
        else:
            tg = self._own_target(photo, at, on_done)
            if not tg:
                return
            path, (lat, lon), target, st = tg
            if st:
                street = ((st.get("address") or {}).get("road") or "").strip()
                if not street:
                    street = ((st.get("address") or {}).get("text") or "").split(",")[0].strip()
            else:
                street = (at[2] if len(at) > 2 else "") or ""
        self.busy = True

        def work():
            err = ""
            try:
                target["webcams"] = webcams.check(
                    path, lat, lon, radius_km, (self.cfg.get("windy_key") or "").strip(),
                    self.cfg.get("overpass_url", "https://overpass-api.de/api/interpreter"), self.get_locator(), street,
                    on_progress=lambda m, f: self.events.put(("call", lambda: on_progress(m, f))),
                    commons=self.cfg.get("cam_commons", True))
                if st:
                    history.save(st)
            except Exception as e:  # noqa: BLE001
                self.log.exception("камеры: ошибка")
                err = logbus.redact(str(e) or e.__class__.__name__)
            finally:
                self.events.put(("done",))
            self.events.put(("call", lambda: on_done(err)))

        threading.Thread(target=work, daemon=True).start()

    def expand_paths(self, paths):
        out = []
        for p in paths:
            pp = Path(p)
            if pp.is_dir():
                out += [str(f) for f in sorted(pp.iterdir()) if f.is_file() and f.suffix.lower() in IMG_EXT]
            else:
                out.append(str(pp))
        return out

    # ---------- история ----------
    def open_history(self, entry_id):
        if self.busy:
            self.toast("Дождитесь окончания анализа")
            return
        try:
            st = history.load(entry_id)
        except Exception:  # noqa: BLE001
            self.log.exception("не удалось открыть запись истории")
            return
        for i, s in enumerate(st["steps"]):
            if s["status"] == "running":
                st["steps"][i] = {"status": "warn", "text": "прервано (программа была закрыта)"}
        self.reset_workspace(logs=False)
        self.sess = st
        self.log.info("открыта запись истории: %s", st["name"])
        ap = self.pages["analyze"]
        if st.get("file") and Path(st["file"]).exists():
            ap.show_preview(st["file"])
        elif not st.get("file"):
            ap.drop_title.configure(text=st["name"])
        else:
            ap.drop_title.configure(text=st["name"] + "  (файл перемещён или удалён)")
        self.refresh()

    def _open_latest(self):
        if not self.cfg.get("keep_history", True):
            return
        entries = history.list_entries(1)
        if entries:
            self.open_history(entries[0][0])

    # ---------- очередь событий ----------
    def _poll(self):
        try:
            while True:
                ev = self.events.get_nowait()
                try:
                    kind = ev[0]
                    if kind == "render":
                        self.refresh()
                    elif kind == "done":
                        self.busy = False
                        self._purge_cache({"tmp"})
                        self.update_model_status()
                        self.refresh()
                        self.ensure_address()
                    elif kind == "call":
                        ev[1]()
                    elif kind == "model":
                        self.st_model.configure(text=ev[1])
                except Exception:  # noqa: BLE001
                    self.log.exception("ошибка обработки события %s", ev[0] if ev else ev)
        except queue.Empty:
            pass
        recs = []
        try:
            for _ in range(300):
                recs.append(logbus.ui_queue.get_nowait())
        except queue.Empty:
            pass
        if recs:
            self.pages["logs"].add(recs)
        self._poll_id = self.after(100, self._poll)

    def _on_close(self):
        try:
            self.after_cancel(self._poll_id)
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self, "overlays", None) is not None:
                self.overlays.close_all()
        except Exception:  # noqa: BLE001
            pass
        self.save_cfg()
        try:
            self._purge_cache({"compare", "mapillary", "webcams", "tmp", "clipboard"})
        except Exception:  # noqa: BLE001
            pass
        self.destroy()


def _lower_priority():
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    _lower_priority()
    # В оконной сборке stdout/stderr = None; tqdm и библиотеки падают с
    # "'NoneType' object has no attribute 'write'". Даём им пустой поток.
    if sys.stdout is None or sys.stderr is None:
        import os as _os

        _sink = open(_os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = _sink
        if sys.stderr is None:
            sys.stderr = _sink

    def _headless_models() -> bool:
        """GRASINT.exe --download-models [--log FILE] — скачать веса без окна."""
        if "--download-models" not in sys.argv:
            return False
        log_path = ""
        if "--log" in sys.argv:
            try:
                log_path = sys.argv[sys.argv.index("--log") + 1]
            except (IndexError, ValueError):
                log_path = ""

        def _log(msg) -> None:
            if not log_path:
                return
            try:
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(str(msg) + "\n")
            except OSError:
                pass

        try:
            from core.models_install import download_all
            from core.paths import MODELS_DIR  # noqa: F401  — создаёт каталоги
        except Exception as exc:  # noqa: BLE001
            _log("ERROR " + repr(exc))
            return True
        result = download_all(log=_log)
        _log("DONE " + repr(result))
        return True

    if _headless_models():
        sys.exit(0)

    try:
        # Один AppUserModelID на ярлык и процесс: Windows показывает значок
        # GRASINT в панели задач, а не значок pythonw.exe.
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("walnutou.GRASINT")
    except Exception:  # noqa: BLE001
        pass
    try:
        _win = App()
        _win.update()
        _win.deiconify()
        # Клавиатурный фокус: без него Ctrl+V уходит «в никуда», пока не
        # щёлкнешь по полю ввода.
        _win.after(250, _win.focus_force)
        _win.mainloop()
    except Exception:  # noqa: BLE001
        import traceback

        from core.paths import LOG_DIR

        (LOG_DIR / "crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        try:
            from tkinter import messagebox

            messagebox.showerror("GRASINT", "Программа не запустилась. Подробности в logs/crash.log\n\n"
                                 + traceback.format_exc()[-600:])
        except Exception:  # noqa: BLE001
            pass
        raise