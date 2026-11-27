"""Строка «Город» рядом с выбором радиуса: город от нейросети или тот, что вписал человек (по-английски).
Вписанный город переносит точку поиска в его центр (App.set_city).
Один и тот же виджет стоит на всех страницах, где выбирается радиус; показ включается в Настройках."""
import customtkinter as ctk

from core import pipeline
from . import inputs
from . import theme as T
from .dropdown_overlay import DropdownOverlay
from .theme import C


class CityChip(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent", width=0, height=0)
        self.app = app
        self.inner = ctk.CTkFrame(self, fg_color="transparent", width=0, height=0)
        r1 = ctk.CTkFrame(self.inner, fg_color="transparent")
        r1.pack(anchor="w")
        T.muted(r1, "Город:", 12).pack(side="left", padx=(0, 6))
        self.var = ctk.StringVar()
        self.entry = T.entry(r1, 230, textvariable=self.var, placeholder_text="по-английски, напр. Madrid")
        inputs.name(self.entry, max_len=40)
        self.entry.pack(side="left")
        self.entry.bind("<Return>", self._commit)
        self.entry.bind("<FocusOut>", self._commit)
        self.src = T.muted(r1, "", 11)
        self.src.pack(side="left", padx=(8, 0))
        self.reset_btn = T.button(r1, "сбросить", self._reset, "quiet", width=70, height=24)
        # страна: нейросеть сначала выбирает страну, затем области и города внутри неё — здесь страну можно задать самому
        r2 = ctk.CTkFrame(self.inner, fg_color="transparent")
        r2.pack(anchor="w", pady=(6, 0))
        T.muted(r2, "Страна:", 12).pack(side="left", padx=(0, 6))
        self.cvar = ctk.StringVar(value="Авто")
        self.cbox = T.button(r2, "Авто", self._pick_country, "ghost", width=230, height=32)
        self.cbox.pack(side="left")
        self.csrc = T.muted(r2, "", 11)
        self.csrc.pack(side="left", padx=(8, 0))
        self._names = None
        self.update_chip()

    def _pick_country(self):
        """Страна из списка с поиском (как в Analysis), а не длинное меню на весь экран."""
        gaz = self.app.gaz
        if gaz is None:
            return self.app.toast("Справочник стран ещё загружается")
        names = ["Авто"] + sorted(gaz.countries.values())

        def done(v):
            self.cvar.set(v)
            self.cbox.configure(text=v)
            self._commit_country()
        self.app.show_overlay(DropdownOverlay, values=names, variable=self.cvar, command=done, title="Страна",
                              subtitle="Начните вводить название (по-английски). «Авто» — страну выбирает нейросеть.")

    def _typed_iso(self):
        """(iso или None, ошибка?) по тексту в списке «Страна»."""
        gaz = self.app.gaz
        typed = self.cvar.get().strip()
        if gaz is None or not typed or typed.lower() in ("авто", "auto"):
            return None, False
        iso = next((i for i, n in gaz.countries.items() if n.lower() == typed.lower() or i.lower() == typed.lower()), None)
        return iso, iso is None

    def _commit_country(self):
        st, gaz = self.app.sess, self.app.gaz
        if gaz is None:
            return
        iso, bad = self._typed_iso()
        if bad:
            self.csrc.configure(text=f"«{self.cvar.get().strip()}» не найдена — выберите из списка (по-английски)",
                                text_color=C["bad"])
            return
        if not st:                                      # фото ещё нет: страна запоминается, а с городом — ставится точка
            self.app.set_pre(country=iso)
            if self.var.get().strip():
                self.app.start_place(self.var.get(), iso)
            else:
                self.update_chip(force=True)
            return
        h = st.get("hints") or {}
        if iso == (h.get("country") or None):
            return
        self.app.set_hints(h.get("side", "any"), h.get("script", "auto"), iso)

    def _commit(self, _event=None):
        if self.app.sess:
            self.app.set_city(self.var.get())
        elif self.var.get().strip():                    # фото нет: город + страна задают место сами
            iso, bad = self._typed_iso()
            self.app.start_place(self.var.get(), None if bad else iso)

    def _reset(self):
        self.var.set("")
        self._commit()
        self.update_chip(force=True)  # поле могло остаться в фокусе — подставляем город нейросети принудительно

    def _focused(self):
        try:
            return self.entry.focus_get() is getattr(self.entry, "_entry", None)
        except Exception:  # noqa: BLE001
            return False

    def update_chip(self, force=False):
        """Перерисовка по текущему состоянию: вызывается из render() страницы."""
        show = bool(self.app.cfg.get("show_city", True))
        if not show:
            if self.inner.winfo_manager():
                self.inner.pack_forget()
            return
        if not self.inner.winfo_manager():
            self.inner.pack(anchor="w")
        st = self.app.sess
        text, src = pipeline.city_info(st)
        self.entry.configure(state="normal")
        if st and (force or not self._focused()):   # пока человек печатает — его текст не затираем
            self.var.set(text)
        if not st:
            self.src.configure(text="фото нет — впишите город и нажмите Enter: поиск пойдёт вокруг него", text_color=C["idle"])
        elif src == "manual":
            self.src.configure(text="вы указали · поиск идёт здесь", text_color=C["accent"])
        elif src == "clip":
            self.src.configure(text="от нейросети", text_color=C["mute"])
        else:
            self.src.configure(text="нейросеть города не назвала — впишите сами", text_color=C["warn"])
        gaz = self.app.gaz
        iso = ((st or {}).get("hints") or {}).get("country") if st else self.app.pre.get("country")
        self.cbox.configure(state="normal" if gaz is not None else "disabled")
        self.cvar.set(gaz.countries.get(iso, "Авто") if (gaz is not None and iso) else "Авто")
        self.cbox.configure(text=self.cvar.get())
        self.csrc.configure(text="вы указали · города берутся только из неё" if iso else
                            "авто: нейросеть выбирает страну сама", text_color=C["accent"] if iso else C["mute"])
        if st and src == "manual":
            if not self.reset_btn.winfo_manager():
                self.reset_btn.pack(side="left", padx=(4, 0))
        elif self.reset_btn.winfo_manager():
            self.reset_btn.pack_forget()
