"""Runtime localization: Russian source strings -> English.

Widgets are created with Russian text throughout the code. Instead of
wrapping every call site, this module translates at the widget boundary
(``text``/``values``/``placeholder_text``) and at ``configure`` time, using
a dictionary generated from the code (``i18n_data.py``) plus dynamic
f-string rules. Set the language with :func:`set_lang` before building UI.
"""
from __future__ import annotations

import re

from .i18n_data import EN, PREFIXES, SUFFIXES, RULES

# Hand-picked corrections for short labels where machine translation is
# ambiguous or grammatically wrong.
OVERRIDES = {
    "Авто": "Auto",
    "Точка": "Point",
    "Граф": "Graph",
    "Погода": "Weather",
    "Дорога": "Road",
    "Местность": "Terrain",
    "Солнце и тень": "Sun & Shadow",
    "Солнце": "Sun",
    "Что на фото": "What's in the photo",
    "Расследование": "Investigation",
    "Отчёт": "Report",
    "Логи": "Logs",
    "Растения": "Plants",
    "Настройки": "Settings",
    "Инструменты": "Tools",
    "ПОИСК": "SEARCH",
    "СБОР": "COLLECT",
    "СИСТЕМА": "SYSTEM",
    "ОСНОВНОЕ": "GENERAL",
    "ПОИСК И МОДЕЛИ": "SEARCH AND MODELS",
    "ДАННЫЕ": "DATA",
    "СПРАВКА": "HELP",
    "Производительность": "Performance",
    "Цвет интерфейса": "Interface color",
    "Автоматизация поиска": "Search automation",
    "Скачать для работы": "Download for work",
    "Ключи API": "API keys",
    "Данные и приватность": "Data and privacy",
    "Файлы приложения": "Application files",
    "Инструкция": "Manual",
    "Примеры": "Examples",
    "Сохранить": "Save",
    "Запустить": "Launch",
    "Добавить": "Add",
    "Обновить": "Refresh",
    "Скачать": "Download",
    "Загрузить": "Load",
    "Ошибка": "Error",
    "Внимание": "Attention",
    "Да": "Yes",
    "Продолжить": "Continue",
    "Далее": "Next",
    "Справка": "Help",
    "Приватность": "Privacy",
    "Язык": "Language",
    "Язык интерфейса": "Interface language",
    "Русский": "Russian",
    "Английский": "English",
    "Загрузить HTML-файл…": "Load HTML file…",
    "Откройте Google Lens в браузере, сохраните страницу результатов (Ctrl+S) и загрузите .html — автоматический поиск отключён.":
        "Open Google Lens in your browser, save the results page (Ctrl+S) and load the .html — automatic search is disabled.",
    "Закрыть": "Close",
    "Отмена": "Cancel",
    "Копировать": "Copy",
    "Открыть": "Open",
    "Удалить": "Delete",
    "Очистить": "Clear",
    "Проверить": "Check",
    "Найти": "Find",
    "Выбрать": "Select",
    "Готово": "Done",
    "Нет": "No",
    "Что известно заранее  (по желанию, до нажатия «Искать»)": "What is known in advance (optional)",
    "С": "N",
    "Ю": "S",
    "В": "E",
    "З": "W",
}

_lang = "en"
_rules: list | None = None
_lower: dict | None = None
_installed = False


def set_lang(lang: str) -> None:
    global _lang
    _lang = "en" if str(lang).lower().startswith("en") else "ru"


def get_lang() -> str:
    return _lang


def _compile() -> list:
    global _rules, _lower
    if _rules is None:
        _rules = [(re.compile(rx), parts) for rx, parts in RULES]
    if _lower is None:
        _lower = {k.lower(): v for k, v in EN.items()}
        _lower.update({k.lower(): v for k, v in OVERRIDES.items()})
    return _rules


def _capitalize(src: str, dst: str) -> str:
    if src[:1].isupper() and dst[:1].islower():
        return dst[:1].upper() + dst[1:]
    return dst


