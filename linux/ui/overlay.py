"""Оверлеи: модальные карточки поверх основного окна (визуально как в Happ, но без прозрачности).

Как работает:
  * OverlayManager кладёт на окно программы рамку во всё окно (place) с непрозрачным фоном C["bg"];
    по центру — карточка оверлея. Это не отдельное окно ОС: в Hyprland и других тайловых менеджерах оно не
    уезжает на другой рабочий стол и само следует за окном при перемещении и изменении размера.
  * Стек: из оверлея можно открыть второй поверх первого. Старый прячется,
    при закрытии верхнего предыдущий возвращается.
"""
import customtkinter as ctk

from . import theme as T
from .theme import C


class OverlayManager:
    """Хост поверх окна. Один на приложение. Оверлей — обычная рамка внутри окна программы (не отдельное окно ОС)."""

    def __init__(self, app):
        self.app = app
        self.stack = []   # [(host, overlay)]

    @staticmethod
    def _cover(host):
        host.place(x=0, y=0, relwidth=1, relheight=1)
        host.tkraise()

    # ---- показ / закрытие ----
    def show(self, overlay_cls, **kwargs):
        host = ctk.CTkFrame(self.app, fg_color=C["bg"], corner_radius=0)
        self._cover(host)
        host.bind("<Escape>", lambda e: self.close_top())
        try:
            overlay = overlay_cls(host, self.app, self, **kwargs)
            overlay.pack(fill="both", expand=True)
        except Exception:
            try:
                host.destroy()
            except Exception:  # noqa: BLE001
                pass
            raise

        # спрятать предыдущий оверлей
        if self.stack:
            prev, _ = self.stack[-1]
            try:
                prev.place_forget()
            except Exception:  # noqa: BLE001
                pass
        self.stack.append((host, overlay))
        self._cover(host)
        try:
            overlay.focus_set()
        except Exception:  # noqa: BLE001
            pass
        return overlay

    def close_top(self):
        if not self.stack:
            return
        host, _overlay = self.stack.pop()
        try:
            host.destroy()
        except Exception:  # noqa: BLE001
            pass
        if self.stack:
            prev, ov = self.stack[-1]
            self._cover(prev)
            try:
                ov.focus_set()
            except Exception:  # noqa: BLE001
                pass

    def close_all(self):
        while self.stack:
            self.close_top()

    @property
    def active(self):
        return bool(self.stack)


class Overlay(ctk.CTkFrame):
    """Содержимое оверлея. Занимает всё окно, карточку рисует по центру.
    Наследники переопределяют build() и, при желании, build_footer()."""

    title = "Выберите"
    subtitle = ""
    card_width = 560
    card_height = 520

    def __init__(self, master, app, manager, **kwargs):
        # фон на всё окно
        super().__init__(master, fg_color=C["bg"], corner_radius=0)
        self.app = app
        self.manager = manager
        self.kwargs = kwargs
        self._closed = False

        # карточка по центру
        self.card = ctk.CTkFrame(self, fg_color=C["card"], corner_radius=2,
                                 border_width=1, border_color=C["line"],
                                 width=self.card_width, height=self.card_height)
        self.card.place(relx=0.5, rely=0.5, anchor="center")
        self.card.pack_propagate(False)

        # крестик — в правом верхнем углу карточки
        self.close_btn = T.button(self.card, "✕", self.close, "quiet", width=32, height=32)
        self.close_btn.place(relx=1.0, rely=0.0, x=-12, y=12, anchor="ne")

        # заголовок (правый отступ больше — чтобы текст не заезжал под крестик)
        head = ctk.CTkFrame(self.card, fg_color="transparent")
        head.pack(fill="x", padx=(20, 56), pady=(18, 6))
        T.label(head, self.title, 18, weight="bold").pack(anchor="w")
        if self.subtitle:
            T.muted(head, self.subtitle, 12, wraplength=self.card_width - 100,
                    justify="left").pack(anchor="w", pady=(2, 0))

        # контент
        self.content = ctk.CTkFrame(self.card, fg_color="transparent")
        self.content.pack(fill="both", expand=True, padx=20, pady=(4, 10))
        self.build()

        # футер
        self.footer = ctk.CTkFrame(self.card, fg_color="transparent")
        self.footer.pack(fill="x", padx=20, pady=(0, 18))
        self.build_footer()

        self.bind("<Escape>", lambda e: self.close())
        self.after(60, lambda: self.focus_set())

    # ---- для наследников ----
    def build(self):
        pass

    def build_footer(self):
        T.button(self.footer, "Отмена", self.close, "quiet", width=120).pack(side="right")

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.on_close()
        self.manager.close_top()

    def on_close(self):
        pass