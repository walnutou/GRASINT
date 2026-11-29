"""Окно внутри приложения: накрывает основное окно, как оверлей, и не создаёт отдельное окно ОС.

Отдельные окна (Toplevel) в Hyprland и других тайловых менеджерах уезжают на другой рабочий стол или встают рядом,
поэтому просмотрщик фото и измерение тени сделаны обычными рамками поверх окна программы.
Методы title/geometry/minsize оставлены пустыми, чтобы код, написанный под Toplevel, работал без изменений."""
import customtkinter as ctk

from .theme import C


class InWindow(ctk.CTkFrame):
    def __init__(self, master, **kw):
        root = master.winfo_toplevel() if master is not None else master
        super().__init__(root, fg_color=C["bg"], corner_radius=0, **kw)
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.tkraise()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(60, self._take_focus)

    def _take_focus(self):
        try:
            self.focus_set()
        except Exception:  # noqa: BLE001
            pass

    # совместимость с Toplevel
    def title(self, *_a, **_k):
        return ""

    def geometry(self, *_a, **_k):
        return ""

    def minsize(self, *_a, **_k):
        return None
