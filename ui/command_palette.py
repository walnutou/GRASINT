"""Командная палитра Ctrl+K: инструменты и быстрые действия."""
from __future__ import annotations

import customtkinter as ctk

from . import icons, theme as T
from .theme import C


class CommandPalette(ctk.CTkToplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.overrideredirect(True)
        self.configure(fg_color=C["bg_deep"])
        self.attributes("-topmost", True)
        self.geometry("560x430")
        x = app.winfo_rootx() + max(0, (app.winfo_width() - 560) // 2)
        y = app.winfo_rooty() + max(0, (app.winfo_height() - 430) // 3)
        self.geometry(f"+{x}+{y}")

        wrap = ctk.CTkFrame(self, fg_color=C["surface"], corner_radius=12,
                            border_width=1, border_color=C["line"])
        wrap.pack(fill="both", expand=True, padx=1, pady=1)
        self.entry = ctk.CTkEntry(
            wrap, height=42, corner_radius=8, fg_color=C["input"],
            border_color=C["line"], text_color=C["text"],
            placeholder_text="Инструмент, действие, настройка…",
            font=T.font(14))
        self.entry.pack(fill="x", padx=12, pady=12)
        self.entry.bind("<KeyRelease>", lambda _e: self._filter())
        self.entry.bind("<Return>", lambda _e: self._run())
        self.entry.bind("<Down>", lambda _e: self._move(1))
        self.entry.bind("<Up>", lambda _e: self._move(-1))
        self.bind("<Escape>", lambda _e: self.destroy())

        self.list = ctk.CTkScrollableFrame(wrap, fg_color="transparent",
                                           scrollbar_button_color=C["line"])
        self.list.pack(fill="both", expand=True, padx=6, pady=(0, 10))

        self.items = [(key, name) for key, name in self._tools()]
        self.items += [
            ("_photo", "Открыть фото…"),
            ("_settings", "Настройки"),
            ("_profile", "Профиль"),
            ("_logs", "Логи"),
            ("_update", "Обновить статус"),
        ]
        self.shown: list[tuple[str, str]] = []
        self.idx = 0
        self._render("")
        self.entry.focus_set()
        self.bind("<FocusOut>", lambda _e: None)

    def _tools(self):
        import sys
        mod = sys.modules.get("app")
        return list(getattr(mod, "NAV", []) or [])

    def _render(self, query: str):
        for w in self.list.winfo_children():
            w.destroy()
        q = query.strip().lower()
        self.shown = [(k, n) for k, n in self.items if not q or q in n.lower() or q in k.lower()]
        self.idx = max(0, min(self.idx, len(self.shown) - 1))
        for i, (key, name) in enumerate(self.shown):
            active = i == self.idx
            row = ctk.CTkFrame(self.list, fg_color=C["surface2"] if active else "transparent",
                               corner_radius=8, height=40)
            row.pack(fill="x", pady=1)
            row.pack_propagate(False)
            icon_name = "search" if key.startswith("_") else "tools"
            for k, _n in self._tools():
                if k == key:
                    icon_name = {"analyze": "analyze", "map": "map", "notebook": "graph",
                                 "report": "report", "settings": "settings",
                                 "profile": "profile", "logs": "terminal",
                                 "admin": "key"}.get(key, "tools")
                    break
            img = icons.icon(icon_name, 18, C["accent"] if active else C["mute"])
            if img:
                ctk.CTkLabel(row, text="", image=img).pack(side="left", padx=(10, 8))
            lab = T.label(row, name, 13, C["text"] if active else C["mute"])
            lab.pack(side="left")
            for w in (row, lab):
                w.bind("<Button-1>", lambda _e, i=i: self._choose(i))
                w.bind("<Enter>", lambda _e, i=i: self._choose(i, run=False))

    def _filter(self):
        self.idx = 0
        self._render(self.entry.get())

    def _move(self, delta: int):
        if not self.shown:
            return
        self.idx = (self.idx + delta) % len(self.shown)
        self._render(self.entry.get())

    def _choose(self, i: int, run: bool = True):
        if i >= len(self.shown):
            return
        self.idx = i
        if run:
            self._run()

    def _run(self):
        if not self.shown:
            return
        key, _name = self.shown[self.idx]
        self.destroy()
        if key.startswith("_"):
            if key == "_photo":
                self.app.pick_file()
            elif key == "_settings":
                self.app.goto("settings")
            elif key == "_profile":
                self.app.goto("profile")
            elif key == "_logs":
                self.app.goto("logs")
            elif key == "_update":
                self.app.refresh_side_status()
            return
        self.app.goto(key)
