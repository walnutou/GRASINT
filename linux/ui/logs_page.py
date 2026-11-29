"""Страница «Логи»: подробный журнал работы (то же самое пишется в logs/grasint.log)."""
import time

import customtkinter as ctk

from core.paths import LOG_DIR
from . import theme as T
from .theme import C, PAD

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
FILTERS = {"Все": 10, "Инфо": 20, "Важные": 30, "Ошибки": 40}
TAG_COLOR = {"DEBUG": C["idle"], "INFO": C["text"], "WARNING": C["warn"], "ERROR": C["bad"], "CRITICAL": C["bad"]}


class LogsPage(T.Page):
    scrolling = False

    def __init__(self, master, app):
        super().__init__(master, app)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=PAD, pady=(26, 10))
        T.label(head, "Логи", 24, weight="bold").pack(side="left")
        self.count = T.muted(head, "", 12)
        self.count.pack(side="left", padx=12, pady=(8, 0))
        tools = ctk.CTkFrame(self, fg_color="transparent")
        tools.pack(fill="x", padx=PAD, pady=(0, 10))
        self.flt = T.segmented(tools, values=list(FILTERS), command=lambda _: self._rebuild(),
                                          fg_color=C["card2"], selected_color=C["accent"],
                                          selected_hover_color=C["accent_h"], unselected_color=C["card2"],
                                          unselected_hover_color=C["line"], text_color=C["text"],
                                          font=T.font(13), height=32)
        self.flt.set("Все")
        self.flt.pack(side="left")
        self.src = T.option_menu(tools, ["Все подсистемы"], None, width=180,
                                 command=lambda _v: self._rebuild())
        self.src.set("Все подсистемы")
        self.src.pack(side="left", padx=8)
        T.button(tools, "Очистить", self._clear, "quiet", width=90).pack(side="right")
        T.button(tools, "Исходящие", self._show_netlog, "ghost", width=110).pack(side="right", padx=8)
        T.button(tools, "Папка логов", lambda: T.open_path(LOG_DIR), "ghost", width=110).pack(side="right", padx=8)
        T.button(tools, "Копировать", self._copy, "ghost", width=110).pack(side="right")
        self.tb = T.textbox(self, 100)
        self.tb.pack(fill="both", expand=True, padx=PAD, pady=(0, 24))
        for lvl, col in TAG_COLOR.items():
            self.tb.tag_config(lvl, foreground=col)
        self.tb.configure(state="disabled")
        self.records = []
        self._net_view = False

    @staticmethod
    def _fmt(rec):
        ts, lvl, src, msg = rec
        t = time.strftime("%H:%M:%S", time.localtime(ts)) + f".{int(ts * 1000) % 1000:03d}"
        return f"{t}  {lvl[:4]:<4}  {src:<9} {msg}\n"

    def _min(self):
        return FILTERS[self.flt.get()]

    def _keep(self, rec):
        if LEVELS.get(rec[1], 20) < self._min():
            return False
        want = self.src.get()
        return want in ("", "Все подсистемы", None) or rec[2] == want

    def _refresh_sources(self):
        names = sorted({r[2] for r in self.records})
        cur = self.src.get()
        self.src.configure(values=["Все подсистемы"] + names)
        if cur not in names and cur != "Все подсистемы":
            self.src.set("Все подсистемы")

    def add(self, recs):
        self.records.extend(recs)
        if len(self.records) > 5000:
            self.records = self.records[-4000:]
            self._refresh_sources()
            return self._rebuild()
        if self._net_view:
            return
        self.tb.configure(state="normal")
        for r in recs:
            if self._keep(r):
                self.tb.insert("end", self._fmt(r), r[1])
        self.tb.configure(state="disabled")
        self.tb.see("end")
        self.count.configure(text=f"{len(self.records)} записей")
        if recs:
            self._refresh_sources()

    def _rebuild(self):
        self._net_view = False
        self.tb.configure(state="normal")
        self.tb.delete("1.0", "end")
        for r in self.records:
            if self._keep(r):
                self.tb.insert("end", self._fmt(r), r[1])
        self.tb.configure(state="disabled")
        self.tb.see("end")
        self.count.configure(text=f"{len(self.records)} записей")

    def _clear(self):
        self.records = []
        self._rebuild()

    def clear_all(self):
        """Очистка при замене фото / по кнопке в настройках: вкладка и очередь пустые."""
        self._clear()

    def _copy(self):
        self.app.copy(self.tb.get("1.0", "end"))

    def _show_netlog(self):
        """Показать журнал исходящих запросов: что, куда, когда и с каким кодом."""
        from core import netlog
        rows = netlog.recent(300)
        st = netlog.stats()
        self._net_view = True
        self.tb.configure(state="normal")
        self.tb.delete("1.0", "end")
        head = (f"Исходящие запросы: {st['total']} · ошибок {st['errors']} · {st['file']}\n"
                + ("топ хостов: " + ", ".join(f"{h} ({n})" for h, n in st["hosts"]) + "\n"
                   if st["hosts"] else "запросов пока нет\n"))
        self.tb.insert("end", head)
        for r in rows:
            t = time.strftime("%H:%M:%S", time.localtime(float(r.get("t") or 0)))
            status = str(r.get("status") or "")
            bad = bool(r.get("error")) or status.startswith(("4", "5"))
            line = (f"{t}  {str(r.get('method') or 'GET'):<5} {r.get('host') or '?'}"
                    f"{r.get('path') or '/'}  → {status or '—'}  {r.get('ms') or 0:.0f} мс"
                    + (f"  ! {r['error']}" if r.get("error") else "") + "\n")
            self.tb.insert("end", line, "WARNING" if bad else "INFO")
        self.tb.configure(state="disabled")
        self.tb.see("end")
        self.count.configure(text=f"{len(rows)} запросов")
