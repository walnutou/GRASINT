"""Хаб инструментов: карточки вместо плоского списка вкладок."""
from __future__ import annotations

import customtkinter as ctk

from . import icons, theme as T
from .theme import C, PAD

GROUPS = [
    ("Найти место", [
        ("analyze", "Анализ", "Фото → EXIF → гипотезы GeoCLIP", "camera", "фото", "2 токена"),
        ("auto", "Авто", "Пакет фото и переписка → 1–2 области", "camera", "фото", "10 токенов"),
        ("describe", "Что на фото", "Признаки зданий и окружения → кварталы OSM", "describe", "фото", "3 токена"),
        ("map", "Улица", "Карта, Street View, Mapillary, OCR и камеры", "map", "точка", "2 токена"),
    ]),
    ("Проверить", [
        ("sun", "Солнце и тень", "SunCalc: время, азимут, совпадение", "sun", "фото", "1 токен"),
        ("weather", "Погода", "Погода, температура, ветер, сезон", "cloud", "фото", "2 токена"),
        ("road", "Дорога / ЖД", "Дороги, развязки, рельсы, станции", "road", "точка", "2 токена"),
        ("terrain", "Местность", "Спутник, вода, берег, горы, растения", "terrain", "фото", "2 токена"),
    ]),
    ("Собрать", [
        ("investigation", "Расследование", "5–20 фото → общие кластеры и надписи", "investigation", "фото", "3 токена"),
        ("notebook", "Граф связей", "Все результаты на одном холсте", "graph", "фото", "6 токенов"),
        ("exif", "EXIF", "Все теги, GPS и ссылки на карты", "exif", "фото", "бесплатно"),
        ("report", "Отчёт", "Собрать HTML / KML / CSV", "report", "результат", "бесплатно"),
    ]),
    ("Система", [
        ("logs", "Логи", "Журнал работы и исходящие запросы", "terminal", "", "бесплатно"),
        ("admin", "Owner", "Ключи и лицензии", "key", "", "owner"),
        ("settings", "Настройки", "Режим, модели, ключи, приватность", "settings", "", "бесплатно"),
    ]),
]


class ToolsPage(T.Page):
    def render(self):
        self._build()

    def _build(self):
        for w in self.body.winfo_children():
            w.destroy()
        T.title(self.body, "Инструменты",
                "Все приборы GRASINT. Выберите, что сделать с текущим фото или точкой.")
        hidden = self.app._nav_hidden() if hasattr(self.app, "_nav_hidden") else set()
        for group, items in GROUPS:
            head = ctk.CTkFrame(self.body, fg_color="transparent")
            head.pack(fill="x", padx=PAD, pady=(18, 8))
            T.label(head, group, 17, weight="bold").pack(side="left")
            T.dim(head, f"{len(items)}", 11, mono=True).pack(side="left", padx=(8, 0))
            grid = ctk.CTkFrame(self.body, fg_color="transparent")
            grid.pack(fill="x", padx=PAD)
            for i in range(3):
                grid.grid_columnconfigure(i, weight=1, uniform="tool")
            for idx, (key, name, desc, icon_name, need, cost) in enumerate(items):
                self._card(grid, idx // 3, idx % 3, key, name, desc, icon_name,
                           need, cost, key in hidden)

    def _card(self, parent, r, c, key, name, desc, icon_name, need, cost, disabled=False):
        card = T.card(parent)
        card.grid(row=r, column=c, sticky="nsew", padx=(0 if c == 0 else 8, 0),
                  pady=(0 if r == 0 else 8, 0))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=16, pady=14)
        top = ctk.CTkFrame(inner, fg_color="transparent")
        top.pack(fill="x")
        tile = ctk.CTkFrame(top, fg_color=C["surface2"], corner_radius=10, width=44, height=44)
        tile.pack(side="left")
        tile.pack_propagate(False)
        img = icons.icon(icon_name, 24, C["accent"] if not disabled else C["idle"])
        if img:
            ctk.CTkLabel(tile, text="", image=img).pack(expand=True)
        title_box = ctk.CTkFrame(top, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True, padx=(12, 0))
        T.label(title_box, name, 15, C["text"], weight="bold").pack(anchor="w")
        T.dim(title_box, desc, 11, wraplength=250, justify="left").pack(anchor="w", pady=(3, 0))

        badges = ctk.CTkFrame(inner, fg_color="transparent")
        badges.pack(fill="x", pady=(12, 10))
        for text, color in ((need, C["mute"]), (cost, C["accent"])):
            if text:
                T.label(badges, text, 9, color, fg_color=C["surface2"], corner_radius=6).pack(
                    side="left", padx=(0, 6), ipadx=6, ipady=2)

        btn = T.button(inner, "Открыть", None if disabled else (lambda k=key: self.app.goto(k)),
                       "ghost", width=110, height=34)
        btn.pack(anchor="w")
        if disabled:
            btn.configure(state="disabled")
            T.dim(inner, "недоступно в текущем режиме", 9).pack(anchor="w", pady=(4, 0))
