"""Отчёт: экспорт текущего результата и графа."""
from __future__ import annotations

import customtkinter as ctk

from core.paths import REPORTS_DIR
from . import icons, theme as T
from .theme import C, PAD


class ReportPage(T.Page):
    def render(self):
        self._build()

    def _build(self):
        for w in self.body.winfo_children():
            w.destroy()
        T.title(self.body, "Отчёт",
                "Экспорт текущего анализа и графа связей. Файлы сохраняются в папку reports.")

        card = T.card(self.body)
        card.pack(fill="x", padx=PAD, pady=(0, 12))
        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(16, 4))
        img = icons.icon("report", 24, C["accent"])
        if img:
            ctk.CTkLabel(head, text="", image=img).pack(side="left", padx=(0, 10))
        T.label(head, "Текущий результат", 16, weight="bold").pack(side="left")
        T.muted(card, "HTML — карточка с фото и выводами, KML — точка для карт, CSV — таблица.",
                12).pack(anchor="w", padx=18)
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(12, 18))
        T.button(row, "Экспорт HTML", lambda: self.app.export_one("html"),
                 "primary", width=160).pack(side="left")
        T.button(row, "KML", lambda: self.app.export_one("kml"), "ghost", width=100).pack(side="left", padx=8)
        T.button(row, "CSV", lambda: self.app.export_one("csv"), "ghost", width=100).pack(side="left")
        T.button(row, "Папка отчётов", lambda: T.open_path(REPORTS_DIR),
                 "quiet", width=150).pack(side="right")

        card2 = T.card(self.body)
        card2.pack(fill="x", padx=PAD, pady=(0, 12))
        head2 = ctk.CTkFrame(card2, fg_color="transparent")
        head2.pack(fill="x", padx=18, pady=(16, 4))
        img2 = icons.icon("graph", 24, C["accent"])
        if img2:
            ctk.CTkLabel(head2, text="", image=img2).pack(side="left", padx=(0, 10))
        T.label(head2, "Граф связей", 16, weight="bold").pack(side="left")
        T.muted(card2, "Экспорт графа в Obsidian Canvas, PNG, SVG или JSON — на вкладке графа.",
                12).pack(anchor="w", padx=18)
        T.button(card2, "Открыть граф", lambda: self.app.goto("notebook"),
                 "ghost", width=150).pack(anchor="w", padx=18, pady=(12, 18))