def tr(text):
    """Translate one UI string. Non-strings and Russian mode pass through."""
    if _lang != "en" or not isinstance(text, str) or not text:
        return text
    override = OVERRIDES.get(text)
    if override is not None:
        return override
    hit = EN.get(text)
    if hit is not None:
        return _capitalize(text, hit)
    if text.isupper():
        _compile()
        up = _lower.get(text.lower()) if _lower else None
        if up:
            return up.upper()
    if not any("А" <= c <= "я" or "А" <= c <= "Я" or c in "Ёё" for c in text):
        return text
    for src, dst in PREFIXES:
        if text.startswith(src):
            return _capitalize(text, dst + text[len(src):])
    for src, dst in SUFFIXES:
        if text.endswith(src):
            return _capitalize(text, text[:-len(src)] + dst)
    for rx, parts in _compile():
        m = rx.match(text)
        if m:
            out = []
            for kind, value in parts:
                out.append(m.group(value) if kind == "grp" else value)
            return _capitalize(text, "".join(out))
    return text


def tr_block(text):
    """Translate a multi-line block line by line (results, reports)."""
    if _lang != "en" or not isinstance(text, str) or not text:
        return text
    return "\n".join(tr(line) for line in text.split("\n"))


def _tr_kwargs(kw: dict) -> None:
    for key in ("text", "placeholder_text", "title"):
        if isinstance(kw.get(key), str):
            kw[key] = tr(kw[key])
    values = kw.get("values")
    if isinstance(values, (list, tuple)):
        kw["values"] = [tr(v) if isinstance(v, str) else v for v in values]


def install() -> None:
    """Patch Tk/CustomTkinter widgets so Russian text is translated on use."""
    global _installed
    if _installed:
        return
    _installed = True

    import tkinter as tk
    from tkinter import messagebox

    import customtkinter as ctk

    def wrap_init(cls):
        original = cls.__init__

        def init(self, *args, **kwargs):
            _tr_kwargs(kwargs)
            original(self, *args, **kwargs)

        cls.__init__ = init

    def wrap_configure(cls):
        original = cls.configure

        def configure(self, *args, **kwargs):
            _tr_kwargs(kwargs)
            return original(self, *args, **kwargs)

        cls.configure = configure

    for cls in (
        ctk.CTkLabel, ctk.CTkButton, ctk.CTkCheckBox, ctk.CTkRadioButton,
        ctk.CTkOptionMenu, ctk.CTkComboBox, ctk.CTkEntry, ctk.CTkTextbox,
        ctk.CTkSwitch, ctk.CTkSegmentedButton, ctk.CTkProgressBar,
        ctk.CTkTabview,
    ):
        wrap_init(cls)
        wrap_configure(cls)

    add = ctk.CTkTabview.add
    ctk.CTkTabview.add = lambda self, *a, **k: add(self, *a, **_translated(k))

    for cls in (tk.Label, tk.Button, tk.Checkbutton, tk.Radiobutton, tk.Message):
        wrap_init(cls)
        wrap_configure(cls)

    for name in ("add_command", "add_cascade", "add_checkbutton", "add_radiobutton"):
        original = getattr(tk.Menu, name)

        def wrapper(self, *a, __original=original, **k):
            if isinstance(k.get("label"), str):
                k["label"] = tr(k["label"])
            return __original(self, *a, **k)

        setattr(tk.Menu, name, wrapper)

    original_title = tk.Wm.title

    def title(self, string=None):
        if isinstance(string, str):
            string = tr(string)
        return original_title(self, string)

    tk.Wm.title = title

    for name in ("showinfo", "showwarning", "showerror", "askyesno",
                 "askokcancel", "askquestion", "askretrycancel"):
        original = getattr(messagebox, name)

        def wrapper(*a, __original=original, **k):
            a = tuple(tr(x) if isinstance(x, str) else x for x in a)
            if isinstance(k.get("title"), str):
                k["title"] = tr(k["title"])
            return __original(*a, **k)

        setattr(messagebox, name, wrapper)


def _translated(kw: dict) -> dict:
    if isinstance(kw.get("text"), str):
        kw["text"] = tr(kw["text"])
    return kw
