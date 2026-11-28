"""Установщик GRASINT для Linux (tkinter, без внешних зависимостей).

Запуск: python3 installer.py
Тихий режим: python3 installer.py --silent --dir ~/GRASINT [--skip-deps] [--venv /путь]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

APP = "GRASINT"
SRC = Path(__file__).resolve().parent
SKIP = {".git", ".venv", ".opencode", "__pycache__", "cache", "history", "logs",
        "reports", "dist", "build", ".ruff_cache"}
SKIP_FILES = {".grasint-version"}


def copy_app(dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    for item in SRC.iterdir():
        if item.name in SKIP or item.name in SKIP_FILES or item.suffix in (".zip",):
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(*SKIP, "*.pyc"))
        else:
            shutil.copy2(item, target)


def make_launcher(dest: Path, python: str):
    launcher = dest / "launcher"
    launcher.write_text(
        "#!/bin/sh\n"
        f"exec \"{python}\" \"{dest / 'app.py'}\" \"$@\"\n", encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


def make_shortcut(launcher: Path, dest: Path):
    apps = Path.home() / ".local" / "share" / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    icon = dest / "assets" / "grasint_icon.png"
    entry = (
        "[Desktop Entry]\nType=Application\nVersion=1.0\nName=GRASINT\n"
        "Comment=Определение места съёмки по фото\n"
        f"Exec={launcher}\nPath={dest}\n"
        f"Icon={icon if icon.is_file() else 'utilities-terminal'}\n"
        "Terminal=false\nCategories=Utility;\n")
    path = apps / "grasint.desktop"
    path.write_text(entry, encoding="utf-8")
    path.chmod(0o644)
    return path


def ensure_venv(dest: Path, log):
    venv = dest / ".venv"
    py = venv / "bin" / "python"
    if not py.exists():
        log("Создаю окружение…")
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    log("Ставлю зависимости (это долго, один раз)…")
    subprocess.run([str(py), "-m", "pip", "install", "--upgrade", "pip", "-q"], check=False)
    subprocess.run([str(py), "-m", "pip", "install", "-r", str(dest / "requirements.txt")], check=True)
    return str(py)


def install(dest: Path, *, skip_deps=False, venv=None, shortcut=True, log=print):
    dest = dest.expanduser().resolve()
    log(f"Копирую в {dest}")
    copy_app(dest)
    if venv:
        python = str(Path(venv).expanduser().resolve() / "bin" / "python")
        if not Path(python).is_file():
            raise SystemExit(f"Нет python в venv: {python}")
    elif skip_deps:
        python = sys.executable
    else:
        python = ensure_venv(dest, log)
    launcher = make_launcher(dest, python)
    if shortcut:
        try:
            log(f"Ярлык: {make_shortcut(launcher, dest)}")
        except Exception as e:  # noqa: BLE001
            log(f"Ярлык не создан: {e}")
    log("Готово. Запуск: " + str(launcher))
    return dest, launcher


def gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox

    root = tk.Tk()
    root.title("Установка GRASINT")
    root.geometry("620x360")
    root.configure(bg="#14171c")

    def L(text, size=11, color="#e8e8e8", **kw):
        return tk.Label(root, text=text, bg="#14171c", fg=color,
                        font=("Noto Sans", size), justify="left", anchor="w", **kw)

    L("GRASINT", 22, weight="bold").pack(anchor="w", padx=24, pady=(22, 2))
    L("Установка приложения на этот компьютер.", 11, "#9aa3ad").pack(anchor="w", padx=24)
    dest_var = tk.StringVar(value=str(Path.home() / "GRASINT"))
    row = tk.Frame(root, bg="#14171c"); row.pack(fill="x", padx=24, pady=(18, 6))
    tk.Entry(row, textvariable=dest_var, bg="#1d2229", fg="#e8e8e8",
             insertbackground="#e8e8e8", relief="flat").pack(side="left", fill="x", expand=True, ipady=7)
    tk.Button(row, text="Выбрать…", command=lambda: dest_var.set(
        filedialog.askdirectory(initialdir=Path.home()) or dest_var.get()),
              bg="#2a313a", fg="#e8e8e8", relief="flat").pack(side="left", padx=8)
    venv_var = tk.BooleanVar(value=True)
    tk.Checkbutton(root, text="Создать окружение и поставить зависимости", variable=venv_var,
                   bg="#14171c", fg="#e8e8e8", selectcolor="#1d2229",
                   activebackground="#14171c", activeforeground="#e8e8e8").pack(anchor="w", padx=24)
    status = L("", 10, "#9aa3ad"); status.pack(anchor="w", padx=24, pady=(12, 4))
    bar = tk.Text(root, height=7, bg="#0f1216", fg="#c9d1d9", relief="flat", font=("DejaVu Sans Mono", 9))
    bar.pack(fill="both", expand=True, padx=24, pady=(0, 12))

    def log(msg):
        bar.insert("end", str(msg) + "\n"); bar.see("end"); root.update_idletasks()

    def start():
        dest = Path(dest_var.get()).expanduser()
        if not dest:
            return
        status.configure(text="Устанавливаю…")
        threading.Thread(target=work, args=(dest, venv_var.get()), daemon=True).start()

    def work(dest, deps):
        try:
            _, launcher = install(dest, skip_deps=not deps, shortcut=True, log=lambda m: root.after(0, log, m))
            root.after(0, lambda: (status.configure(text="Готово"), 
                                   messagebox.showinfo("GRASINT", f"Установлено в {dest}\nЗапуск: {launcher}")))
        except Exception as e:  # noqa: BLE001
            root.after(0, lambda: (status.configure(text="Ошибка"),
                                   messagebox.showerror("GRASINT", str(e))))

    tk.Button(root, text="Установить", command=start, bg="#9DB07A", fg="#0b0d12",
              relief="flat", font=("Noto Sans", 12, "bold")).pack(anchor="w", padx=24, pady=(0, 18))
    root.mainloop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--silent", action="store_true")
    ap.add_argument("--dir", default=str(Path.home() / "GRASINT"))
    ap.add_argument("--skip-deps", action="store_true")
    ap.add_argument("--venv", default="")
    ap.add_argument("--no-shortcut", action="store_true")
    a = ap.parse_args()
    if not a.silent:
        return gui()
    install(Path(a.dir), skip_deps=a.skip_deps, venv=a.venv or None,
            shortcut=not a.no_shortcut)


if __name__ == "__main__":
    main()
