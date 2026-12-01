#!/usr/bin/env python3
"""GRASINT Windows installer with the original browser UI (no console).

The app sources are embedded next to this script (appsrc/ when frozen with
PyInstaller). The UI is the same four-step page as the GRASINT installer.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import installer as core
from installer_page import WEB_HTML

HTML = WEB_HTML
if os.environ.get("GRASINT_TEST_NOMODELS") == "1":
    HTML = HTML.replace(
        "models:document.getElementById('swModels').classList.contains('on')",
        "models:false")
if os.environ.get("GRASINT_TEST_NO3D") == "1":
    HTML = HTML.replace(
        "three_d:document.getElementById('sw3d').classList.contains('on')",
        "three_d:false")

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
SRC = HERE / "appsrc"
if not (SRC / "app.py").is_file():
    SRC = Path(__file__).resolve().parent

CREATE_NO_WINDOW = 0x08000000
DEFAULT_DIR = str(Path.home() / "GRASINT")


def _payload() -> Path | None:
    """Готовый GRASINT.exe внутри установщика (режим без Python и venv)."""
    p = HERE / "payload" / "GRASINT.exe"
    return p if p.is_file() else None


# В режиме готового exe страница говорит правду: venv/PyTorch не ставятся.
if _payload() is not None:
    for _old, _new in (
        ('b1:"• Создастся окружение, поставятся библиотеки и ярлык в меню."',
         'b1:"• Программа уже собрана: Python и библиотеки внутри."'),
        ('b1:"• A virtual environment, libraries and a menu shortcut are created."',
         'b1:"• The app is already built: Python and libraries are inside."'),
        ('o1t:"Окружение и зависимости"', 'o1t:"Готовая программа"'),
        ('o1s:"venv, PyTorch CPU, библиотеки — один раз"',
         'o1s:"Python и библиотеки уже внутри"'),
        ('o1t:"Environment and dependencies"', 'o1t:"Ready application"'),
        ('o1s:"venv, PyTorch CPU, libraries — one time"',
         'o1s:"Python and libraries are inside"'),
        ('o4t:"3D-карта (~100 МБ)"', 'o4t:"3D-карта"'),
        ('o4s:"Streets GL: солнце и тени"', 'o4s:"Уже внутри программы"'),
        ('o4t:"3D map (~100 MB)"', 'o4t:"3D map"'),
        ('o4s:"Streets GL: sun and shadows"', 'o4s:"Already inside the app"'),
        ('o2s:"9 компонентов, ~7 ГБ, только отсутствующие"',
         'o2s:"Скачиваются в программе, ~7 ГБ"'),
        ('o2s:"9 components, ~7 GB, missing ones only"',
         'o2s:"Downloaded inside the app, ~7 GB"'),
        ('folder_d:"Куда ставить, ставить ли окружение и веса."',
         'folder_d:"Куда поставить программу."'),
        ('folder_d:"Where to install, plus environment and weights."',
         'folder_d:"Where to install the app."'),
    ):
        HTML = HTML.replace(_old, _new)


def _saved_dir() -> Path:
    f = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "GRASINT" / "installer_dir"
    try:
        p = Path(f.read_text(encoding="utf-8").strip())
        if p.is_dir():
            return p
    except Exception:
        pass
    return Path(DEFAULT_DIR)


def _remember_dir(path: Path):
    try:
        f = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "GRASINT" / "installer_dir"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(str(path), encoding="utf-8")
    except Exception:
        pass


def _installed(path: Path) -> bool:
    return (path / "app.py").is_file() and \
        (path / ".venv" / "Scripts" / "pythonw.exe").is_file()


def config_path() -> Path:
    root = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    return root / "GRASINT" / "config.json"


def save_options(values: dict):
    path = config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:
        cfg = {}
    for k, v in values.items():
        if v:
            cfg[k] = v
    try:
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.log: list[str] = []
        self.progress = 0
        self.running = False
        self.done = False
        self.error = ""
        self.dest = Path(DEFAULT_DIR)
        self.launcher: Path | None = None
        self.pythonw: Path | None = None

    def add(self, msg):
        with self.lock:
            for line in str(msg).splitlines() or [""]:
                self.log.append(line)
                if line.startswith("2/5"):
                    self.progress = max(self.progress, 30)
                elif line.startswith("3/5"):
                    self.progress = max(self.progress, 50)
                elif line.startswith("4/5"):
                    self.progress = max(self.progress, 66)
                elif line.startswith("5/5"):
                    self.progress = max(self.progress, 74)
                m = re.match(r"\[(\d+)/(\d+)\]", line.strip())
                if m:
                    self.progress = max(
                        self.progress,
                        88 + int(10 * int(m.group(1)) / max(1, int(m.group(2)))))
            del self.log[:-500]

    def step(self, p, msg):
        with self.lock:
            self.progress = max(self.progress, int(p))
        if msg:
            self.add(msg)

    def snapshot(self):
        with self.lock:
            return {"log": list(self.log[-400:]), "progress": self.progress,
                    "running": self.running, "done": self.done}


ST = State()


def pick_directory(initial: str) -> str:
    ps = ("Add-Type -AssemblyName System.Windows.Forms;"
          "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
          f"$d.SelectedPath='{initial}';"
          "if($d.ShowDialog() -eq 'OK'){[Console]::Write($d.SelectedPath)}")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                           capture_output=True, text=True, timeout=600,
                           creationflags=CREATE_NO_WINDOW)
        return r.stdout.strip()
    except Exception:
        return ""


def run_install(dest: Path, shortcuts: bool, models: bool, three_d: bool):
    ST.dest = dest
    try:
        import shutil

        import parts_install as parts

        parts.install(dest, repo=core.DEFAULT_REPO, three_d=three_d,
                      progress=ST.step, log=ST.add)
        launcher = Path(getattr(sys, "_MEIPASS", HERE)) / "GRASINT.exe"
        if launcher.is_file() and launcher.resolve() != (dest / "GRASINT.exe").resolve():
            shutil.copy2(launcher, dest / "GRASINT.exe")
        (dest / "README-Windows.txt").write_text(core.PORTABLE_README, encoding="utf-8")
        core.register_uninstall(dest)
        if shortcuts:
            for lnk in core.make_exe_shortcuts(dest):
                ST.add("Ярлык: " + str(lnk))
        if models:
            parts.download_models(dest, progress=ST.step, log=ST.add)
        with ST.lock:
            ST.launcher = dest / "GRASINT.exe"
            ST.pythonw = dest / "GRASINT.exe"
            ST.done = True
    except Exception as e:  # noqa: BLE001
        ST.add("ОШИБКА: " + str(e))
        ST.add(traceback.format_exc())
        with ST.lock:
            ST.error = f"{type(e).__name__}: {e}"
    finally:
        with ST.lock:
            ST.running = False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, ctype="application/json", code=200):
        data = obj.encode("utf-8") if isinstance(obj, str) else obj
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False), code=code)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(HTML, "text/html")
        elif self.path == "/api/init":
            self._json({"dir": str(_saved_dir()), "lang": "ru"})
        elif self.path == "/api/state":
            self._json(ST.snapshot())
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}
        if self.path == "/api/pickdir":
            cur = str(body.get("dir") or DEFAULT_DIR)
            self._json({"path": pick_directory(cur)})
        elif self.path == "/api/start":
            with ST.lock:
                if ST.running:
                    self._json({"ok": False, "error": "Установка уже идёт"})
                    return
            dest = Path(str(body.get("dir") or DEFAULT_DIR)).expanduser()
            _remember_dir(dest)
            save_options({"lang": str(body.get("lang") or "ru")})
            keys = body.get("keys") or {}
            if isinstance(keys, dict):
                save_options({k: str(v) for k, v in keys.items() if v})
            with ST.lock:
                ST.running = True
                ST.done = False
                ST.error = ""
                ST.progress = 0
                ST.log = []
            threading.Thread(
                target=run_install,
                args=(dest, bool(body.get("shortcuts", True)),
                      bool(body.get("models", True)), bool(body.get("three_d", True))),
                daemon=True).start()
            self._json({"ok": True})
        elif self.path == "/api/open":
            exe = ST.pythonw
            if exe and Path(exe).suffix.lower() == ".exe" and Path(exe).is_file():
                subprocess.Popen([str(exe)], cwd=str(ST.dest),
                                 creationflags=CREATE_NO_WINDOW)
                self._json({"ok": True})
                return
            pyw = ST.pythonw
            app = ST.dest / "app.py"
            if pyw and Path(pyw).is_file() and app.is_file():
                subprocess.Popen([str(pyw), str(app)], cwd=str(ST.dest),
                                 creationflags=CREATE_NO_WINDOW)
                self._json({"ok": True})
            else:
                self._json({"ok": False})
        else:
            self._json({"error": "not found"}, 404)


def main():
    exe_name = Path(sys.executable).name.lower()
    # install.exe / GRASINT-Setup.exe всегда показывают мастер; --install делает то же.
    if (not exe_name.startswith("install") and "setup" not in exe_name
            and "--install" not in sys.argv):
        dest = _saved_dir()
        if _installed(dest):
            pyw = dest / ".venv" / "Scripts" / "pythonw.exe"
            subprocess.Popen([str(pyw), str(dest / "app.py")], cwd=str(dest),
                             creationflags=CREATE_NO_WINDOW)
            return
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    try:
        (Path(os.environ.get("TEMP", ".")) / "grasint-installer-url.txt").write_text(url, encoding="utf-8")
    except Exception:
        pass
    opened = False
    if os.name == "nt":
        try:
            os.startfile(url)
            opened = True
        except Exception:
            opened = False
    if not opened:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    srv.serve_forever()


if __name__ == "__main__":
    main()
