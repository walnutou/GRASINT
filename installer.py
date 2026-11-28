"""Установщик GRASINT для Linux — один файл, без зависимостей.

Пользователь скачивает `installer.py` и запускает:
    python3 installer.py

Если рядом лежит исходник (app.py) — ставится он. Иначе установщик
скачивает последний релиз с GitHub (`--repo владелец/имя`) и ставит его.

Тихий режим:
    python3 installer.py --silent --dir ~/GRASINT [--repo o/r] [--skip-deps]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path

APP = "GRASINT"
SRC = Path(__file__).resolve().parent
DEFAULT_REPO = os.environ.get("GRASINT_REPO", "OWNER/GRASINT")
DEFAULT_API = "https://api.github.com"
SKIP = {".git", ".venv", ".opencode", "__pycache__", "cache", "history", "logs",
        "reports", "dist", "build", ".ruff_cache"}
SKIP_FILES = {".grasint-version"}
KEYS = [
    ("mapillary_token", "Mapillary"),
    ("windy_key", "Windy"),
    ("plantnet_key", "PlantNet"),
    ("ocr_space_key", "OCR.space"),
    ("opensky_user", "OpenSky: пользователь"),
    ("opensky_pass", "OpenSky: пароль"),
    ("aisstream_key", "AISStream"),
]


def config_path() -> Path:
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return root / "GRASINT" / "config.json"


def venv_python(dest: Path) -> Path:
    win = sys.platform == "win32"
    return dest / ".venv" / ("Scripts/python.exe" if win else "bin/python")


def save_keys(values: dict):
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        cfg = {}
    for k, v in values.items():
        if str(v or "").strip():
            cfg[k] = str(v).strip()
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def ask_keys_cli(log=print):
    log("Ключи API (Enter — пропустить):")
    vals = {}
    for key, label in KEYS:
        try:
            v = input(f"  {label}: ")
        except EOFError:
            v = ""
        if v.strip():
            vals[key] = v.strip()
    if vals:
        log("Сохранено в " + str(save_keys(vals)))
    else:
        log("Ключи пропущены.")


def download_models(dest: Path, python: str, log):
    log("Проверяю веса моделей (при необходимости ~7 ГБ)…")
    code = ("from core.models_install import download_all; "
            "import sys; r=download_all(); "
            "sys.exit(0 if not r['failed'] else 1)")
    rc = subprocess.run([python, "-u", "-c", code], cwd=str(dest)).returncode
    if rc != 0:
        log("Часть моделей не скачалась — можно повторить в Настройках → «Скачать для работы».")
    return rc == 0


def copy_app(source: Path, dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.name in SKIP or item.name in SKIP_FILES or item.suffix == ".zip":
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(*SKIP, "*.pyc"))
        else:
            shutil.copy2(item, target)


def _download(url: str, out: Path, log):
    req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-installer"})
    with urllib.request.urlopen(req, timeout=60) as r, out.open("wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if total and done % (2 * 1024 * 1024) < 256 * 1024:
                log(f"Скачано {done * 100 // total}%")
    return out


def fetch_release(repo: str, log, api: str = DEFAULT_API):
    """Скачивает zip последнего релиза и распаковывает во временную папку."""
    url = f"{api.rstrip('/')}/repos/{repo}/releases/latest"
    log(f"Смотрю последний релиз {repo}…")
    req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-installer"})
    with urllib.request.urlopen(req, timeout=30) as r:
        doc = json.loads(r.read().decode("utf-8"))
    assets = doc.get("assets") or []
    zips = [a for a in assets if str(a.get("name", "")).lower().endswith(".zip")]
    asset = next((a for a in zips if "linux" in a["name"].lower()), zips[0] if zips else None)
    if asset is None:
        raise SystemExit("В релизе нет zip-архива приложения")
    tmp = Path(tempfile.mkdtemp(prefix="grasint-install-"))
    zip_path = tmp / "app.zip"
    log(f"Скачиваю {asset['name']} ({int(asset.get('size') or 0) // 1048576} МБ)…")
    _download(asset["browser_download_url"], zip_path, log)
    digest = str(asset.get("digest") or "")
    if digest.lower().startswith("sha256:"):
        got = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        if got != digest.split(":", 1)[1].lower():
            shutil.rmtree(tmp, ignore_errors=True)
            raise SystemExit("SHA-256 архива не совпал")
    root = tmp / "app"
    root.mkdir()
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(root)
    dirs = [p for p in root.iterdir() if p.is_dir()]
    if not (root / "app.py").is_file() and len(dirs) == 1 and (dirs[0] / "app.py").is_file():
        root = dirs[0]
    if not (root / "app.py").is_file():
        shutil.rmtree(tmp, ignore_errors=True)
        raise SystemExit("В архиве нет app.py")
    return root, tmp


def make_launcher(dest: Path, python: str):
    app = dest / "app.py"
    if sys.platform == "win32":
        pyw = Path(python).with_name("pythonw.exe")
        exe = pyw if pyw.is_file() else Path(python)
        launcher = dest / "launcher.bat"
        launcher.write_text(
            "@echo off\r\n"
            f'"{exe}" "{app}" %*\r\n', encoding="utf-8")
        return launcher
    if sys.platform == "darwin":
        launcher = dest / "launcher.command"
        launcher.write_text(
            "#!/bin/sh\n"
            f'cd "{dest}"\n'
            f'exec "{python}" "{app}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
        return launcher
    launcher = dest / "launcher"
    launcher.write_text(
        "#!/bin/sh\n"
        f'exec "{python}" "{app}" "$@"\n', encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


def make_shortcut(launcher: Path, dest: Path):
    icon = dest / "assets" / "grasint_icon.png"
    if sys.platform == "win32":
        start = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        start = start / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        start.mkdir(parents=True, exist_ok=True)
        lnk = start / "GRASINT.lnk"
        ps = (
            "$w=New-Object -ComObject WScript.Shell;"
            f"$s=$w.CreateShortcut('{lnk}');"
            f"$s.TargetPath='{launcher}';"
            f"$s.WorkingDirectory='{dest}';"
            + (f"$s.IconLocation='{icon}';" if icon.is_file() else "")
            + "$s.Save()")
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           check=True, capture_output=True, timeout=30)
            return lnk
        except Exception:  # noqa: BLE001 — запасной вариант: .bat в меню «Пуск»
            fallback = start / "GRASINT.bat"
            fallback.write_text(f'@echo off\r\nstart "" "{launcher}"\r\n', encoding="utf-8")
            return fallback
    if sys.platform == "darwin":
        apps = Path.home() / "Applications"
        bundle = apps / "GRASINT.app"
        macos = bundle / "Contents" / "MacOS"
        macos.mkdir(parents=True, exist_ok=True)
        exe = macos / "GRASINT"
        exe.write_text(
            "#!/bin/sh\n"
            f'cd "{dest}"\n'
            f'exec "{launcher}"\n', encoding="utf-8")
        exe.chmod(0o755)
        (bundle / "Contents" / "Info.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>'
            '<key>CFBundleName</key><string>GRASINT</string>'
            '<key>CFBundleExecutable</key><string>GRASINT</string>'
            '<key>CFBundleIdentifier</key><string>org.grasint.app</string>'
            '<key>CFBundlePackageType</key><string>APPL</string>'
            '</dict></plist>\n', encoding="utf-8")
        return bundle
    apps = Path.home() / ".local" / "share" / "applications"
    apps.mkdir(parents=True, exist_ok=True)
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


def ensure_deps(dest: Path, log):
    """install.py сам создаёт .venv, ставит PyTorch CPU, библиотеки и EasyOCR."""
    py = venv_python(dest)
    log("Создаю окружение и ставлю зависимости (долго, один раз)…")
    rc = subprocess.run([sys.executable, str(dest / "install.py")], cwd=str(dest)).returncode
    if rc != 0 or not py.exists():
        raise SystemExit("Не удалось поставить зависимости. Запустите install.py вручную.")
    return str(py)


def check_tools(log):
    missing = [name for name in ("exiftool", "ffmpeg") if not shutil.which(name)]
    if missing:
        log("Не найдены системные программы: " + ", ".join(missing))
        log("Поставьте их и добавьте в PATH — часть функций без них не работает.")


def launch_app(launcher: Path):
    if sys.platform == "win32":
        subprocess.Popen([str(launcher)], shell=True)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(launcher)])
    else:
        subprocess.Popen([str(launcher)], start_new_session=True)


def install(dest: Path, *, repo: str = "", api: str = DEFAULT_API, skip_deps=False,
            venv=None, shortcut=True, models=True, log=print):
    dest = dest.expanduser().resolve()
    local = (SRC / "app.py").is_file()
    tmp = None
    try:
        if local:
            log(f"Ставлю из папки {SRC}")
            source = SRC
        else:
            source, tmp = fetch_release(repo or DEFAULT_REPO, log, api)
        log(f"Копирую в {dest}")
        copy_app(source, dest)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    if venv:
        python = str(Path(venv).expanduser().resolve() / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python"))
        if not Path(python).is_file():
            raise SystemExit(f"Нет python в venv: {python}")
    elif skip_deps:
        python = sys.executable
    else:
        python = ensure_deps(dest, log)

    if models:
        download_models(dest, python, log)
    check_tools(log)
    launcher = make_launcher(dest, python)
    if shortcut:
        try:
            log(f"Ярлык: {make_shortcut(launcher, dest)}")
        except Exception as e:  # noqa: BLE001
            log(f"Ярлык не создан: {e}")
    log("Готово. Запуск: " + str(launcher))
    return dest, launcher



class RoundedCard:
    """Карточка со скруглёнными углами на Canvas (без внешних библиотек)."""
    def __init__(self, parent, tk, bg, card, line, pad=16, radius=14):
        self.tk, self.bg, self.card, self.line = tk, bg, card, line
        self.pad, self.radius = pad, radius
        self.canvas = tk.Canvas(parent, bg=bg, highlightthickness=0)
        self.inner = tk.Frame(self.canvas, bg=card)
        self._win = self.canvas.create_window(pad, pad, anchor="nw", window=self.inner)
        self.canvas.pack(fill="x")
        self.inner.bind("<Configure>", lambda _e: self._sync())
        self.canvas.bind("<Configure>", lambda _e: self._sync())

    def _sync(self):
        try:
            w = max(80, self.canvas.winfo_width())
            h = self.inner.winfo_reqheight() + 2 * self.pad
            self.canvas.configure(height=h)
            self.canvas.itemconfigure(self._win, width=max(40, w - 2 * self.pad))
            self.canvas.delete("bg")
            _round_rect(self.canvas, 1, 1, w - 1, h - 1, self.radius,
                        fill=self.card, outline=self.line, tags="bg")
            self.canvas.tag_lower("bg")
        except Exception:  # noqa: BLE001
            pass

    def pack(self, **kw):
        self.canvas.pack(**kw)
        return self



class RoundField:
    """Поле ввода со скруглённым фоном."""
    def __init__(self, parent, tk, textvariable, bg, fill, fg, font, width=300, height=42, pad=11):
        self.tk = tk
        self.canvas = tk.Canvas(parent, width=width, height=height, bg=bg,
                                highlightthickness=0)
        self.entry = tk.Entry(self.canvas, textvariable=textvariable, bg=fill, fg=fg,
                              relief="flat", insertbackground=fg, font=font,
                              highlightthickness=0, bd=0)
        self._win = self.canvas.create_window(pad, height / 2, anchor="w", window=self.entry)
        self._h, self._pad = height, pad
        self.canvas.bind("<Configure>", self._sync)

    def _sync(self, _e=None):
        try:
            w = self.canvas.winfo_width()
            self.canvas.delete("bg")
            _round_rect(self.canvas, 0, 0, w, self._h, 9, fill=self.canvas.cget("bg"),
                        outline="", tags="bg")
            _round_rect(self.canvas, 0, 0, w, self._h, 9, fill="#1e2630", outline="", tags="bg2")
            self.canvas.tag_lower("bg2"); self.canvas.tag_lower("bg")
            self.canvas.itemconfigure(self._win, width=max(20, w - 2 * self._pad))
        except Exception:  # noqa: BLE001
            pass

    def pack(self, **kw):
        self.canvas.pack(**kw)


class RoundButton:
    """Кнопка со скруглёнными углами."""
    def __init__(self, parent, tk, text, command, fill, fg, hover, width=180,
                 height=42, font=("Noto Sans", 11, "bold")):
        self.tk, self.command = tk, command
        self.fill, self.hover, self.fg = fill, hover, fg
        self.c = tk.Canvas(parent, width=width, height=height, bg=parent.cget("bg"),
                           highlightthickness=0, cursor="hand2")
        self.w, self.h = width, height
        self.text = self.c.create_text(width / 2, height / 2, text=text, fill=fg, font=font)
        self._draw(self.fill)
        self.c.bind("<Button-1>", lambda _e: self.command() if self.c.cget("state") != "disabled" else None)
        self.c.bind("<Enter>", lambda _e: self._draw(self.hover))
        self.c.bind("<Leave>", lambda _e: self._draw(self.fill))

    def _draw(self, color):
        self.c.delete("bg")
        _round_rect(self.c, 1, 1, self.w - 1, self.h - 1, 10, fill=color, outline="", tags="bg")
        self.c.tag_lower("bg")

    def configure(self, **kw):
        if "state" in kw:
            self.c.configure(state=kw["state"])
        if "text" in kw:
            self.c.itemconfigure(self.text, text=kw["text"])
        if "fill" in kw:
            self.fill = kw["fill"]; self._draw(self.fill)

    def pack(self, **kw):
        self.c.pack(**kw)


def _palette():
    return {"bg": "#0b0e12", "card": "#141a21", "line": "#2b3440", "text": "#eef2f6",
            "mute": "#8f9aa5", "accent": "#a8bd82", "accent2": "#93a873",
            "input": "#1e2630", "ghost": "#232c37"}


def _round_rect(c, x0, y0, x1, y1, r, **kw):
    c.create_oval(x0, y0, x0 + 2 * r, y0 + 2 * r, **kw)
    c.create_oval(x1 - 2 * r, y0, x1, y0 + 2 * r, **kw)
    c.create_oval(x0, y1 - 2 * r, x0 + 2 * r, y1, **kw)
    c.create_oval(x1 - 2 * r, y1 - 2 * r, x1, y1, **kw)
    c.create_rectangle(x0 + r, y0, x1 - r, y1, **kw)
    c.create_rectangle(x0, y0 + r, x1, y1 - r, **kw)


class _Toggle:
    def __init__(self, parent, var, bg):
        import tkinter as tk
        self.var = var
        self.w, self.h = 46, 26
        self.c = tk.Canvas(parent, width=self.w, height=self.h, bg=bg,
                           highlightthickness=0, cursor="hand2")
        self.c.bind("<Button-1>", self._click)
        var.trace_add("write", lambda *_: self.draw())

    def pack(self, **kw):
        self.c.pack(**kw)

    def _click(self, _e=None):
        self.var.set(not self.var.get())

    def draw(self):
        p = _palette()
        c = self.c
        c.delete("all")
        on = bool(self.var.get())
        _round_rect(c, 1, 1, self.w - 1, self.h - 1, 12,
                    fill=p["accent"] if on else "#39424e", outline="")
        cx = self.w - 13 if on else 13
        c.create_oval(cx - 9, 4, cx + 9, self.h - 4, fill="#ffffff", outline="")


def gui():
    import tkinter as tk
    from tkinter import filedialog

    P = _palette()
    root = tk.Tk()
    root.title("Установка GRASINT")
    root.geometry("760x610")
    root.minsize(720, 580)
    root.configure(bg=P["bg"])
    root.resizable(False, False)
    try:
        icon = SRC / "assets" / "grasint_icon.png"
        if icon.is_file():
            root.iconphoto(True, tk.PhotoImage(file=str(icon)))
    except Exception:  # noqa: BLE001
        pass
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"+{(sw - 760) // 2}+{max(10, (sh - 610) // 3)}")
    font = ("Noto Sans", 10)
    bold = ("Noto Sans", 10, "bold")

    head = tk.Frame(root, bg=P["bg"]); head.pack(fill="x", padx=30, pady=(22, 0))
    tk.Label(head, text="GRASINT", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 21, "bold")).pack(side="left")
    step_lbl = tk.Label(head, text="ШАГ 1 ИЗ 4", bg=P["bg"], fg=P["mute"],
                        font=("DejaVu Sans Mono", 9))
    step_lbl.pack(side="right")

    prog = tk.Canvas(root, height=6, bg=P["bg"], highlightthickness=0)
    prog.pack(fill="x", padx=30, pady=(12, 10))

    body = tk.Frame(root, bg=P["bg"])
    body.pack(fill="both", expand=True, padx=30)
    pages = {}

    def new_page(key):
        f = tk.Frame(body, bg=P["bg"])
        pages[key] = f
        return f

    # --- шаг 1: приветствие ---
    p0 = new_page("welcome")
    tk.Label(p0, text="Установка GRASINT", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 24, "bold")).pack(anchor="w", pady=(30, 8))
    tk.Label(p0, text="Определение места съёмки по фотографии.", bg=P["bg"],
             fg=P["mute"], font=("Noto Sans", 12)).pack(anchor="w")
    card = RoundedCard(p0, tk, P["bg"], P["card"], P["line"])
    card.pack(fill="x", pady=18)
    for line in ("Приложение установится в выбранную папку.",
                 "Создастся окружение, поставятся библиотеки и ярлык в меню.",
                 "Веса моделей скачиваются один раз (~7 ГБ).",
                 "Ключи API можно пропустить — приложение всё равно запустится."):
        tk.Label(card.inner, text="•  " + line, bg=P["card"], fg=P["text"],
                 font=font, anchor="w").pack(anchor="w", pady=3)

    # --- шаг 2: папка и опции ---
    p1 = new_page("folder")
    tk.Label(p1, text="Куда установить", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 20, "bold")).pack(anchor="w", pady=(24, 8))
    dest_var = tk.StringVar(value=str(Path.home() / "GRASINT"))
    fld = RoundField(p1, tk, dest_var, P["bg"], P["input"], P["text"], font, width=520, height=44)
    fld.entry.bind("<Return>", lambda _e: go(1))
    fld.pack(fill="x")
    fld.canvas.pack_configure(fill="x")
    brow = tk.Frame(p1, bg=P["bg"]); brow.pack(fill="x", pady=(8, 12))
    RoundButton(brow, tk, "Выбрать папку",
                lambda: dest_var.set(filedialog.askdirectory(initialdir=Path.home()) or dest_var.get()),
                P["ghost"], P["text"], P["line"], width=160, height=36,
                font=font).pack(side="left")
    venv_var = tk.BooleanVar(value=True)
    models_var = tk.BooleanVar(value=True)
    c2 = RoundedCard(p1, tk, P["bg"], P["card"], P["line"])
    c2.pack(fill="x", pady=8)

    def option(title, sub, var):
        row = tk.Frame(c2.inner, bg=P["card"]); row.pack(fill="x", pady=7)
        tx = tk.Frame(row, bg=P["card"]); tx.pack(side="left", fill="x", expand=True)
        tk.Label(tx, text=title, bg=P["card"], fg=P["text"], font=font).pack(anchor="w")
        tk.Label(tx, text=sub, bg=P["card"], fg=P["mute"], font=("Noto Sans", 9)).pack(anchor="w")
        t = _Toggle(row, var, P["card"]); t.pack(side="right"); t.draw()

    option("Окружение и зависимости", "venv, PyTorch CPU, библиотеки — один раз", venv_var)
    option("Веса моделей", "9 компонентов, ~7 ГБ, только отсутствующие", models_var)

    # --- шаг 3: ключи ---
    p2 = new_page("keys")
    tk.Label(p2, text="Ключи API", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 20, "bold")).pack(anchor="w", pady=(22, 2))
    tk.Label(p2, text="Необязательно. Пустое поле — ключ не сохраняется.",
             bg=P["bg"], fg=P["mute"], font=font).pack(anchor="w", pady=(0, 8))
    kc = RoundedCard(p2, tk, P["bg"], P["card"], P["line"])
    kc.pack(fill="both", expand=True)
    key_vars = {}
    key_entries = []
    kg = tk.Frame(kc.inner, bg=P["card"]); kg.pack(fill="both", expand=True)
    for c in range(2):
        kg.grid_columnconfigure(c, weight=1, uniform="keys")
    for i, (key, label) in enumerate(KEYS):
        cell = tk.Frame(kg, bg=P["card"])
        cell.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0, 12), pady=(2, 4))
        tk.Label(cell, text=label, bg=P["card"], fg=P["mute"],
                 font=("Noto Sans", 9), anchor="w").pack(anchor="w")
        v = tk.StringVar(); key_vars[key] = v
        ent = tk.Entry(cell, textvariable=v, bg=P["input"], fg=P["text"], relief="flat",
                       insertbackground=P["text"], font=font)
        ent.pack(fill="x", ipady=5)
        key_entries.append(ent)

    for i, ent in enumerate(key_entries):
        ent.bind("<Return>", (lambda _e, i=i: key_entries[i + 1].focus_set())
                 if i < len(key_entries) - 1 else (lambda _e: go(1)))

    # --- шаг 4: установка ---
    p3 = new_page("install")
    tk.Label(p3, text="Установка", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 20, "bold")).pack(anchor="w", pady=(24, 6))
    stat = tk.Label(p3, text="", bg=P["bg"], fg=P["mute"], font=font, anchor="w")
    stat.pack(fill="x")
    logbox = tk.Text(p3, height=11, bg="#0b0e12", fg="#9aa3ad", relief="flat",
                     font=("DejaVu Sans Mono", 9), padx=10, pady=8)
    logbox.pack(fill="both", expand=True, pady=(6, 0))
    logbox.configure(state="disabled")

    state = {"step": 0, "done": False, "launcher": None}

    def log(msg):
        logbox.configure(state="normal")
        logbox.insert("end", str(msg) + "\n")
        logbox.see("end")
        logbox.configure(state="disabled")
        root.update_idletasks()

    # нижняя панель
    foot = tk.Frame(root, bg=P["bg"]); foot.pack(fill="x", padx=30, pady=(10, 18))
    back = RoundButton(foot, tk, "Назад", lambda: go(-1), P["ghost"], P["text"],
                       P["line"], width=110, height=42, font=font)
    back.pack(side="left")
    nxt = RoundButton(foot, tk, "Далее", lambda: go(1), P["accent"], "#0b0d12",
                      P["accent2"], width=190, height=42, font=("Noto Sans", 11, "bold"))
    nxt.pack(side="right")

    def draw_progress():
        w = max(100, prog.winfo_width())
        prog.delete("all")
        _round_rect(prog, 0, 1, w, 5, 2, fill="#242c36", outline="")
        frac = (state["step"] + 1) / 4
        if frac > 0:
            _round_rect(prog, 0, 1, max(6, w * frac), 5, 2, fill=P["accent"], outline="")

    def show(i):
        for f in pages.values():
            f.pack_forget()
        pages[("welcome", "folder", "keys", "install")[i]].pack(fill="both", expand=True)
        state["step"] = i
        step_lbl.configure(text=f"ШАГ {i + 1} ИЗ 4")
        back.configure(state="normal" if 0 < i < 3 else "disabled",
                       fill=P["ghost"] if 0 < i < 3 else P["card"])
        if i == 3:
            if state["done"]:
                nxt.configure(text="Запустить", fill=P["accent"], state="normal")
            elif state.get("running"):
                nxt.configure(text="Устанавливаю…", fill=P["ghost"], state="disabled")
            else:
                nxt.configure(text="Установить", fill=P["accent"], state="normal")
        else:
            nxt.configure(text="Далее", fill=P["accent"], state="normal")
        draw_progress()

    def start_install():
        dest = Path(dest_var.get()).expanduser()
        keys = {k: v.get().strip() for k, v in key_vars.items() if v.get().strip()}
        state["running"] = True
        nxt.configure(text="Устанавливаю…", fill=P["ghost"], state="disabled")
        stat.configure(text="Устанавливаю…")

        def work():
            try:
                _, launcher = install(dest, repo=DEFAULT_REPO, skip_deps=not venv_var.get(),
                                      models=models_var.get(), shortcut=True,
                                      log=lambda m: root.after(0, log, m))
                if keys:
                    save_keys(keys)
                    root.after(0, log, "Ключи API сохранены.")
                state["launcher"] = launcher
                state["done"] = True
                state["running"] = False
                root.after(0, lambda: (stat.configure(text="Готово"),
                                       nxt.configure(text="Запустить", fill=P["accent"],
                                                     state="normal")))
            except Exception as e:  # noqa: BLE001
                state["running"] = False
                root.after(0, lambda: (stat.configure(text="Ошибка"),
                                       log(e),
                                       nxt.configure(text="Повторить", fill=P["accent"],
                                                     state="normal")))

        threading.Thread(target=work, daemon=True).start()

    def go(delta):
        i = state["step"]
        if delta > 0:
            if i == 0:
                return show(1)
            if i == 1:
                dest = Path(dest_var.get()).expanduser()
                if not dest:
                    return
                return show(2)
            if i == 2:
                show(3)
                return start_install()
            if i == 3 and state["done"]:
                launch_app(Path(state["launcher"]))
                root.destroy()
        elif delta < 0 and i > 0:
            show(i - 1)

    prog.bind("<Configure>", lambda _e: draw_progress())
    show(0)
    root.mainloop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--silent", action="store_true")
    ap.add_argument("--dir", default=str(Path.home() / "GRASINT"))
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--api", default=DEFAULT_API)
    ap.add_argument("--skip-deps", action="store_true")
    ap.add_argument("--venv", default="")
    ap.add_argument("--no-shortcut", action="store_true")
    ap.add_argument("--no-models", action="store_true")
    ap.add_argument("--no-keys", action="store_true")
    a = ap.parse_args()
    if not a.silent:
        return gui()
    install(Path(a.dir), repo=a.repo, api=a.api, skip_deps=a.skip_deps,
            venv=a.venv or None, shortcut=not a.no_shortcut, models=not a.no_models)
    if not a.no_keys:
        ask_keys_cli()


if __name__ == "__main__":
    main()
