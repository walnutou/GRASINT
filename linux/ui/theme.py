"""Тема GRASINT: тёмный «Steam Blue» / Signal Desk.

Палитра, типографика и базовые компоненты. Страницы используют только
эти токены, поэтому смена темы меняет вид всего приложения.
"""
import os
import subprocess
import sys
import webbrowser

import customtkinter as ctk

from core import i18n

C = {
    # фоны — почти чёрный графит, «терминал», без синевы и яркости
    "bg": "#0A0C0F", "bg2": "#0D1014", "bg_deep": "#07090B",
    "side": "#0C0F13", "chrome": "#0C0F13",
    # поверхности
    "card": "#12161B", "card2": "#181E24",
    "surface": "#12161B", "surface2": "#181E24", "surface3": "#202830",
    "input": "#0A0D11",
    # границы
    "line": "#242B33", "line_soft": "#1A2026", "highlight": "#303942",
    # текст
    "text": "#D8DDE3", "mute": "#929BA5", "idle": "#68717B", "disabled": "#424A53",
    # акцент — приглушённый оливковый/фосфор, не неон
    "accent": "#9DB07A", "accent_h": "#B4C68F",
    "primary": "#4E5D3B", "primary_h": "#5D6E47",
    # статусы
    "ok": "#8FA36A", "warn": "#C9A45C", "bad": "#C97A72", "info": "#8FA6B8",
}
PAD = 24
FAMILY = "Segoe UI" if sys.platform == "win32" else "Noto Sans"
MONO = "Consolas" if sys.platform == "win32" else "Noto Sans Mono"

ACCENTS = {
    "olive":  {"accent": "#9DB07A", "accent_h": "#B4C68F", "primary": "#4E5D3B", "primary_h": "#5D6E47"},
    "steel":  {"accent": "#7FA3B8", "accent_h": "#9DBACD", "primary": "#35505F", "primary_h": "#45687A"},
    "amber":  {"accent": "#C9A45C", "accent_h": "#DDBB7A", "primary": "#5A4825", "primary_h": "#6E5930"},
    "copper": {"accent": "#C08A6A", "accent_h": "#D6A585", "primary": "#5A3A2A", "primary_h": "#6E4A37"},
    "mono":   {"accent": "#C9D1D9", "accent_h": "#E6EDF3", "primary": "#3A424B", "primary_h": "#4A545E"},
}


def apply_accent(name: str) -> str:
    """Сменить акцентную палитру (до создания виджетов)."""
    key = (name or "olive").lower()
    C.update(ACCENTS.get(key, ACCENTS["olive"]))
    return key

STATUS_STYLE = {
    "pending": ("○", C["idle"]), "running": ("◐", C["accent"]), "ok": ("●", C["ok"]),
    "warn": ("●", C["warn"]), "fail": ("●", C["bad"]), "skipped": ("–", C["idle"]), "action": ("◆", C["accent"]),
}


def font(size=13, weight="normal", mono=False):
    size = max(int(size), 10 if not mono else 10)
    kw = {"size": size, "weight": weight}
    fam = MONO if mono else FAMILY
    if fam:
        kw["family"] = fam
    return ctk.CTkFont(**kw)


def pct(p: float) -> str:
    return "<1%" if p * 100 < 1 else f"{p * 100:.0f}%"


def card(parent, **kw):
    kw.setdefault("fg_color", C["surface"])
    kw.setdefault("corner_radius", 4)
    kw.setdefault("border_width", 1)
    kw.setdefault("border_color", C["line"])
    return ctk.CTkFrame(parent, **kw)


def label(parent, text="", size=13, color=None, weight="normal", mono=False, **kw):
    kw.setdefault("anchor", "w")
    kw.setdefault("justify", "left")
    return ctk.CTkLabel(parent, text=text, font=font(size, weight, mono), text_color=color or C["text"], **kw)


def muted(parent, text="", size=12, **kw):
    return label(parent, text, size, C["mute"], **kw)


