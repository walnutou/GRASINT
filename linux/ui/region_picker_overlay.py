"""Оверлей выбора областей РФ + круга на карте.
Заменяет старый ui/region_picker.py (Toplevel).

Структура:
  * список областей с чекбоксами слева (с поиском),
  * «Круг на карте…» — открывает второй оверлей (MapAreaOverlay) поверх первого,
  * карта внутри MapAreaOverlay — на tkintermapview.
"""
import customtkinter as ctk

from core import regions
from . import theme as T
from .dropdown_overlay import ListPickerOverlay
from .overlay import Overlay
from .theme import C


class MapAreaOverlay(Overlay):
    """Второй оверлей: центр + радиус на карте. Возвращает area в callback."""
    title = "Круг на карте"
    subtitle = "Щёлкните по карте — это центр. Ползунок задаёт радиус."
    card_width = 900
    card_height = 700

    def __init__(self, master, app, manager, area=None, on_done=None, **kwargs):
        self.area = dict(area) if area else None
        self.on_done = on_done
        self.poly = None
        super().__init__(master, app, manager, **kwargs)

    def build(self):
        # карта
        import importlib.util
        if importlib.util.find_spec("tkintermapview") is None:
            T.muted(self.content, "Для карты установите tkintermapview (pip install tkintermapview).",
                    13, C["warn"]).pack(pady=40)
            self.map = None
            self._build_radius_row()
            return
        from .map_tiles import make_map

        self.map = make_map(self.content, width=840, height=460, corner_radius=2, bg_color=C["card2"])
        self.map.pack(fill="both", expand=True)
        self.map.set_position(61.5, 90.0)
        self.map.set_zoom(3)
        self.map.add_left_click_map_command(self._on_click)
        self._build_radius_row()
        if self.area:
            self.map.set_position(self.area["lat"], self.area["lon"])
        self._draw()

    def _build_radius_row(self):
        r = ctk.CTkFrame(self.content, fg_color="transparent")
        r.pack(fill="x", pady=(8, 0))
        self.lab = T.muted(r, "Центр не выбран", 12)
        self.lab.pack(side="left", padx=(0, 10))
        self.km = ctk.DoubleVar(value=(self.area or {}).get("km", 300))
        T.slider(r, 20, 3000, 149, lambda v: self._radius(v), 380).pack(side="left")
        self.km_lab = T.muted(r, "", 12)
        self.km_lab.pack(side="left", padx=10)
        self._update_km_label()

    def build_footer(self):
        T.button(self.footer, "Готово", self._ok, "primary", width=130).pack(side="right", padx=(8, 0))
        T.button(self.footer, "Без круга", self._none, "quiet", width=120).pack(side="right", padx=(8, 0))
        T.button(self.footer, "Отмена", self.close, "quiet", width=110).pack(side="right")

    def _on_click(self, coords):
        self.area = {"lat": float(coords[0]), "lon": float(coords[1]), "km": float(self.km.get())}
        self._draw()

    def _radius(self, v):
        km = round(float(v) / 20) * 20
        self.km.set(km)
        if self.area:
            self.area["km"] = float(km)
        self._update_km_label()
        self._draw()

    def _update_km_label(self):
        self.km_lab.configure(text=f"радиус {self.km.get():.0f} км")

    def _ok(self):
        if self.on_done:
            self.on_done(self.area)
        self.close()

    def _none(self):
        if self.on_done:
            self.on_done(None)
        self.close()


