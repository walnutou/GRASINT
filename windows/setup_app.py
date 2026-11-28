"""GRASINT Setup: ставит портативную программу и делает ярлыки.

Собирается PyInstaller-ом в один файл: внутри лежит готовый GRASINT.exe,
поэтому пользователю не нужны ни Python, ни интернет для установки.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

APP = "GRASINT"
VERSION = "1.0.4"
README_TEXT = f"""GRASINT {VERSION} — Windows

УСТАНОВКА
Программа уже установлена. Запуск: GRASINT.exe с рабочего стола или из «Пуска».
Папка портативная: можно скопировать её целиком на другой диск или флешку.

ВЕСА МОДЕЛЕЙ (~7 ГБ)
Скачиваются в самой программе: Настройки → Download for work
(или автоматически при первом анализе).

3D-КАРТА
Уже внутри GRASINT.exe; интернет нужен только для подгрузки домов.

ОБНОВЛЕНИЕ
Скачайте новый GRASINT-Setup.exe и установите поверх: настройки и ключи
в %APPDATA%\\GRASINT не затрагиваются.

УДАЛЕНИЕ
Удалите папку с программой и ярлыки. Настройки — %APPDATA%\\GRASINT.
"""
BG = "#0f1117"
CARD = "#171a22"
TEXT = "#e5e7eb"
MUTED = "#9ca3af"
ACCENT = "#2563eb"


def payload() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / "payload" / "GRASINT.exe"


def default_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Programs" / APP


def desktop_dir() -> Path:
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Environment]::GetFolderPath('Desktop')"],
            capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
        if out:
            return Path(out)
    except Exception:  # noqa: BLE001
        pass
    return Path.home() / "Desktop"


def make_shortcut(lnk: Path, target: Path, workdir: Path) -> None:
    lnk.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$w=New-Object -ComObject WScript.Shell;"
        f"$s=$w.CreateShortcut('{lnk}');"
        f"$s.TargetPath='{target}';"
        f"$s.WorkingDirectory='{workdir}';"
        f"$s.IconLocation='{target},0';"
        "$s.Description='GRASINT — определение места съёмки';"
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps], check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class Setup(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"Установка GRASINT {VERSION}")
        self.configure(bg=BG)
        self.geometry("620x420")
        self.minsize(560, 400)
        try:
            self.iconbitmap(str(Path(getattr(sys, "_MEIPASS", ".")) / "grasint.ico"))
        except Exception:  # noqa: BLE001
            pass

        self.dest = tk.StringVar(value=str(default_dir()))
        self.short_desktop = tk.BooleanVar(value=True)
        self.short_menu = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="Программа установится в выбранную папку.")
        self._busy = False
        self._done = False

        wrap = tk.Frame(self, bg=CARD, padx=26, pady=22)
        wrap.pack(fill="both", expand=True, padx=18, pady=18)

        tk.Label(wrap, text=f"GRASINT {VERSION}", bg=CARD, fg=TEXT,
                 font=("Segoe UI", 22, "bold"), anchor="w").pack(fill="x")
        tk.Label(wrap, text="Готовое приложение со всеми библиотеками и 3D-картой. "
                            "Python и интернет для установки не нужны.",
                 bg=CARD, fg=MUTED, font=("Segoe UI", 10), anchor="w",
                 justify="left", wraplength=520).pack(fill="x", pady=(4, 16))

        tk.Label(wrap, text="Папка установки", bg=CARD, fg=MUTED,
                 font=("Segoe UI", 9), anchor="w").pack(fill="x")
        row = tk.Frame(wrap, bg=CARD)
        row.pack(fill="x", pady=(4, 14))
        entry = tk.Entry(row, textvariable=self.dest, bg="#0b0d12", fg=TEXT,
                         insertbackground=TEXT, relief="flat",
                         font=("Segoe UI", 10))
        entry.pack(side="left", fill="x", expand=True, ipady=7)
        tk.Button(row, text="Обзор…", command=self.pick_dir, bg="#232735",
                  fg=TEXT, relief="flat", padx=12, cursor="hand2").pack(side="left", padx=(8, 0))

        for var, text in ((self.short_desktop, "Ярлык на рабочем столе"),
                          (self.short_menu, "Ярлык в меню «Пуск»")):
            tk.Checkbutton(wrap, text=text, variable=var, bg=CARD, fg=TEXT,
                           activebackground=CARD, activeforeground=TEXT,
                           selectcolor="#0b0d12", anchor="w",
                           font=("Segoe UI", 10)).pack(fill="x")

        self.bar = ttk.Progressbar(wrap, mode="determinate", maximum=100)
        self.bar.pack(fill="x", pady=(16, 8))

        tk.Label(wrap, textvariable=self.status, bg=CARD, fg=MUTED,
                 font=("Segoe UI", 9), anchor="w").pack(fill="x")

        self.buttons = tk.Frame(wrap, bg=CARD)
        self.buttons.pack(fill="x", pady=(14, 0))
        self.install_btn = tk.Button(self.buttons, text="Установить", command=self.start,
                                     bg=ACCENT, fg="white", relief="flat",
                                     font=("Segoe UI", 10, "bold"), padx=22, pady=8,
                                     cursor="hand2")
        self.install_btn.pack(side="right")

        if not payload().is_file():
            self.status.set("Ошибка: внутри установщика нет GRASINT.exe.")
            self.install_btn.configure(state="disabled")

    def pick_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.dest.get() or str(Path.home()))
        if chosen:
            self.dest.set(chosen)

    def start(self) -> None:
        if self._busy:
            return
        dest = Path(self.dest.get().strip()).expanduser()
        if not dest:
            return
        self._busy = True
        self.install_btn.configure(state="disabled", text="Устанавливаю…")
        threading.Thread(target=self._install, args=(dest,), daemon=True).start()

    def _install(self, dest: Path) -> None:
        try:
            src = payload()
            total = src.stat().st_size
            dest.mkdir(parents=True, exist_ok=True)
            target = dest / "GRASINT.exe"
            tmp = dest / "GRASINT.exe.part"
            copied = 0
            with src.open("rb") as fin, tmp.open("wb") as fout:
                while True:
                    chunk = fin.read(1024 * 1024)
                    if not chunk:
                        break
                    fout.write(chunk)
                    copied += len(chunk)
                    pct = int(copied * 100 / total)
                    self.after(0, self._progress, pct)
            tmp.replace(target)

            (dest / "README-Windows.txt").write_text(README_TEXT, encoding="utf-8")

            if self.short_desktop.get():
                make_shortcut(desktop_dir() / f"{APP}.lnk", target, dest)
            if self.short_menu.get():
                appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
                make_shortcut(Path(appdata) / "Microsoft" / "Windows" / "Start Menu"
                              / "Programs" / f"{APP}.lnk", target, dest)
            self.after(0, self._finish, dest)
        except Exception as exc:  # noqa: BLE001
            self.after(0, self._fail, str(exc))

    def _progress(self, pct: int) -> None:
        self.bar["value"] = pct
        self.status.set(f"Копирую программу… {pct}%")

    def _finish(self, dest: Path) -> None:
        self._busy = False
        self._done = True
        self.bar["value"] = 100
        self.status.set("Готово. GRASINT установлен.")
        self.install_btn.destroy()
        run = tk.Button(self.buttons, text="Запустить GRASINT",
                        command=lambda: subprocess.Popen([str(dest / "GRASINT.exe")]),
                        bg=ACCENT, fg="white", relief="flat",
                        font=("Segoe UI", 10, "bold"), padx=18, pady=8,
                        cursor="hand2")
        run.pack(side="right")
        tk.Button(self.buttons, text="Открыть папку",
                  command=lambda: os.startfile(dest),  # noqa: S606
                  bg="#232735", fg=TEXT, relief="flat",
                  font=("Segoe UI", 10), padx=14, pady=8,
                  cursor="hand2").pack(side="right", padx=(0, 8))

    def _fail(self, text: str) -> None:
        self._busy = False
        self.status.set("Не удалось установить.")
        self.install_btn.configure(state="normal", text="Повторить")
        messagebox.showerror("GRASINT", "Установка не удалась:\n\n" + text[:600])


def main() -> None:
    silent = "--silent" in sys.argv
    if silent:
        dest = default_dir()
        if "--dir" in sys.argv:
            try:
                dest = Path(sys.argv[sys.argv.index("--dir") + 1]).expanduser()
            except (IndexError, ValueError):
                pass
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / "GRASINT.exe"
        shutil.copy2(payload(), target)
        make_shortcut(desktop_dir() / f"{APP}.lnk", target, dest)
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        make_shortcut(Path(appdata) / "Microsoft" / "Windows" / "Start Menu"
                      / "Programs" / f"{APP}.lnk", target, dest)
        return
    Setup().mainloop()


if __name__ == "__main__":
    main()