def dim(parent, text="", size=11, **kw):
    return label(parent, text, size, C["idle"], **kw)


def button(parent, text, command=None, kind="ghost", width=120, **kw):
    kw.setdefault("text_color_disabled", C["disabled"])
    styles = {
        "primary": dict(fg_color=C["primary"], hover_color=C["primary_h"], text_color="#E8ECEF",
                        border_width=0),
        "ghost": dict(fg_color="transparent", hover_color=C["surface2"], text_color=C["text"],
                      border_width=1, border_color=C["line"]),
        "quiet": dict(fg_color="transparent", hover_color=C["surface2"], text_color=C["mute"],
                      border_width=0),
        "danger": dict(fg_color="transparent", hover_color="#3E2220", text_color=C["bad"],
                       border_width=1, border_color="#6B3A36"),
    }
    kw.setdefault("height", 44 if kind == "primary" else 40)
    kw.setdefault("corner_radius", 3)
    kw.setdefault("font", font(13, "bold" if kind == "primary" else "normal"))
    return ctk.CTkButton(parent, text=text, command=command, width=width,
                         **styles[kind], **kw)


def entry(parent, width=140, **kw):
    kw.setdefault("height", 40)
    kw.setdefault("corner_radius", 3)
    kw.setdefault("border_width", 1)
    kw.setdefault("fg_color", C["input"])
    kw.setdefault("border_color", C["line"])
    kw.setdefault("text_color", C["text"])
    kw.setdefault("placeholder_text_color", C["idle"])
    kw.setdefault("font", font(13))
    return ctk.CTkEntry(parent, width=width, **kw)


def option_menu(parent, values, variable=None, command=None, width=160):
    return ctk.CTkOptionMenu(parent, values=values, variable=variable, command=command,
                             width=width, height=40, corner_radius=3,
                             fg_color=C["surface2"], button_color=C["surface2"],
                             button_hover_color=C["surface3"], dropdown_fg_color=C["surface2"],
                             dropdown_hover_color=C["surface3"], text_color=C["text"],
                             dropdown_text_color=C["text"], font=font(13), dropdown_font=font(13))


def slider(parent, from_, to, steps, command=None, width=200):
    return ctk.CTkSlider(parent, from_=from_, to=to, number_of_steps=steps, command=command,
                         width=width, button_color=C["accent"], button_hover_color=C["accent_h"],
                         progress_color=C["accent"], fg_color=C["line"])


class Segmented(ctk.CTkSegmentedButton):
    """SegmentedButton: выбранный сегмент — surface3, текст акцентный."""

    def _paint(self):
        for value, btn in getattr(self, "_buttons_dict", {}).items():
            btn.configure(text_color=C["accent"] if value == self._current_value else C["text"])

    def _select_button_by_value(self, value: str):
        super()._select_button_by_value(value)
        self._paint()

    def _unselect_button_by_value(self, value: str):
        super()._unselect_button_by_value(value)
        self._paint()


def segmented(parent, values=None, variable=None, command=None, **kw):
    # Принудительно: страницы часто передают selected_color=accent вместе с
    # text_color; получается акцентный текст на акцентной заливке — надпись
    # исчезает. Держим выбранный сегмент на тёмной поверхности.
    kw["selected_color"] = C["surface3"]
    kw["selected_hover_color"] = C["surface2"]
    kw["unselected_color"] = C["surface"]
    kw["unselected_hover_color"] = C["surface2"]
    kw["text_color"] = C["text"]
    w = Segmented(parent, values=values, variable=variable, command=command, **kw)
    w._paint()
    return w


def switch(parent, text, variable=None, command=None):
    return ctk.CTkSwitch(parent, text=text, variable=variable, command=command, font=font(13),
                         switch_width=48, switch_height=24, border_width=1,
                         border_color=C["line"], progress_color=C["accent"],
                         button_color=C["text"], button_hover_color="#FFFFFF",
                         fg_color=C["surface3"], text_color=C["text"])