class RegionPickerOverlay(Overlay):
    """Основной оверлей: страна, области этой страны (чекбоксы) и «Круг на карте…».
    Города здесь не вводятся: город — это то, что программа ищет."""
    title = "Где искать"
    subtitle = ("Укажите страну, области или круг на карте — поиск пойдёт только там. "
                "Ничего не указано — по всему миру.")
    card_width = 620
    card_height = 720

    def __init__(self, master, app, manager, pre=None, on_apply=None, **kwargs):
        pre = pre or {}
        gaz = app.gaz
        self.country_var = ctk.StringVar(value=(gaz.countries.get(pre.get("country"), "Авто")
                                                if (gaz is not None and pre.get("country")) else "Авто"))
        self.city = pre.get("city") or ""            # поле города убрано из диалога, но уже заданный город не теряем
        self.area = dict(pre["area"]) if pre.get("area") else None
        self._saved = set(pre.get("regions") or [])
        self.vars = {}
        self.on_apply = on_apply
        self._list_iso = None
        super().__init__(master, app, manager, **kwargs)

    def _country_iso(self):
        typed, gaz = self.country_var.get().strip(), self.app.gaz
        if not typed or typed.lower() in ("авто", "auto") or gaz is None:
            return None
        return next((i for i, n in gaz.countries.items() if n.lower() == typed.lower() or i.lower() == typed.lower()), None)

    def _pick_country(self):
        gaz = self.app.gaz
        values = ["Авто"] + (sorted(gaz.countries.values()) if gaz is not None else [])

        def done(v):
            self.country_var.set(v)
            self.country_btn.configure(text=v)
            self._build_list()
            self._summary()
        self.manager.show(ListPickerOverlay, values=values, variable=self.country_var, command=done, title="Страна",
                          subtitle="«Авто» — нейросеть сама (области РФ). Выбранная страна жёстко ограничивает поиск. "
                                   "Начните набирать название — список перейдёт к нужной строке.")

    def build(self):
        top = ctk.CTkFrame(self.content, fg_color="transparent")
        top.pack(fill="x", pady=(0, 8))
        T.muted(top, "Страна", 11).pack(anchor="w")
        self.country_btn = T.button(top, self.country_var.get(), self._pick_country, width=300)
        self.country_btn.pack(anchor="w")
        self.search = ctk.StringVar()
        self.entry = ctk.CTkEntry(self.content, textvariable=self.search,
                                  placeholder_text="Поиск области: начните печатать и нажмите Enter",
                                  height=34, corner_radius=3, fg_color=C["card2"],
                                  border_color=C["line"], text_color=C["text"])
        self.entry.pack(fill="x", pady=(8, 4))
        self.entry.bind("<KeyRelease>", lambda _e: self._filter())
        self.entry.bind("<Return>", lambda _e: self._select_first())
        self.list_lbl = T.muted(self.content, "", 12)
        self.list_lbl.pack(anchor="w", pady=(0, 4))

        # список областей выбранной страны
        self.box = ctk.CTkScrollableFrame(self.content, fg_color=C["card2"], corner_radius=2,
                                          scrollbar_button_color=C["line"],
                                          scrollbar_button_hover_color=C["idle"])
        self.box.pack(fill="both", expand=True)
        self._build_list()

        # строка со «круг на карте» и «снять всё»
        r = ctk.CTkFrame(self.content, fg_color="transparent")
        r.pack(fill="x", pady=(10, 0))
        T.button(r, "Круг на карте…", self._map, "ghost", width=170).pack(side="left")
        T.button(r, "Снять всё", self._clear, "quiet", width=110).pack(side="left", padx=8)

        # строка-сводка
        self.sum = T.muted(self.content, "", 12, wraplength=self.card_width - 60, justify="left")
        self.sum.pack(anchor="w", pady=(8, 0))
        self._summary()

    def _build_list(self):
        """Области той страны, что выбрана (без страны — области РФ). При смене страны отметки прежней страны снимаются."""
        iso = self._country_iso() or "RU"
        if self._list_iso is None:
            keep = self._saved                    # первое открытие: отметки из прошлого раза
        elif iso == self._list_iso:
            keep = set(self._selected())          # страна та же — отметки сохраняем
        else:
            keep = set()                          # другая страна — коды прежней страны здесь не годятся
        for w in self.box.winfo_children():
            w.destroy()
        names = regions.names(self.app.gaz, iso)
        self.vars = {}
        self._rows = {}
        self._names = names
        for code, name in sorted(names.items(), key=lambda kv: kv[1]):
            var = ctk.BooleanVar(value=code in keep)
            self.vars[code] = var
            cb = ctk.CTkCheckBox(self.box, text=name, variable=var, command=self._summary, font=T.font(13),
                                 text_color=C["text"], fg_color=C["accent"], hover_color=C["accent_h"],
                                 border_color=C["line"], checkmark_color="#0b0d12")
            cb.pack(anchor="w", pady=2, padx=6)
            self._rows[code] = cb
        if not names:
            T.muted(self.box, "Для этой страны в справочнике нет делений на области.", 12).pack(pady=20)
        self._list_iso = iso
        self._filter()
        country = self.country_var.get()
        self.list_lbl.configure(text=("Области РФ" if iso == "RU" and self._country_iso() is None else f"Области: {country}")
                                + f" — {len(names)}")

    def build_footer(self):
        T.button(self.footer, "Применить", self._apply, "primary", width=140).pack(side="right", padx=(8, 0))
        T.button(self.footer, "Отмена", self.close, "quiet", width=110).pack(side="right")

    def _filter(self):
        """Показывает только области, в названии которых есть введённый текст."""
        q = (self.search.get() if hasattr(self, "search") else "").strip().lower()
        for code, w in getattr(self, "_rows", {}).items():
            name = self._names.get(code, "").lower()
            show = (not q) or (q in name)
            if show and not w.winfo_manager():
                w.pack(anchor="w", pady=2, padx=6)
            elif not show and w.winfo_manager():
                w.pack_forget()

    def _select_first(self):
        """Enter в поиске отмечает первую подходящую область."""
        q = self.search.get().strip().lower()
        if not q:
            return
        for code, name in sorted(getattr(self, "_names", {}).items(), key=lambda kv: kv[1]):
            if q in name.lower():
                self.vars[code].set(True)
                self._summary()
                return

    def _selected(self):
        return [c for c, v in self.vars.items() if v.get()]

    def _pre(self):
        return {"regions": self._selected(), "area": self.area, "city": self.city, "country": self._country_iso()}

    def _summary(self):
        self.sum.configure(text="Выбрано: " + regions.describe(self._pre(), self.app.gaz))

    def _clear(self):
        for v in self.vars.values():
            v.set(False)
        self.area = None
        self.city = ""
        self.country_var.set("Авто")
        self.country_btn.configure(text="Авто")
        self._build_list()
        self._summary()

    def _apply(self):
        if self.on_apply:
            self.on_apply(self._selected(), self.area, self.city, self._country_iso())
        self.close()

    def _map(self):
        def got(area):
            self.area = area
            self._summary()
        # открываем второй оверлей ПОВЕРХ этого — тест стека
        self.manager.show(MapAreaOverlay, area=self.area, on_done=got)
