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


def gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox

    root = tk.Tk()
    root.title("Установка GRASINT")
    root.geometry("640x400")
    root.configure(bg="#14171c")

    def L(text, size=11, color="#e8e8e8", bold=False):
        return tk.Label(root, text=text, bg="#14171c", fg=color,
                        font=("Noto Sans", size, "bold" if bold else "normal"),
                        justify="left", anchor="w")

    local = (SRC / "app.py").is_file()
    L("GRASINT", 22, bold=True).pack(anchor="w", padx=24, pady=(22, 2))
    L("Установка на этот компьютер." if local else "Скачает и установит последнюю версию с GitHub.",
      11, "#9aa3ad").pack(anchor="w", padx=24)
    repo_var = tk.StringVar(value=DEFAULT_REPO)
    if not local:
        rrow = tk.Frame(root, bg="#14171c"); rrow.pack(fill="x", padx=24, pady=(10, 0))
        tk.Label(rrow, text="Репозиторий:", bg="#14171c", fg="#9aa3ad",
                 font=("Noto Sans", 10)).pack(side="left")
        tk.Entry(rrow, textvariable=repo_var, bg="#1d2229", fg="#e8e8e8",
                 insertbackground="#e8e8e8", relief="flat").pack(side="left", fill="x",
                                                                 expand=True, padx=8, ipady=6)
    dest_var = tk.StringVar(value=str(Path.home() / "GRASINT"))
    row = tk.Frame(root, bg="#14171c"); row.pack(fill="x", padx=24, pady=(14, 6))
    tk.Entry(row, textvariable=dest_var, bg="#1d2229", fg="#e8e8e8",
             insertbackground="#e8e8e8", relief="flat").pack(side="left", fill="x", expand=True, ipady=7)
    tk.Button(row, text="Выбрать…", command=lambda: dest_var.set(
        filedialog.askdirectory(initialdir=Path.home()) or dest_var.get()),
              bg="#2a313a", fg="#e8e8e8", relief="flat").pack(side="left", padx=8)
    venv_var = tk.BooleanVar(value=True)
    tk.Checkbutton(root, text="Создать окружение и поставить зависимости", variable=venv_var,
                   bg="#14171c", fg="#e8e8e8", selectcolor="#1d2229",
                   activebackground="#14171c", activeforeground="#e8e8e8").pack(anchor="w", padx=24)
    models_var = tk.BooleanVar(value=True)
    tk.Checkbutton(root, text="Скачать веса моделей (нужен интернет, ~7 ГБ)", variable=models_var,
                   bg="#14171c", fg="#e8e8e8", selectcolor="#1d2229",
                   activebackground="#14171c", activeforeground="#e8e8e8").pack(anchor="w", padx=24)
    status = L("", 10, "#9aa3ad"); status.pack(anchor="w", padx=24, pady=(12, 4))
    bar = tk.Text(root, height=8, bg="#0f1216", fg="#c9d1d9", relief="flat",
                  font=("DejaVu Sans Mono", 9))
    bar.pack(fill="both", expand=True, padx=24, pady=(0, 12))

    def log(msg):
        bar.insert("end", str(msg) + "\n"); bar.see("end"); root.update_idletasks()

    def start():
        dest = Path(dest_var.get()).expanduser()
        if not dest:
            return
        status.configure(text="Устанавливаю…")
        threading.Thread(target=work, args=(dest, venv_var.get(), models_var.get()), daemon=True).start()

    def work(dest, deps, models):
        try:
            _, launcher = install(dest, repo=repo_var.get().strip(), skip_deps=not deps,
                                  models=models, shortcut=True,
                                  log=lambda m: root.after(0, log, m))
            root.after(0, lambda: keys_window(root, launcher))
        except Exception as e:  # noqa: BLE001
            root.after(0, lambda: (status.configure(text="Ошибка"),
                                   messagebox.showerror("GRASINT", str(e))))

    tk.Button(root, text="Установить", command=start, bg="#9DB07A", fg="#0b0d12",
              relief="flat", font=("Noto Sans", 12, "bold")).pack(anchor="w", padx=24, pady=(0, 18))
    root.mainloop()


def keys_window(root, launcher):
    """Окно ввода ключей после установки: пустое поле — пропустить."""
    import tkinter as tk

    top = tk.Toplevel(root)
    top.title("Ключи API (можно пропустить)")
    top.configure(bg="#14171c")
    top.geometry("560x520")
    vars_ = {}
    tk.Label(top, text="Ключи API", bg="#14171c", fg="#e8e8e8",
             font=("Noto Sans", 16, "bold")).pack(anchor="w", padx=20, pady=(16, 2))
    tk.Label(top, text="Оставьте поле пустым — ключ не сохранится. Все ключи необязательны.",
             bg="#14171c", fg="#9aa3ad", font=("Noto Sans", 10)).pack(anchor="w", padx=20)
    body = tk.Frame(top, bg="#14171c"); body.pack(fill="both", expand=True, padx=20, pady=10)
    for key, label in KEYS:
        tk.Label(body, text=label, bg="#14171c", fg="#9aa3ad",
                 font=("Noto Sans", 9), anchor="w").pack(fill="x", pady=(6, 0))
        v = tk.StringVar()
        ent = tk.Entry(body, textvariable=v, bg="#1d2229", fg="#e8e8e8",
                       insertbackground="#e8e8e8", relief="flat")
        ent.pack(fill="x", ipady=5)
        vars_[key] = v

    def finish(save):
        if save:
            save_keys({k: v.get() for k, v in vars_.items()})
        top.destroy()
        root.destroy()
        launch_app(Path(launcher))

    row = tk.Frame(top, bg="#14171c"); row.pack(fill="x", padx=20, pady=(0, 16))
    tk.Button(row, text="Пропустить", command=lambda: finish(False), bg="#2a313a",
              fg="#e8e8e8", relief="flat").pack(side="right")
    tk.Button(row, text="Сохранить", command=lambda: finish(True), bg="#9DB07A",
              fg="#0b0d12", relief="flat", font=("Noto Sans", 11, "bold")).pack(side="right", padx=8)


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
