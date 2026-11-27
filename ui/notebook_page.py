"""Вкладка «Граф связей»: фото → разделы анализа → результаты.

Граф собирается сам после каждого анализа: погода, местность, улица, дорога, EXIF,
распознанные надписи. В ветке погоды — страны, области и топ-3 города с температурой
над каждым городом. Узлы кликабельны: раздел открывает вкладку, город — карту.
"""
import json
import shutil
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from core import graph_analysis, graph_model, investigation, logbus, notebook_graph
from . import theme as T
from .theme import C, PAD

log = logbus.get("ui")



def _short(text, n=26):
    text = str(text or "")
    return text if len(text) <= n else text[:n - 1] + "…"


class NotebookPage(T.Page):
    scrolling = False

    def __init__(self, master, app):
        super().__init__(master, app)
        self._data = None
        self._nodes = []
        self._poi = {}
        self._tokens = []
        self._gen = 0
        self._zoom = 1.0
        self._thumbs = {}
        self._fonts = {}
        self._press = None
        self._moved = False
        self._resize_job = None
        self._zoom_job = None
        self._zoom_anim = None
        self._zoom_settle = None
        self._cam = None
        self._notes_open = False
        self._total = (1.0, 1.0)
        self._poll_job = None
        self._sig = None
        self._collapsed = set()
        self._active_path = None
        self._place_result = None
        self._place_for = None
        self._street_open = False
        self.paste_handler = self._paste_photo
        self._first = True
        self._fitted = False
        self._user_moved = False

        T.title(self.body, "Граф связей",
                sub="Фото → разделы анализа → результаты. Граф обновляется после каждого шага; "
                    "клик по разделу открывает вкладку, по городу — карту.")

        bar = T.card(self.body)
        bar.pack(fill="x", padx=PAD, pady=(0, 10))
        row = ctk.CTkFrame(bar, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=10)
        T.button(row, "Анализ", self._run_analysis, "primary", width=100).pack(side="right", padx=(6, 0))
        T.button(row, "Экспорт", self._export, "ghost", width=100).pack(side="right", padx=(6, 0))
        T.button(row, "Заметки", self._toggle_notes, "ghost", width=100).pack(side="right", padx=(6, 0))
        T.button(row, "Вписать", self._fit, "ghost", width=86).pack(side="right", padx=(6, 0))
        self.summary = T.muted(row, "Нет данных.", 12)
        self.summary.pack(side="left")

        self.tabs_bar = ctk.CTkFrame(self.body, fg_color="transparent", height=0)
        self.tabs_bar.pack(fill="x", padx=PAD, pady=(0, 8))

        gc = T.card(self.body)
        gc.pack(fill="both", expand=True, padx=PAD, pady=(0, 10))
        head = ctk.CTkFrame(gc, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(10, 2))
        T.label(head, "Связи", 14, weight="bold").pack(side="left")
        self.hint = T.muted(head, "колесо: вперёд — к курсору, назад — отдалить · тянуть — сдвиг · «Вписать» — весь граф · правый клик по вкладке — меню", 11)
        self.hint.pack(side="left", padx=12)
        T.button(head, "+", lambda: self._zoom_by(1.15), "ghost", width=34, height=26).pack(side="right")
        T.button(head, "−", lambda: self._zoom_by(1 / 1.15), "ghost", width=34, height=26).pack(
            side="right", padx=4)
        self.progress = T.muted(head, "", 11)
        self.progress.pack(side="right", padx=10)

        holder = ctk.CTkFrame(gc, fg_color="transparent")
        holder.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        holder.grid_rowconfigure(0, weight=1)
        holder.grid_columnconfigure(0, weight=1)
        self.graph = tk.Canvas(holder, bg=C["card2"], highlightthickness=0, bd=0)
        self.graph.grid(row=0, column=0, sticky="nsew")
        self.vsb = ctk.CTkScrollbar(holder, orientation="vertical", command=self.graph.yview,
                                    button_color=C["line"], button_hover_color=C["idle"])
        self.vsb.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        self.hsb = ctk.CTkScrollbar(holder, orientation="horizontal", command=self.graph.xview,
                                    button_color=C["line"], button_hover_color=C["idle"])
        self.hsb.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.graph.configure(yscrollcommand=self.vsb.set, xscrollcommand=self.hsb.set)

        self.graph.bind("<Button-1>", self._on_press)
        self.graph.bind("<B1-Motion>", self._on_drag)
        self.graph.bind("<ButtonRelease-1>", self._on_release)
        self.graph.bind("<MouseWheel>", self._on_wheel)
        self.graph.bind("<Button-4>", self._on_wheel)
        self.graph.bind("<Button-5>", self._on_wheel)
        self.graph.bind("<Configure>", self._on_graph_resize)

        self._notes_card = T.card(self.body)
        nr = ctk.CTkFrame(self._notes_card, fg_color="transparent")
        nr.pack(fill="x", padx=16, pady=(10, 0))
        T.label(nr, "Заметки", 13, weight="bold").pack(side="left")
        self.report = T.muted(nr, "", 11)
        self.report.pack(side="right")
        self.notes = T.textbox(self._notes_card, 96, mono=False)
        self.notes.pack(fill="x", padx=16, pady=(6, 10))

        self._refresh()
        self._poll_job = self.after(3000, self._tick)

    # ------------------------------------------------------------------ данные
    def _collect(self):
        pages = self.app.pages
        sess = dict(self.app.sess or {})
        pe = getattr(self.app, "photo_exif", None)
        auto = sess.get("auto") or {}
        weather = getattr(pages.get("weather"), "_result", None)
        describe = list(getattr(pages.get("describe"), "_rows", None) or [])
        street = list(getattr(pages.get("map"), "last_rows", None) or [])
        road = list(getattr(pages.get("road"), "rows", None) or [])
        terrain = getattr(pages.get("terrain"), "tr_verdict", None)
        if not weather:
            aw = auto.get("weather") or {}
            if aw.get("label") or aw.get("temp"):
                weather = {"weather": {"label": aw.get("label") or "погода не определена"},
                           "temperature": {}, "wind": {}, "season": {}, "daytime": {},
                           "from_auto": True}
        if not road:
            road = auto.get("road") or road
        if not terrain:
            terrain = auto.get("terrain") or terrain
        sun_text = ""
        if isinstance(auto.get("sun"), dict):
            sun_text = str(auto["sun"].get("note") or "")
        if not sun_text:
            sun_text = next((str(x) for x in (auto.get("skipped") or [])
                             if "SunCalc" in str(x) or "солн" in str(x).lower()), "")
        if not sun_text:
            _pl = (sess.get("clip") or {}).get("places") or []
            _st = [(p.get("sun") or {}).get("status") for p in _pl
                   if (p.get("sun") or {}).get("status")]
            if _st:
                sun_text = "солнце: " + ", ".join(f"{x} ×{_st.count(x)}" for x in dict.fromkeys(_st))
        states = list(getattr(pages.get("investigation"), "states", None) or [])
        clusters = investigation.consensus(states, get_gaz=self.app.get_gaz) if states else []
        if states:
            tokens = notebook_graph.pick_tokens(states)
        else:
            raw = ((sess.get("ocr") or {}).get("tokens") or [])
            tokens = [(t, [0]) for t in raw if notebook_graph.meaningful(t)][:8]
        combined = len(states) >= 2
        entries = [] if combined else self._entries(sess, weather, pe)
        return {"sess": sess, "weather": weather, "describe": describe, "street": street,
                "road": road, "terrain": terrain, "sun_text": sun_text,
                "states": states, "clusters": clusters,
                "tokens": tokens, "combined": combined, "entries": entries,
                "mapillary": sess.get("mapillary") or {},
                "webcams": sess.get("webcams") or {},
                "web_search": sess.get("web_search") or getattr(self.app, "ws_local", None) or {}}

    def _entries(self, sess, weather, pe):
        """Фото, для которых уже есть данные: у каждого свой независимый граф."""
        photos = getattr(self.app, "photo_graphs", {}) or {}
        items = sorted(photos.values(), key=lambda e: e.get("updated", 0), reverse=True)[:4]
        out = []
        for e in items:
            d = dict(e)
            if pe and pe.get("path") == d.get("path"):
                d.setdefault("exif", pe.get("data"))
            if sess.get("file") == d.get("path"):
                for key in ("point", "clip", "ocr", "exif"):
                    if sess.get(key):
                        d[key] = sess[key]
            out.append(d)
        if sess.get("file") and not any(d.get("path") == sess["file"] for d in out):
            out.insert(0, {"path": sess["file"], "name": sess.get("name"),
                           "point": sess.get("point"), "clip": sess.get("clip"),
                           "ocr": sess.get("ocr"), "exif": sess.get("exif")})
        if pe and pe.get("path") and not any(d.get("path") == pe["path"] for d in out):
            out.insert(0, {"path": pe["path"], "name": pe.get("name"), "exif": pe.get("data")})
        wpath = getattr(self.app.pages.get("weather"), "_run_path", None)
        if wpath and weather:
            for d in out:
                if d.get("path") == wpath:
                    d["weather"] = weather
        # один и тот же снимок мог попасть двумя путями — оставляем один
        uniq, seen = [], set()
        for d in out:
            h = d.get("hash")
            if not h and d.get("path"):
                try:
                    h = self.app.photo_digest(d["path"])
                except Exception:  # noqa: BLE001
                    h = None
            key = h or d.get("path")
            if key in seen:
                continue
            seen.add(key)
            uniq.append(d)
        return uniq

    def _sync_tabs(self, data):
        for w in self.tabs_bar.winfo_children():
            w.destroy()
        if data.get("combined"):
            T.button(self.tabs_bar, "Расследование", None, "primary", width=190).pack(side="left")
            return
        for e in data.get("entries") or []:
            path = e.get("path")
            label = _short(e.get("title") or e.get("name") or (Path(path).name if path else "фото"), 24)
            active = path == self._active_path
            btn = T.button(self.tabs_bar, label, lambda p=path: self._select_tab(p),
                           "primary" if active else "ghost", width=176)
            btn.pack(side="left", padx=(0, 6))
            btn.bind("<Button-3>", lambda ev, p=path: self._tab_menu(ev, p))

    def _tab_menu(self, event, path):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Переименовать", command=lambda: self._rename_tab(path))
        menu.add_command(label="Удалить", command=lambda: self._delete_tab(path))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _rename_tab(self, path):
        entry = (getattr(self.app, "photo_graphs", {}) or {}).get(path)
        if entry is None:
            return
        dlg = ctk.CTkInputDialog(text="Новое имя графа:", title="Переименовать граф")
        name = (dlg.get_input() or "").strip()
        if name:
            entry["title"] = name
            self._refresh()

    def _delete_tab(self, path):
        graphs = getattr(self.app, "photo_graphs", {}) or {}
        graphs.pop(path, None)
        if getattr(self.app, "photo_exif", None) and self.app.photo_exif.get("path") == path:
            self.app.photo_exif = None
        if self._place_for == path:
            self._place_result, self._place_for = None, None
        self._active_path = None
        self._refresh()

    def _paste_photo(self):
        from .photo_pick import clipboard_image

        path = clipboard_image(self.app)
        if not path:
            return
        entry = self.app.remember_photo(path)
        if entry:
            self._active_path = entry.get("path")
            self._place_result, self._place_for = None, None
            self._street_open = False
            self._user_moved = False
            self._cam = None
            self._refresh()

    def _select_tab(self, path):
        if path == self._active_path:
            return
        self._active_path = path
        self._user_moved = False
        self._cam = None
        self._street_open = False
        self.paste_handler = self._paste_photo
        if self._place_for != path:
            self._place_result = None
        self._refresh()

    def _run_analysis(self):
        data = self._data or self._collect()
        key = "combined" if data.get("combined") else self._active_path
        self.progress.configure(text="Анализирую граф…")
        threading.Thread(target=self._analysis_worker, args=(data, key), daemon=True,
                         name="graph-place").start()

    def _analysis_worker(self, data, key):
        try:
            gaz = self.app.gaz or self.app.get_gaz()
            if data.get("combined"):
                point, places = None, []
                for st in data["states"]:
                    pt = st.get("point") or {}
                    if point is None and pt.get("lat") is not None:
                        point = pt
                    places += (st.get("clip") or {}).get("places") or []
                describe = None
            else:
                entry = next((e for e in data.get("entries") or []
                              if e.get("path") == self._active_path), {})
                point = entry.get("point")
                places = (entry.get("clip") or {}).get("places") or []
                describe = data["describe"] if self._active_path == (data["sess"] or {}).get("file") else None
            res = graph_analysis.analyze(
                point=point, clip_places=places, describe_rows=describe,
                mapillary=data.get("mapillary"), street_rows=data.get("street"), gaz=gaz)
        except Exception as e:  # noqa: BLE001
            log.exception("анализ места")
            self._post(lambda e=e: self.progress.configure(text=f"Не удалось: {str(e)[:120]}"))
            return
        self._post(lambda: self._apply_analysis(res, key))

    def _apply_analysis(self, res, key):
        self._place_result = res
        self._place_for = key
        self._rebuild()
        text = graph_analysis.summary(res)
        self.progress.configure(text=("Место: " + text) if text else "Недостаточно данных для места")
        if text:
            self.app.toast("Предположительно: " + text)

    def _anchor(self, data):
        a = notebook_graph.anchor(data["states"], data["clusters"])
        if a:
            return a
        pt = (data["sess"] or {}).get("point") or {}
        if pt.get("lat") is not None:
            return float(pt["lat"]), float(pt["lon"]), notebook_graph.RADIUS
        return None

    def _signature(self, data):
        sess = data["sess"]
        return (
            sess.get("id"), (getattr(self.app, "photo_exif", None) or {}).get("path"),
            len(sess.get("steps") or []),
            repr(data["weather"]), len(data["describe"]), len(data["street"]), len(data["road"]),
            (data["terrain"] or {}).get("class"),
            tuple(t for t, _ in data["tokens"]),
            len(data["states"]), len(data["clusters"]),
            data.get("combined"), self._active_path,
            tuple((d.get("path"), repr(d.get("weather"))) for d in data.get("entries") or []),
        )

    def _refresh(self):
        data = self._collect()
        paths = [e.get("path") for e in data.get("entries") or []]
        if data.get("combined"):
            self._active_path = None
        elif self._active_path not in paths:
            self._active_path = paths[0] if paths else None
        self._sync_tabs(data)
        sig = self._signature(data)
        if sig == self._sig and self._data is not None:
            return
        self._sig = sig
        self._data = data
        # если человек уже зумил/двигал граф — не возвращаем его к фото при автообновлении
        if not self._user_moved:
            self._cam = None
        self._tokens = data["tokens"]
        self._gen += 1
        gen = self._gen
        anchor = self._anchor(data)
        keep = {t: r for t, r in self._poi.items() if t in dict(self._tokens)}
        self._poi = keep
        need = [t for t, _ in self._tokens if t not in self._poi]
        if need and anchor:
            for t in need:
                self._poi[t] = {"status": "loading"}
            threading.Thread(target=self._worker, args=(gen, need, anchor), daemon=True,
                             name="graph-poi").start()
        elif need and not anchor:
            for t in need:
                self._poi[t] = {"status": "nopoint"}
        self._rebuild(first=self._first)
        self._first = False

    def _worker(self, gen, tokens, anchor):
        lat, lon, radius = anchor
        try:
            found = notebook_graph.search_all(tokens, lat, lon, radius)
        except Exception as e:  # noqa: BLE001
            log.exception("поиск Overpass для графа")
            found = {t: {"status": "error", "token": t, "count": 0, "names": [],
                         "label": "", "reason": str(e)[:120]} for t in tokens}
        if gen != self._gen:
            return
        for t in tokens:
            self._poi[t] = found.get(t) or {"status": "error", "token": t, "count": 0,
                                            "names": [], "label": ""}
        self._post(lambda: self._rebuild(first=False))

    def _post(self, fn):
        try:
            self.app.events.put(("call", fn))
        except Exception:  # noqa: BLE001
            pass

    def _tick(self):
        self._poll_job = None
        try:
            if self.app.current == "notebook":
                data = self._collect()
                if self._signature(data) != self._sig:
                    self._refresh()
        except Exception:  # noqa: BLE001
            log.exception("автообновление графа")
        finally:
            self._poll_job = self.after(3000, self._tick)

    def _rebuild(self, first=False):
        data = self._data or self._collect()
        if data.get("combined"):
            root = graph_model.build_investigation(
                data["states"], data["clusters"], data["tokens"], self._poi,
                place_result=self._place_result if self._place_for == "combined" else None)
            shown = len(data["states"])
        else:
            entries = data.get("entries") or []
            entry = next((e for e in entries if e.get("path") == self._active_path),
                         entries[0] if entries else None)
            cur = (data["sess"] or {}).get("file")
            if entry is None:
                root = graph_model.build(
                    sess=data["sess"], weather=data["weather"],
                    places=((data["sess"].get("clip") or {}).get("places") or []),
                    tokens=data["tokens"], overpass=self._poi,
                    sun_text=data.get("sun_text") or "")
                shown = 1
            else:
                path = entry.get("path")
                pseudo = {"id": path, "name": entry.get("name") or (Path(path).name if path else "фото"),
                          "file": path, "exif": entry.get("exif"), "point": entry.get("point"),
                          "clip": entry.get("clip"), "ocr": entry.get("ocr")}
                is_cur = path == cur
                w = data["weather"] if is_cur and data["weather"] is not None else entry.get("weather")
                ocr = entry.get("ocr") or {}
                toks = data["tokens"] if is_cur else [
                    (t, [0]) for t in (ocr.get("tokens") or []) if notebook_graph.meaningful(t)][:4]
                root = graph_model.build(
                    sess=pseudo, weather=w,
                    describe_rows=data["describe"] if is_cur else None,
                    street_rows=data["street"] if is_cur else None,
                    road_rows=data["road"] if is_cur else None,
                    terrain_verdict=entry.get("terrain") or (data["terrain"] if is_cur else None),
                    places=(pseudo.get("clip") or {}).get("places") or [],
                    sun_text=(data.get("sun_text") or "") if is_cur else (entry.get("sun_text") or ""),
                    tokens=toks, overpass=self._poi if is_cur else {},
                    mapillary=data.get("mapillary") if is_cur else entry.get("mapillary"),
                    webcams=data.get("webcams") if is_cur else entry.get("webcams"),
                    web_search=data.get("web_search") if is_cur else entry.get("web_search"),
                    place_result=self._place_result if self._place_for == path else None,
                    street_open=self._street_open,
                    states=None, clusters=None)
                shown = max(1, len(entries))

        self._data_layout = graph_model.layout(root)
        self._nodes = self._data_layout["nodes"]
        if data.get("combined"):
            tab = "Расследование"
        else:
            tab = "—"
            for e in data.get("entries") or []:
                if e.get("path") == self._active_path:
                    tab = _short(e.get("name") or "фото", 20)
                    break
        self.summary.configure(
            text=f"Вкладка: {tab} · фото: {shown} · узлов: {len(self._nodes)} · "
                 f"надписей: {len(data['tokens'])} · погода: {'есть' if data['weather'] else 'нет'}")
        self._draw_graph()
        if not self._user_moved:
            self.after(80, self._center_root)

    def _center_root(self):
        if not self._data_layout:
            return
        root_x = self._data_layout["width"] / 2.0
        try:
            if not self._fitted and self.graph.winfo_width() > 50:
                self._zoom = self._fit_zoom()
                self._draw_graph()
                self._fitted = True
        except tk.TclError:
            pass
        self._cam = None
        self._draw_graph()
        total = self._total[0]
        try:
            view = self.graph.winfo_width() or 800
            self.graph.yview_moveto(0.0)
            if total > view:
                self.graph.xview_moveto(max(0.0, min(1.0, (root_x * self._zoom + 24 - view / 2) / total)))
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ масштаб
    def _on_graph_resize(self, _e=None):
        if self._resize_job is not None:
            try:
                self.after_cancel(self._resize_job)
            except Exception:  # noqa: BLE001
                pass
        self._resize_job = self.after(40, self._after_resize)

    def _after_resize(self):
        self._resize_job = None
        # При любом изменении размера снова вписываем весь граф: иначе после
        # ручного панорамирования правые узлы уезжают за край и «точек нет».
        self._user_moved = False
        self._fitted = False
        self._draw_graph()
        if self.graph.winfo_width() > 50:
            self._center_root()

    def _fit_zoom(self):
        if not self._data_layout:
            return 0.25
        vw = max(200, self.graph.winfo_width() or 800)
        vh = max(160, self.graph.winfo_height() or 600)
        w = max(1.0, self._data_layout["width"])
        h = max(1.0, self._data_layout["height"])
        return max(0.05, min(1.2, (vw - 60) / w, (vh - 60) / h))

    def _zoom_by(self, k):
        """Кнопки и колесо «назад»: отдаление/приближение вокруг центра графа."""
        if not self._data_layout:
            return
        self._cam = None
        self._zoom = min(2.5, max(self._fit_zoom(), self._zoom * k))
        self._user_moved = True
        if self._resize_job is not None:
            try:
                self.after_cancel(self._resize_job)
            except Exception:  # noqa: BLE001
                pass
            self._resize_job = None
        self._draw_graph()
        try:
            vw = self.graph.winfo_width() or 1
            vh = self.graph.winfo_height() or 1
            tw, th = self._total
            cw = self._data_layout["width"] * self._zoom
            ch = self._data_layout["height"] * self._zoom
            left = self._pad_x + max(0.0, (cw - vw) / 2)
            top = self._pad_y + max(0.0, (ch - vh) / 2)
            self.graph.xview_moveto(max(0.0, min(1.0, left / max(1.0, tw))))
            self.graph.yview_moveto(max(0.0, min(1.0, top / max(1.0, th))))
        except tk.TclError:
            pass

    def _fit(self):
        if not self._data_layout:
            return
        self._cam = None
        cw = max(320, self.graph.winfo_width() or 900)
        ch = max(240, self.graph.winfo_height() or 500)
        w = max(1.0, self._data_layout["width"])
        h = max(1.0, self._data_layout["height"])
        self._zoom = max(0.05, min(1.2, (cw - 60) / w, (ch - 60) / h))
        self._user_moved = True
        self._draw_graph()

    def _on_wheel(self, e):
        num = getattr(e, "num", 0)
        delta = getattr(e, "delta", 0)
        if num == 4 or delta > 0:
            self._queue_zoom((e.x, e.y), 1.12)
        elif num == 5 or delta < 0:
            # и приближение, и отдаление — вокруг курсора
            self._queue_zoom((e.x, e.y), 1 / 1.12)
        return "break"

    def _content_under(self, anchor):
        ex, ey = anchor
        ox = getattr(self, "_pad_x", 24)
        oy = getattr(self, "_pad_y", 24)
        return ((self.graph.canvasx(ex) - ox) / self._zoom,
                (self.graph.canvasy(ey) - oy) / self._zoom)

    def _queue_zoom(self, anchor, factor):
        """Плавный зум вокруг курсора: цель обновляется, кадры идут с easing."""
        if not self._data_layout:
            return
        anchor = anchor or (self.graph.winfo_width() / 2, self.graph.winfo_height() / 2)
        vw = max(1, self.graph.winfo_width())
        vh = max(1, self.graph.winfo_height())
        anchor = (min(max(0, anchor[0]), vw - 1), min(max(0, anchor[1]), vh - 1))
        if self._zoom_anim is not None:
            d = self._zoom_anim
            d["anchor"] = anchor
            d["gx"], d["gy"] = self._content_under(anchor)
            d["to"] = min(2.5, max(self._fit_zoom(), d["to"] * factor))
            return
        target = min(2.5, max(self._fit_zoom(), self._zoom * factor))
        if abs(target - self._zoom) < 1e-6:
            return
        gx, gy = self._content_under(anchor)
        self._zoom_anim = {"from": self._zoom, "to": target, "anchor": anchor,
                           "gx": gx, "gy": gy, "t": 0.0}
        self._user_moved = True
        if self._zoom_job is not None:
            try:
                self.after_cancel(self._zoom_job)
            except Exception:  # noqa: BLE001
                pass
        if self._zoom_settle is not None:
            try:
                self.after_cancel(self._zoom_settle)
            except Exception:  # noqa: BLE001
                pass
        self._zoom_settle = self.after(90, self._settle_zoom)
        self._zoom_job = self.after(16, self._zoom_tick)

    def _settle_zoom(self):
        self._zoom_settle = None
        if self._zoom_anim is None:
            self._draw_graph()

    def _scroll_anchor(self):
        try:
            tw, th = self._total
            self.graph.xview_moveto(max(0.0, min(1.0, getattr(self, "_scroll_x", 0) / max(1.0, tw))))
            self.graph.yview_moveto(max(0.0, min(1.0, getattr(self, "_scroll_y", 0) / max(1.0, th))))
        except tk.TclError:
            pass

    def _zoom_tick(self):
        self._zoom_job = None
        d = self._zoom_anim
        if not d:
            return
        d["t"] = min(1.0, d["t"] + 1 / 7.0)
        t = d["t"]
        ease = 1 - (1 - t) ** 3
        z = d["from"] + (d["to"] - d["from"]) * ease
        ex, ey = d["anchor"]
        self._zoom = z
        self._user_moved = True
        self._cam = (ex - d["gx"] * z, ey - d["gy"] * z)
        if self._resize_job is not None:
            try:
                self.after_cancel(self._resize_job)
            except Exception:  # noqa: BLE001
                pass
            self._resize_job = None
        self._draw_graph()
        self._scroll_anchor()
        if t < 1:
            self._zoom_job = self.after(16, self._zoom_tick)
        else:
            self._zoom_anim = None
            if self._zoom <= self._fit_zoom() + 1e-3:
                self._cam = None
                self._draw_graph()
                try:
                    self.graph.xview_moveto(0.0)
                    self.graph.yview_moveto(0.0)
                except tk.TclError:
                    pass
            if self._zoom_settle is not None:
                try:
                    self.after_cancel(self._zoom_settle)
                except Exception:  # noqa: BLE001
                    pass
            self._zoom_settle = self.after(70, self._settle_zoom)

    # ------------------------------------------------------------------ мышь
    def _on_press(self, e):
        self._press = (e.x, e.y)
        self._moved = False
        self.graph.scan_mark(e.x, e.y)
        self.graph.configure(cursor="fleur")

    def _on_drag(self, e):
        if self._press is None:
            return
        if abs(e.x - self._press[0]) + abs(e.y - self._press[1]) > 4:
            self._moved = True
        self.graph.scan_dragto(e.x, e.y, gain=1)

    def _on_release(self, e):
        moved, self._press = self._moved, None
        try:
            self.graph.configure(cursor="")
        except tk.TclError:
            pass
        if moved:
            self._user_moved = True
            return
        cx = self.graph.canvasx(e.x)
        cy = self.graph.canvasy(e.y)
        for item in reversed(self.graph.find_overlapping(cx - 2, cy - 2, cx + 2, cy + 2)):
            tags = self.graph.gettags(item)
            if any(t.startswith("open:") for t in tags):
                node = self._nodes[int(next(t for t in tags if t.startswith("open:")).split(":")[1])]
                if node.get("goto"):
                    self.app.goto(node["goto"])
                return
            for tag in tags:
                if tag.startswith("node:"):
                    node = self._nodes[int(tag.split(":")[1])]
                    if node.get("expandable"):
                        self._street_open = not self._street_open
                        self._user_moved = False
                        self._cam = None
                        self._rebuild()
                        return
                    if node.get("goto"):
                        self.app.goto(node["goto"])
                    elif node.get("url"):
                        T.open_url(node["url"])
                    return

    # ------------------------------------------------------------------ отрисовка
    def _thumb(self, path, w, h):
        if not path:
            return None
        w, h = max(8, int(w // 6 * 6)), max(8, int(h // 6 * 6))
        key = (path, w, h)
        if key in self._thumbs:
            return self._thumbs[key]
        try:
            im = Image.open(path)
            im = ImageOps.exif_transpose(im)
            im = ImageOps.fit(im.convert("RGB"), (w, h), Image.Resampling.LANCZOS)
            ph = ImageTk.PhotoImage(im)
        except Exception:  # noqa: BLE001
            ph = None
        self._thumbs[key] = ph
        return ph

    @staticmethod
    def _rrect(g, x0, y0, x1, y1, r, **kw):
        r = max(0.0, r)
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
               x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return g.create_polygon(pts, smooth=True, **kw)

    def _font(self, size, bold=False):
        key = (max(4, int(round(size))), bool(bold))
        if key not in self._fonts:
            self._fonts[key] = T.font(key[0], "bold" if key[1] else "normal")
        return self._fonts[key]

    def _wrap(self, text, width, size):
        chars = max(8, int(width / (size * 0.56)))
        words, lines, cur = str(text).split(), [], ""
        for word in words:
            if not cur:
                cur = word
            elif len(cur) + 1 + len(word) <= chars:
                cur += " " + word
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        return lines[:4]

    def _accent(self, node):
        if node.get("accent") == "ok":
            return C["ok"]
        if node.get("accent") == "warn":
            return C["warn"]
        return {"section": C["accent"], "country": C["ok"], "region": C["accent"],
                "city": C["warn"], "photo": C["accent"]}.get(node["kind"], C["line"])

    def _draw_graph(self):
        g = self.graph
        try:
            g.delete("all")
        except tk.TclError:
            return
        self._resize_job = None
        if not self._data_layout:
            return
        s = self._zoom
        cw = max(80, g.winfo_width() or 900)
        ch = max(120, g.winfo_height() or 500)
        pad = 24
        # текст плавно уменьшается при отдалении и упирается в максимум при приближении
        fs, fts = 9.0, 11.0

        content_w = self._data_layout["width"] * s
        content_h = self._data_layout["height"] * s
        if self._cam is None:
            ox = max(pad, (cw - content_w) / 2)
            oy = max(pad, (ch - content_h) / 2)
            self._scroll_x = self._scroll_y = 0
        else:
            cx, cy = self._cam
            # поля дают место для точки у края: содержимое можно сдвигать,
            # сохраняя точку под курсором, а не упираться в scrollregion
            mx = 2000 + max(0.0, -cx)
            my = 2000 + max(0.0, -cy)
            ox, oy = mx + cx, my + cy
            self._scroll_x, self._scroll_y = mx, my
        self._pad_x, self._pad_y = ox, oy

        def X(v):
            return v * s + ox

        def Y(v):
            return v * s + oy

        # точки в координатах графа: шаг постоянный в мировых координатах,
        # поэтому при зуме сетка плавно расходится/сходится и не скачет
        t = max(0.0, min(1.0, (2.5 - s) / 2.25))
        shade = int(0x22 + (0x3a - 0x22) * t)
        dot_fill = f"#{shade:02x}{shade:02x}{shade:02x}"
        dot_r = max(1.0, 1.3 * s)
        step_world = 30
        vw, vh = max(1, g.winfo_width()), max(1, g.winfo_height())
        vx0, vy0 = g.canvasx(0), g.canvasy(0)
        gx0 = int(((vx0 - ox) / s) // step_world) * step_world
        gy0 = int(((vy0 - oy) / s) // step_world) * step_world
        gx1 = (vx0 + vw - ox) / s
        gy1 = (vy0 + vh - oy) / s
        gx = gx0
        while gx <= gx1:
            px = X(gx)
            gy = gy0
            while gy <= gy1:
                py = Y(gy)
                g.create_rectangle(px - dot_r, py - dot_r, px + dot_r, py + dot_r,
                                   fill=dot_fill, outline="", tags=("grid",))
                gy += step_world
            gx += step_world

        edges = []

        def walk(node):
            for child in node["children"]:
                edges.append((node, child))
                walk(child)

        for tree in self._data_layout.get("trees") or [{"root": self._data_layout["root"]}]:
            walk(tree["root"])
        for parent, child in edges:
            g.create_line(X(parent["x"]), Y(parent["y"] + parent["h"]),
                          X(parent["x"]), Y((parent["y"] + parent["h"] + child["y"]) / 2),
                          X(child["x"]), Y((parent["y"] + parent["h"] + child["y"]) / 2),
                          X(child["x"]), Y(child["y"]),
                          smooth=True, fill=C["line"], width=max(1, int(1.2 * s)))

        for i, node in enumerate(self._nodes):
            tags = (f"node:{i}",)
            w, h = node["w"] * s, node["h"] * s
            x0, y0 = X(node["x"] - node["w"] / 2), Y(node["y"])
            x1, y1 = x0 + w, y0 + h
            accent = self._accent(node)
            kind = node["kind"]
            if kind == "photo":
                self._rrect(g, x0, y0, x1, y1, 12 * s, fill=C["card"], outline=accent,
                            width=max(1, int(2 * s)), tags=tags)
                img_h = h - 46 * s
                ph = self._thumb(node.get("image"), w - 12 * s, img_h - 8 * s)
                if ph is not None:
                    g.create_image(x0 + 6 * s, y0 + 6 * s, image=ph, anchor="nw", tags=tags)
                else:
                    g.create_text(x0 + w / 2, y0 + img_h / 2, text="нет фото", fill=C["idle"],
                                  font=self._font(fts), tags=tags)
                if w > 18 and h > 10:
                    chars = max(3, int((w - 14) / (fts * 0.58)))
                    g.create_text(x0 + 8 * s, y1 - 26 * s, anchor="w",
                                  text=_short(node["title"], chars),
                                  fill=C["text"], font=self._font(fts, True), tags=tags)
                if w > 22 and h > 24 and node["lines"]:
                    g.create_text(x0 + 8 * s, y1 - 11 * s, anchor="w",
                                  text=_short(" · ".join(node["lines"]), 30),
                                  fill=C["mute"], font=self._font(fs), tags=tags)
                continue
            self._rrect(g, x0, y0, x1, y1, 10 * s, fill=C["card"],
                        outline=accent if (node.get("accent") or kind in ("section", "country", "region", "city")) else C["line"],
                        width=max(1, int(2 * s if node.get("accent") == "ok" else 1 * s)), tags=tags)
            if kind in ("section", "country", "region", "city"):
                g.create_rectangle(x0 + 10 * s, y0 + 10 * s, x0 + 14 * s, y1 - 10 * s,
                                   fill=accent, outline="", tags=tags)
            tx = x0 + (18 if kind in ("section", "country", "region", "city") else 12) * s
            if w > 18 and h > 10:
                chars = max(3, int((w - 14) / (fts * 0.58)))
                g.create_text(tx, y0 + 13 * s, anchor="w",
                              text=_short(node["title"], chars),
                              fill=C["text"], font=self._font(fts, True), tags=tags)

            if w > 22 and h > 14 and node.get("badge"):
                bw = max(30 * s, (len(str(node["badge"])) * 7 + 14) * s)
                bc = C["ok"] if node.get("accent") == "ok" else C["card2"]
                self._rrect(g, x1 - bw - 8 * s, y0 + 7 * s, x1 - 8 * s, y0 + 25 * s, 9 * s,
                            fill=bc, outline="", tags=tags)
                g.create_text(x1 - bw / 2 - 8 * s, y0 + 16 * s, text=str(node["badge"]),
                              fill="#0b0d12" if node.get("accent") == "ok" else C["mute"],
                              font=self._font(fs, True), tags=tags)

            if w > 22 and h > 24:
                ly = y0 + 34 * s
                step = fs * 1.45
                for line in node["lines"]:
                    for part in self._wrap(line, (node["w"] - 24) * s, fs):
                        if ly > y1 - 5 * s:
                            break
                        g.create_text(tx, ly, anchor="w", text=part, fill=C["mute"],
                                      font=self._font(fs), tags=tags)
                        ly += step

            if kind == "section" and node.get("expandable"):
                chev = "▾" if node.get("open") else "▸"
                g.create_text(x1 - 11 * s, y1 - 13 * s, text=chev, fill=C["mute"],
                              font=self._font(fs, True), tags=tags)
                g.create_text(x1 - 27 * s, y1 - 13 * s, text="↗", fill=C["mute"],
                              font=self._font(fs), tags=(f"open:{i}",))
            elif kind == "section" and node.get("goto"):
                g.create_text(x1 - 12 * s, y1 - 13 * s, text="↗", fill=C["mute"],
                              font=self._font(fs), tags=(f"open:{i}",))

            if w > 22 and h > 14 and node.get("temp") and kind == "city":
                tw = max(58 * s, (len(node["temp"]) * 7 + 16) * s)
                self._rrect(g, x0 + w / 2 - tw / 2, y0 - 20 * s, x0 + w / 2 + tw / 2, y0 - 3 * s,
                            9 * s, fill=C["warn"], outline="", tags=tags)
                g.create_text(x0 + w / 2, y0 - 11 * s, text=node["temp"], fill="#221a05",
                              font=self._font(fs, True), tags=tags)

        width = max(self._data_layout["width"] * s + ox + pad, cw) + (self._scroll_x if self._cam is not None else 0)
        height = max(self._data_layout["height"] * s + oy + pad, ch) + (self._scroll_y if self._cam is not None else 0)
        self._total = (width, height)
        g.configure(scrollregion=(0, 0, width, height))

    # ------------------------------------------------------------------ заметки и отчёт
    def _toggle_notes(self):
        self._notes_open = not self._notes_open
        if self._notes_open:
            self._notes_card.pack(fill="x", padx=PAD, pady=(0, 10))
        else:
            self._notes_card.pack_forget()

    _EXPORT_SIZE = {"photo": (360, 250), "section": (300, 190), "country": (280, 165),
                    "region": (280, 160), "city": (280, 175), "token": (270, 150),
                    "poi": (260, 140), "note": (260, 140)}

    def _canvas_json(self, base_dir=None):
        """Граф в формате Obsidian Canvas: узлы, связи и само фото рядом с файлом."""
        nodes, index, edges = [], {}, []
        photo_dir = None
        if base_dir is not None:
            photo_dir = Path(base_dir) / "grasint_graph_files"
        for i, n in enumerate(self._nodes):
            nid = f"n{i}"
            index[id(n)] = nid
            w, h = self._EXPORT_SIZE.get(n["kind"], (280, 160))
            title = n.get("title") or ""
            lines = list(n.get("lines") or [])
            if n.get("badge"):
                lines.insert(0, str(n["badge"]))
            if n.get("temp"):
                lines.insert(0, str(n["temp"]))
            if n["kind"] == "photo" and n.get("image") and Path(n["image"]).is_file() and photo_dir:
                try:
                    photo_dir.mkdir(parents=True, exist_ok=True)
                    src = Path(n["image"])
                    dst = photo_dir / src.name
                    if not dst.is_file():
                        shutil.copy2(src, dst)
                    nodes.append({"id": nid, "type": "file",
                                  "file": f"{photo_dir.name}/{src.name}",
                                  "x": round(n["x"] - n["w"] / 2), "y": round(n["y"]),
                                  "width": w, "height": h})
                    continue
                except OSError:
                    pass
            text = ("# " + title + "\n\n" + "\n".join(str(x) for x in lines)).strip()
            h = max(h, 70 + 26 * len(lines))
            nodes.append({"id": nid, "type": "text", "text": text,
                          "x": round(n["x"] - n["w"] / 2), "y": round(n["y"]),
                          "width": w, "height": h})
        def walk(node):
            for c in node.get("children") or []:
                a, b = index.get(id(node)), index.get(id(c))
                if a and b:
                    edges.append({"id": f"e{len(edges)}", "fromNode": a, "fromSide": "bottom",
                                  "toNode": b, "toSide": "top"})
                walk(c)
        for tree in self._data_layout.get("trees") or [{"root": self._data_layout.get("root")}]:
            if tree.get("root"):
                walk(tree["root"])
        return {"nodes": nodes, "edges": edges}

    def _export(self):
        path = filedialog.asksaveasfilename(
            title="Экспорт графа", defaultextension=".canvas",
            filetypes=[("Obsidian Canvas", "*.canvas"), ("PNG (картинка)", "*.png"),
                       ("SVG (вектор)", "*.svg"), ("JSON", "*.json")],
            initialfile="grasint_graph.canvas")
        if not path:
            return
        if not self._data_layout or not self._data_layout.get("nodes"):
            self.app.toast("Нечего экспортировать")
            return
        suffix = Path(path).suffix.lower()
        try:
            if suffix in (".png", ".svg"):
                from core import graph_export
                graph_export.save(self._data_layout, path)
            else:
                data = self._canvas_json(Path(path).parent)
                if not data["nodes"]:
                    self.app.toast("Нечего экспортировать")
                    return
                Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.report.configure(text=path)
            self.app.toast("Граф экспортирован: " + Path(path).name)
        except Exception as e:  # noqa: BLE001
            log.exception("экспорт графа")
            self.app.toast(f"Не удалось экспортировать: {e}")

    def render(self):
        self._refresh()

    def destroy(self):
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except Exception:  # noqa: BLE001
                pass
        super().destroy()