def progress(parent, width=160, color=None):
    return ctk.CTkProgressBar(parent, width=width, height=4, corner_radius=2,
                              fg_color=C["line"], progress_color=color or C["accent"])


def textbox(parent, height=300, mono=True, **kw):
    return ctk.CTkTextbox(parent, height=height, corner_radius=4, border_width=1,
                          border_color=C["line"], fg_color=C["input"], text_color=C["text"],
                          font=font(12, mono=mono), wrap="word",
                          scrollbar_button_color=C["line"],
                          scrollbar_button_hover_color=C["idle"], **kw)


def set_text(tb, text):
    tb.configure(state="normal")
    tb.delete("1.0", "end")
    tb.insert("1.0", i18n.tr_block(text))
    tb.configure(state="disabled")


def title(parent, text, sub=""):
    f = ctk.CTkFrame(parent, fg_color="transparent")
    f.pack(fill="x", padx=PAD, pady=(24, 14))
    label(f, i18n.tr(text).upper(), 20, weight="bold", mono=True).pack(anchor="w")
    if sub:
        muted(f, sub, 13, wraplength=820).pack(anchor="w", pady=(4, 0))
    return f


def kv_rows(parent, rows, pad=18):
    box = ctk.CTkFrame(parent, fg_color="transparent")
    box.pack(fill="x", padx=pad, pady=14)
    box.grid_columnconfigure(1, weight=1)
    for i, (k, v) in enumerate(rows):
        muted(box, k, 12, width=170).grid(row=i, column=0, sticky="nw", pady=3)
        label(box, v, 13, wraplength=560).grid(row=i, column=1, sticky="nw", pady=3)
    return box


def open_path(path):
    path = str(path)
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def open_url(url):
    webbrowser.open(url)


class Page(ctk.CTkFrame):
    scrolling = True

    def __init__(self, master, app):
        super().__init__(master, fg_color=C["bg"])
        self.app = app
        if self.scrolling:
            self.sf = ctk.CTkScrollableFrame(self, fg_color="transparent",
                                             scrollbar_button_color=C["line"],
                                             scrollbar_button_hover_color=C["idle"])
            self.sf.pack(fill="both", expand=True)
            for name in ("_check_if_valid_scroll", "check_if_master_is_canvas"):
                if hasattr(self.sf, name):
                    setattr(self.sf, name, lambda *_: False)
            self.body = self.sf
        else:
            self.body = self
        self._rewrap_job = None
        self.bind("<Configure>", self._on_resize)

    def refresh_scroll(self):
        try:
            cv = self.sf._parent_canvas
            cv.update_idletasks()
            box = cv.bbox("all")
            if box:
                cv.configure(scrollregion=box)
                if (box[3] - box[1]) <= cv.winfo_height() + 2:
                    cv.yview_moveto(0)
        except Exception:  # noqa: BLE001
            pass

    def scroll_top(self):
        try:
            self.refresh_scroll()
            self.sf._parent_canvas.yview_moveto(0)
        except Exception:  # noqa: BLE001
            pass

    def _on_resize(self, _e=None):
        if self._rewrap_job is not None:
            self.after_cancel(self._rewrap_job)
        self._rewrap_job = self.after(150, self.rewrap)

    def rewrap(self):
        self._rewrap_job = None
        width = max(320, self.winfo_width() - 2 * PAD - 70)
        todo = [self.body]
        while todo:
            w = todo.pop()
            todo.extend(w.winfo_children())
            if isinstance(w, ctk.CTkLabel):
                try:
                    wl = int(w.cget("wraplength") or 0)
                except Exception:  # noqa: BLE001
                    continue
                if not hasattr(w, "_full_width"):
                    w._full_width = wl >= 700
                if w._full_width and width < wl:
                    w.configure(wraplength=width)

    def render(self):
        pass
