#!/usr/bin/env python3
"""Запуск GRASINT: python run.py   (или двойной щелчок по run.py)
--console  запустить с окном консоли (для отладки)
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"


def main():
    win = os.name == "nt"
    py = VENV / ("Scripts/python.exe" if win else "bin/python")
    if not py.exists():
        print("Окружение не найдено. Сначала выполните:  python install.py")
        if win:
            input("Нажмите Enter…")
        return 1
    console = "--console" in sys.argv
    if win and not console:
        pyw = py.with_name("pythonw.exe")
        py = pyw if pyw.exists() else py
    kw = {}
    if win:
        # ниже обычного приоритета: остальные программы не тормозят; без чёрного окна
        flags = 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS
        if not console:
            flags |= 0x08000000  # CREATE_NO_WINDOW
        kw["creationflags"] = flags
    cmd = [str(py), str(ROOT / "app.py")]
    if console or not win:
        return subprocess.call(cmd, cwd=ROOT, **kw)
    subprocess.Popen(cmd, cwd=ROOT, **kw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
