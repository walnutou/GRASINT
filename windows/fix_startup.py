# -*- coding: utf-8 -*-
"""Fixes a GRASINT install where the window never appears on Windows.

The official Linux archive + customtkinter 6.x keeps the window withdrawn:
app.py calls withdraw() before the first map, and CTk 6 does not deiconify in
mainloop(). This script patches app.py in an existing installation (no other
changes) and creates launcher.bat if it is missing.

Usage:
    python fix_startup.py                 # %USERPROFILE%\\GRASINT
    python fix_startup.py D:\\Apps\\GRASINT
"""
import sys
from pathlib import Path

MARK = "_win = App()"
OLD = "        App().mainloop()\n"
NEW = ("        _win = App()\n"
       "        _win.update()\n"
       "        _win.deiconify()\n"
       "        _win.mainloop()\n")


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "GRASINT"
    app = root / "app.py"
    if not app.is_file():
        raise SystemExit(f"Не найден {app} — укажите папку установки: "
                         f"python fix_startup.py C:\\путь\\GRASINT")
    text = app.read_text(encoding="utf-8")
    if MARK in text:
        print("Патч уже применён, app.py не менялся.")
    else:
        if OLD not in text:
            raise SystemExit("В app.py не найден ожидаемый фрагмент — "
                             "похоже, это другая версия. Скачайте свежий "
                             "GRASINT-*-windows.zip.")
        app.write_text(text.replace(OLD, NEW, 1), encoding="utf-8")
        print("app.py пропатчен: окно будет показываться на Windows.")

    req = root / "requirements.txt"
    if req.is_file():
        r = req.read_text(encoding="utf-8")
        if "customtkinter>=5.2,<7" in r:
            req.write_text(r.replace("customtkinter>=5.2,<7", "customtkinter==6.0.0", 1),
                           encoding="utf-8")
            print("requirements.txt: customtkinter закреплён на 6.0.0.")

    venv_py = root / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        bat = root / "launcher.bat"
        bat.write_text("@echo off\r\n"
                       f'"{venv_py.with_name("pythonw.exe")}" "{app}" %*\r\n',
                       encoding="ascii")
        print(f"Лаунчер: {bat}")
        print(f"Запуск:   {bat}")
    else:
        print("Внимание: .venv не найден — сначала выполните install.py.")


if __name__ == "__main__":
    main()
