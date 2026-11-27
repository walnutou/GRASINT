"""Оверлей со списком и поиском — для стран, языков, типа здания.
Заменяет старый T.dropdown_picker."""
import tkinter as tk

import customtkinter as ctk

from . import theme as T
from .overlay import Overlay
from .theme import C


class DropdownOverlay(Overlay):
    title = "Выберите"
    subtitle = ""
    card_width = 560
    card_height = 620

    def __init__(self, master, app, manager, values=None, variable=None,
                 command=None, title=None, subtitle=None, **kwargs):
        self.values = list(values or [])
        self.variable = variable
        self.command = command
        self._filtered = list(self.values)
        self._selected = variable.get() if variable is not None else None
        if title:
            self.title = title
        if subtitle:
            self.subtitle = subtitle
        super().__init__(master, app, manager, **kwargs)

    def build(self):
        # поле поиска
        self.search = ctk.StringVar()
        entry = T.entry(self.content, 200, textvariable=self.search,
                        placeholder_text="Поиск…")
        entry.pack(fill="x", pady=(0, 8))
        entry.bind("<Return>", lambda e: self._pick_first())
        self.search.trace_add("write", lambda *_: self._rebuild())
        self._entry = entry

        # список с прокруткой
        self.box = ctk.CTkScrollableFrame(self.content, fg_color=C["card2"], corner_radius=2,
                                          scrollbar_button_color=C["line"],
                                          scrollbar_button_hover_color=C["idle"])
        self.box.pack(fill="both", expand=True)
        self._rebuild()
        self.after(120, entry.focus_set)

    def build_footer(self):
        T.button(self.footer, "Назад", self.close, "quiet", width=120).pack(side="right")

    def _rebuild(self):
        for w in self.box.winfo_children():
            w.destroy()
        t = self.search.get().strip().lower()
        self._filtered = [v for v in self.values if not t or t in v.lower()]
        if not self._filtered:
            T.muted(self.box, "Ничего не найдено", 12).pack(pady=20)
            return
        for v in self._filtered:
            active = (v == self._selected)
            btn = ctk.CTkButton(
                self.box, text=v, anchor="w", height=32, corner_radius=6,
                fg_color=C["accent"] if active else "transparent",
                hover_color=C["line"] if active else C["card"],
                text_color="#0b0d12" if active else C["text"],
                font=T.font(13, "bold" if active else "normal"),
                command=lambda x=v: self._pick(x))
            btn.pack(fill="x", pady=1)

    def _pick(self, value):
        if self.variable is not None:
            self.variable.set(value)
        if self.command is not None:
            try:
                self.command(value)
            except Exception:  # noqa: BLE001
                pass
        self.close()

    def _pick_first(self):
        if self._filtered:
            self._pick(self._filtered[0])


class ListPickerOverlay(Overlay):
    """Длинный список (страны) без поля поиска: один обычный список вместо сотни кнопок, поэтому открывается мгновенно.
    Колесо мыши и полоса прокрутки работают; набор первых букв («Ge») прыгает к нужной строке, Enter — выбрать."""
    title = "Выберите"
    subtitle = ""
    card_width = 560
    card_height = 620

    def __init__(self, master, app, manager, values=None, variable=None, command=None, title=None, subtitle=None, **kwargs):
        self.values = list(values or [])
        self.variable = variable
        self.command = command
        self._typed, self._typed_job = "", None
        if title:
            self.title = title
        if subtitle:
            self.subtitle = subtitle
        super().__init__(master, app, manager, **kwargs)

    def build(self):
        fr = ctk.CTkFrame(self.content, fg_color=C["card2"], corner_radius=2)
        fr.pack(fill="both", expand=True)
        sb = ctk.CTkScrollbar(fr, fg_color="transparent", button_color=C["line"], button_hover_color=C["idle"])
        sb.pack(side="right", fill="y", padx=(0, 4), pady=6)
        self.lb = tk.Listbox(fr, activestyle="none", exportselection=False, borderwidth=0, highlightthickness=0,
                             bg=C["card2"], fg=C["text"], selectbackground=C["accent"], selectforeground="#0b0d12",
                             font=T.font(13), yscrollcommand=sb.set)
        self.lb.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=6)
        sb.configure(command=self.lb.yview)
        self.lb.insert("end", *self.values)
        cur = self.variable.get() if self.variable is not None else None
        if cur in self.values:
            i = self.values.index(cur)
            self.lb.selection_set(i)
            self.lb.see(i)
        self.lb.bind("<ButtonRelease-1>", self._click)
        self.lb.bind("<Return>", lambda e: self._pick_active())
        self.lb.bind("<Key>", self._key)
        self.after(120, self.lb.focus_set)

    def build_footer(self):
        T.button(self.footer, "Назад", self.close, "quiet", width=120).pack(side="right")

    def _click(self, e):
        i = self.lb.nearest(e.y)
        if 0 <= i < len(self.values):
            self._pick(self.values[i])

    def _pick_active(self):
        sel = self.lb.curselection()
        if sel:
            self._pick(self.values[sel[0]])

    def _key(self, e):
        ch = e.char
        if not ch or not ch.isprintable() or ch == " " and not self._typed:
            return
        self._typed += ch.lower()
        if self._typed_job:
            self.after_cancel(self._typed_job)
        self._typed_job = self.after(900, lambda: setattr(self, "_typed", ""))
        for i, v in enumerate(self.values):
            if v.lower().startswith(self._typed):
                self.lb.selection_clear(0, "end")
                self.lb.selection_set(i)
                self.lb.activate(i)
                self.lb.see(i)
                break

    def _pick(self, value):
        if self.variable is not None:
            self.variable.set(value)
        if self.command is not None:
            try:
                self.command(value)
            except Exception:  # noqa: BLE001
                pass
        self.close()
