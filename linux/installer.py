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
import tarfile
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

APP = "GRASINT"
SRC = Path(__file__).resolve().parent
DEFAULT_REPO = os.environ.get("GRASINT_REPO", "walnutou/GRASINT")
DEFAULT_API = "https://api.github.com"
PARTS_MANIFEST = "GRASINT-parts.json"
PARTS_BASE = os.environ.get("GRASINT_PARTS_BASE") or "https://raw.githubusercontent.com/walnutou/GRASINT/master/parts/linux"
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


def _extract_archive(path: Path, dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            z.extractall(dest)
    elif path.name.lower().endswith(".tar.zst"):
        with tarfile.open(path, "r:zst") as t:
            t.extractall(dest, filter="data")
    else:
        with tarfile.open(path, "r:*") as t:
            t.extractall(dest, filter="data")


def install_payload(dest: Path, repo: str, api: str, log):
    """Download portable Python + torch + libraries (parts) and unpack them.
    Returns the runtime python path, or None when the release has no such payload."""
    try:
        url = f"{api.rstrip('/')}/repos/{repo}/releases/latest"
        req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-installer"})
        with urllib.request.urlopen(req, timeout=30) as r:
            doc = json.loads(r.read().decode("utf-8"))
        assets = doc.get("assets") or []
        tmp = Path(tempfile.mkdtemp(prefix="grasint-payload-"))
        try:
            manifest = _read_manifest(assets, tmp, log)
            if not manifest or not manifest.get("runtime"):
                return None
            for key in ("runtime", "torch", "libs"):
                entry = manifest.get(key)
                if not entry:
                    raise SystemExit(f"в манифесте нет компонента {key}")
                log(f"Компонент {key}: {int(entry['size']) // 1048576} МБ")
                part_file = _download_parts(entry, assets, tmp, log, key, (manifest or {}).get("_base"))
                target = dest / "runtime" if key == "runtime" else dest / "libs"
                target.mkdir(parents=True, exist_ok=True)
                _extract_archive(part_file, target)
                part_file.unlink(missing_ok=True)
            py = dest / "runtime" / "bin" / "python3"
            if not py.is_file():
                return None
            log("Python, torch и библиотеки установлены локально.")
            return str(py)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:  # noqa: BLE001
        log("Автономный комплект не установлен: " + str(e)[:160])
        return None


def download_models(dest: Path, python: str, log):
    log("Проверяю веса моделей (при необходимости ~7 ГБ)…")
    code = ("from core.models_install import download_all; "
            "import sys; r=download_all(); "
            "sys.exit(0 if not r['failed'] else 1)")
    env = dict(os.environ)
    libs = dest / "libs"
    if libs.is_dir():
        env["PYTHONPATH"] = str(libs)
    rc = subprocess.run([python, "-u", "-c", code], cwd=str(dest), env=env).returncode
    if rc != 0:
        log("Часть моделей не скачалась — можно повторить в Настройках → «Скачать для работы».")
    return rc == 0


def copy_app(source: Path, dest: Path, skip_3d: bool = False):
    dest.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.name in SKIP or item.name in SKIP_FILES or item.suffix == ".zip":
            continue
        target = dest / item.name
        if item.is_dir():
            ignore = shutil.ignore_patterns(*SKIP, "*.pyc")
            if skip_3d and item.name == "assets":
                ignore = shutil.ignore_patterns(*SKIP, "*.pyc", "streets-gl")
            shutil.copytree(item, target, dirs_exist_ok=True, ignore=ignore)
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


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _asset(assets, name: str):
    return next((a for a in assets if str(a.get("name", "")) == name), None)


def _download_resume(url: str, out: Path, log=None):
    """Download with HTTP Range resume; returns the output path."""
    pos = out.stat().st_size if out.exists() else 0
    req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-installer"})
    if pos:
        req.add_header("Range", f"bytes={pos}-")
    try:
        r = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code == 416 and pos:
            return out
        raise
    total = int(r.headers.get("Content-Length") or 0)
    append = pos > 0 and getattr(r, "status", 200) == 206
    if not append:
        pos = 0
    with r, out.open("ab" if append else "wb") as f:
        done = pos
        last = -1
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            pct = (done * 100 // (pos + total)) if total else 0
            if log and total and pct >= last + 10:
                last = pct
                log(f"Скачано {pct}%")
    return out


def _download_parts(entry: dict, assets, tmp: Path, log, label: str, base: str | None = None) -> Path:
    parts = entry.get("parts") or []
    total = sum(int(p.get("size") or 0) for p in parts) or 1
    done = 0
    out = tmp / entry["file"]
    with out.open("wb") as f:
        for i, p in enumerate(parts, 1):
            part = tmp / p["name"]
            url = f"{base}/{p['name']}" if base else ""
            if not url:
                a = _asset(assets, p["name"])
                if a is None:
                    raise SystemExit(f"{label}: в релизе нет части {p['name']}")
                url = a["browser_download_url"]
            ok = (part.exists() and part.stat().st_size == int(p["size"])
                  and _sha256(part) == p["sha256"])
            if not ok:
                log(f"{label}: часть {i}/{len(parts)} — {int(p['size']) // 1048576} МБ")
                _download_resume(url, part, None)
                if part.stat().st_size != int(p["size"]) or _sha256(part) != p["sha256"]:
                    part.unlink(missing_ok=True)
                    raise SystemExit(f"{label}: часть {p['name']} повреждена")
            f.write(part.read_bytes())
            part.unlink(missing_ok=True)
            done += int(p["size"])
            log(f"Скачано {min(99, done * 100 // total)}%")
    if _sha256(out) != entry["sha256"]:
        raise SystemExit(f"{label}: SHA-256 файла не совпал")
    return out


def _read_manifest(assets, tmp: Path, log):
    # 1) манифест из репозитория (так же, как в Windows-сборке)
    base = PARTS_BASE.rstrip("/")
    mp = tmp / PARTS_MANIFEST
    try:
        log("Читаю манифест частей из репозитория…")
        _download(f"{base}/{PARTS_MANIFEST}", mp, log)
        doc = json.loads(mp.read_text(encoding="utf-8"))
        doc["_base"] = base
        return doc
    except Exception as e:  # noqa: BLE001
        log("Манифест в репозитории недоступен: " + str(e)[:100])
    # 2) старый путь: манифест из релиза
    a = _asset(assets, PARTS_MANIFEST)
    if a is None:
        return None
    log("Читаю манифест частей из релиза…")
    _download(a["browser_download_url"], mp, log)
    try:
        return json.loads(mp.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def fetch_release(repo: str, log, api: str = DEFAULT_API):
    """Скачивает приложение из последнего релиза: по частям (манифест) или одним zip."""
    url = f"{api.rstrip('/')}/repos/{repo}/releases/latest"
    log(f"Смотрю последний релиз {repo}…")
    req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-installer"})
    with urllib.request.urlopen(req, timeout=30) as r:
        doc = json.loads(r.read().decode("utf-8"))
    assets = doc.get("assets") or []
    tmp = Path(tempfile.mkdtemp(prefix="grasint-install-"))
    try:
        manifest = _read_manifest(assets, tmp, log)
        app = (manifest or {}).get("app") or {}
        if app.get("parts"):
            log(f"Скачиваю {app['file']} по частям…")
            zip_path = _download_parts(app, assets, tmp, log, "Приложение", manifest.get("_base"))
        else:
            zips = [a for a in assets if str(a.get("name", "")).lower().endswith(".zip")]
            asset = next((a for a in zips if "linux" in a["name"].lower()), zips[0] if zips else None)
            if asset is None:
                raise SystemExit("В релизе нет zip-архива приложения")
            zip_path = tmp / "app.zip"
            log(f"Скачиваю {asset['name']} ({int(asset.get('size') or 0) // 1048576} МБ)…")
            _download(asset["browser_download_url"], zip_path, log)
            digest = str(asset.get("digest") or "")
            if not digest.lower().startswith("sha256:"):
                raise SystemExit("В релизе нет SHA-256 — установка отклонена")
            got = hashlib.sha256(zip_path.read_bytes()).hexdigest()
            if got != digest.split(":", 1)[1].lower():
                raise SystemExit("SHA-256 архива не совпал")
        root = tmp / "app"
        root.mkdir()
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(root)
        dirs = [p for p in root.iterdir() if p.is_dir()]
        if not (root / "app.py").is_file() and len(dirs) == 1 and (dirs[0] / "app.py").is_file():
            root = dirs[0]
        if not (root / "app.py").is_file():
            raise SystemExit("В архиве нет app.py")
        return root, tmp
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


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
    prefix = ""
    libs = dest / "libs"
    rt = dest / "runtime"
    if libs.is_dir():
        prefix += f'export PYTHONPATH="{libs}"\n'
    if (rt / "lib" / "tcl8.6").is_dir():
        prefix += (f'export TCL_LIBRARY="{rt}/lib/tcl8.6"\n'
                   f'export TK_LIBRARY="{rt}/lib/tk8.6"\n'
                   f'export LD_LIBRARY_PATH="{rt}/lib:$LD_LIBRARY_PATH"\n')
    launcher.write_text(
        "#!/bin/sh\n"
        + prefix
        + f'exec "{python}" "{app}" "$@"\n', encoding="utf-8")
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
    # В собранном PyInstaller-бинарнике sys.executable — это сам установщик,
    # а не Python. Для venv нужен настоящий python3 из системы.
    if getattr(sys, "frozen", False):
        base = os.environ.get("GRASINT_PYTHON") or shutil.which("python3") or shutil.which("python")
        if not base:
            raise SystemExit("Нужен Python 3.10+ (python3). Установите его и запустите установщик снова.")
    else:
        base = sys.executable
    rc = subprocess.run([base, str(dest / "install.py")], cwd=str(dest)).returncode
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


def fetch_3d_asset(repo: str, dest: Path, log, api: str = DEFAULT_API) -> bool:
    """Download the optional Streets GL 3D map (parts or one zip) into dest/assets."""
    tmp = Path(tempfile.mkdtemp(prefix="grasint-3d-"))
    try:
        url = f"{api.rstrip('/')}/repos/{repo}/releases/latest"
        req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-installer"})
        with urllib.request.urlopen(req, timeout=30) as r:
            doc = json.loads(r.read().decode("utf-8"))
        assets = doc.get("assets") or []
        manifest = _read_manifest(assets, tmp, log)
        entry = (manifest or {}).get("3d") or {}
        if entry.get("parts"):
            log("Скачиваю 3D-карту по частям…")
            zip_path = _download_parts(entry, assets, tmp, log, "3D", manifest.get("_base"))
        else:
            asset = _asset(assets, "streets-gl.zip")
            if asset is None:
                log("3D-карта: в релизе нет streets-gl.zip — пропускаю.")
                return False
            log("Скачиваю 3D-карту Streets GL…")
            zip_path = tmp / "streets-gl.zip"
            _download(asset["browser_download_url"], zip_path, log)
            digest = str(asset.get("digest") or "")
            if digest.lower().startswith("sha256:"):
                if hashlib.sha256(zip_path.read_bytes()).hexdigest() != digest.split(":", 1)[1].lower():
                    log("3D-карта: SHA-256 не совпал — пропускаю.")
                    return False
        target = dest / "assets"
        target.mkdir(parents=True, exist_ok=True)
        root = target.resolve()
        with zipfile.ZipFile(zip_path) as z:
            for name in z.namelist():
                out = (target / name).resolve()
                if root != out and root not in out.parents:
                    raise ValueError("небезопасный путь в архиве 3D-карты")
            z.extractall(target)
        ok = (target / "streets-gl" / "index.html").is_file()
        log("3D-карта готова." if ok else "3D-карта: архив без streets-gl.")
        return ok
    except Exception as e:  # noqa: BLE001
        log("3D-карта не скачалась: " + str(e)[:160])
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def install(dest: Path, *, repo: str = "", api: str = DEFAULT_API, skip_deps=False,
            venv=None, shortcut=True, models=True, threed=True, log=print):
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
        has_3d = (source / "assets" / "streets-gl").is_dir()
        copy_app(source, dest, skip_3d=not threed)
        if threed and not has_3d:
            fetch_3d_asset(repo or DEFAULT_REPO, dest, log, api)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    python = ""
    if not skip_deps:
        python = install_payload(dest, repo or DEFAULT_REPO, api, log) or ""
    if not python:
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
        self.fill = fill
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
            _round_rect(self.canvas, 0, 0, w, self._h, 9, fill=self.fill, outline="", tags="bg2")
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
    return {"bg": "#ecebe6", "card": "#fafaf8", "line": "#d9d8d2", "text": "#121211",
            "mute": "#62625b", "accent": "#121211", "accent2": "#2f2f2b",
            "input": "#f1f0ec", "ghost": "#e4e3dd"}


def _round_rect(c, x0, y0, x1, y1, r, **kw):
    c.create_oval(x0, y0, x0 + 2 * r, y0 + 2 * r, **kw)
    c.create_oval(x1 - 2 * r, y0, x1, y0 + 2 * r, **kw)
    c.create_oval(x0, y1 - 2 * r, x0 + 2 * r, y1, **kw)
    c.create_oval(x1 - 2 * r, y1 - 2 * r, x1, y1, **kw)
    c.create_rectangle(x0 + r, y0, x1 - r, y1, **kw)
    c.create_rectangle(x0, y0 + r, x1, y1 - r, **kw)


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

    head = tk.Frame(root, bg=P["bg"]); head.pack(fill="x", padx=30, pady=(20, 0))
    tk.Label(head, text="GRASINT", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 20, "bold")).pack(side="left", pady=(4, 0))
    pager = tk.Frame(head, bg=P["bg"]); pager.pack(side="right")
    PILLS = [("01", "Старт"), ("02", "Папка"), ("03", "Ключи"), ("04", "Установка")]
    pill_ui = []
    for n, (num, label) in enumerate(PILLS):
        pill = tk.Frame(pager, bg=P["card"], highlightthickness=1,
                        highlightbackground=P["line"])
        pill.pack(side="left", padx=(6, 0))
        nl = tk.Label(pill, text=num, bg=P["card"], fg=P["mute"],
                      font=("DejaVu Sans Mono", 8, "bold"))
        nl.pack(side="left", padx=(9, 4), pady=6)
        tl = tk.Label(pill, text=label, bg=P["card"], fg=P["mute"],
                      font=("Noto Sans", 9))
        tl.pack(side="left", padx=(0, 9))
        pill_ui.append((pill, nl, tl))
        pill.bind("<Button-1>", lambda _e, n=n: go_to(n))

    body = tk.Frame(root, bg=P["bg"], height=400)
    body.pack(fill="both", expand=True, padx=30, pady=(16, 0))
    body.pack_propagate(False)
    pages = {}
    anim = {"busy": False}

    def new_page(key, num="01"):
        f = tk.Frame(body, bg=P["bg"])
        pages[key] = f
        tk.Label(f, text=num, bg=P["bg"], fg="#e2e1db",
                 font=("DejaVu Sans", 72, "bold")).place(relx=1.0, x=-6, y=-26, anchor="ne")
        return f

    # --- шаг 1: приветствие ---
    p0 = new_page("welcome", "01")
    tk.Label(p0, text="Установка GRASINT", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 30)).pack(anchor="w", pady=(26, 8))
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
    p1 = new_page("folder", "02")
    tk.Label(p1, text="Куда установить", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 26)).pack(anchor="w", pady=(20, 8))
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
    c2 = RoundedCard(p1, tk, P["bg"], P["card"], P["line"])
    c2.pack(fill="x", pady=8)

    def option(title, sub):
        row = tk.Frame(c2.inner, bg=P["card"]); row.pack(fill="x", pady=7)
        tx = tk.Frame(row, bg=P["card"]); tx.pack(side="left", fill="x", expand=True)
        tk.Label(tx, text=title, bg=P["card"], fg=P["text"], font=font).pack(anchor="w")
        tk.Label(tx, text=sub, bg=P["card"], fg=P["mute"], font=("Noto Sans", 9)).pack(anchor="w")
        tk.Label(row, text="обязательно", bg=P["card"], fg=P["accent"],
                 font=("Noto Sans", 9)).pack(side="right")

    option("Окружение и зависимости", "venv, PyTorch CPU, библиотеки — один раз")
    option("Веса моделей", "9 компонентов, ~7 ГБ, только отсутствующие")

    # --- шаг 3: ключи ---
    p2 = new_page("keys", "03")
    tk.Label(p2, text="Ключи API", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 26)).pack(anchor="w", pady=(18, 2))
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
    p3 = new_page("install", "04")
    tk.Label(p3, text="Установка", bg=P["bg"], fg=P["text"],
             font=("DejaVu Sans", 26)).pack(anchor="w", pady=(20, 6))
    stat = tk.Label(p3, text="", bg=P["bg"], fg=P["mute"], font=font, anchor="w")
    stat.pack(fill="x")
    logbox = tk.Text(p3, height=11, bg="#f1f0ec", fg="#62625b", relief="flat",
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
    nxt = RoundButton(foot, tk, "Далее", lambda: go(1), P["accent"], P["card"],
                      P["accent2"], width=190, height=42, font=("Noto Sans", 11, "bold"))
    nxt.pack(side="right")

    keys_order = ("welcome", "folder", "keys", "install")

    def paint_pills(i):
        for n, (pill, nl, tl) in enumerate(pill_ui):
            if n < i:
                pill.configure(bg=P["bg"], highlightbackground=P["accent"])
                nl.configure(text="✓", bg=P["bg"], fg=P["accent"])
                tl.pack_forget()
            elif n == i:
                pill.configure(bg=P["accent"], highlightbackground=P["accent"])
                nl.configure(text=PILLS[n][0], bg=P["accent"], fg=P["card"])
                tl.configure(bg=P["accent"], fg=P["card"])
                if not tl.winfo_manager():
                    tl.pack(side="left", padx=(0, 10))
            else:
                pill.configure(bg=P["bg"], highlightbackground=P["line"])
                nl.configure(text=PILLS[n][0], bg=P["bg"], fg=P["mute"])
                tl.pack_forget()

    def show(i, animate=True):
        if anim["busy"] and animate:
            return
        old_key = keys_order[state["step"]] if state.get("step") is not None else None
        old = pages.get(old_key)
        new = pages[keys_order[i]]
        direction = 1 if (state.get("step") is None or i >= state.get("step", 0)) else -1
        for f in pages.values():
            f.place_forget()
        w = max(300, body.winfo_width() or 700)
        state["step"] = i
        paint_pills(i)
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
        if old is not None and old is not new and animate:
            anim["busy"] = True
            old.place(x=0, y=0, relwidth=1, relheight=1)
            new.place(x=direction * w, y=0, relwidth=1, relheight=1)
            steps = 12
            def tick(k=0):
                k += 1
                t = k / steps
                e = 1 - (1 - t) ** 3
                old.place_configure(x=-direction * w * e)
                new.place_configure(x=direction * w * (1 - e))
                if k < steps:
                    root.after(16, tick)
                else:
                    old.place_forget()
                    new.place(x=0, y=0, relwidth=1, relheight=1)
                    anim["busy"] = False
            root.after(16, tick)
        else:
            new.place(x=0, y=0, relwidth=1, relheight=1)

    def start_install():
        dest = Path(dest_var.get()).expanduser()
        keys = {k: v.get().strip() for k, v in key_vars.items() if v.get().strip()}
        state["running"] = True
        nxt.configure(text="Устанавливаю…", fill=P["ghost"], state="disabled")
        stat.configure(text="Устанавливаю…")

        def work():
            try:
                _, launcher = install(dest, repo=DEFAULT_REPO, skip_deps=False,
                                      models=True, shortcut=True,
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
                msg = str(e)
                root.after(0, lambda: (stat.configure(text="Ошибка"),
                                       log(msg),
                                       nxt.configure(text="Повторить", fill=P["accent"],
                                                     state="normal")))

        threading.Thread(target=work, daemon=True).start()

    def go_to(i):
        if anim["busy"] or state.get("running"):
            return
        if i <= state["step"] and pages.get(keys_order[i]) is not None:
            show(i, animate=True)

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

    show(0, animate=False)
    root.mainloop()



WEB_HTML = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Установка GRASINT</title>
<style>
:root{--bg:#f3f2ec;--panel:#fffdf8;--ink:#1b1c18;--muted:#6b6d63;--accent:#6f7f4f;--accent-ink:#f7f6ef;
--line:rgba(27,28,24,.14);--line2:rgba(27,28,24,.34);
--slide:cubic-bezier(.45,0,.1,1);--ease:cubic-bezier(.22,1,.36,1)}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:radial-gradient(1100px 650px at 85% -10%,#f8f7f1,var(--bg));color:var(--ink);
font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
display:flex;flex-direction:column;overflow:hidden;padding-bottom:86px}
.top{display:flex;align-items:center;justify-content:space-between;
padding:20px 32px 0}
.brand{display:flex;align-items:center;gap:10px;font-size:15px;font-weight:600;letter-spacing:.08em}
.brand .dot{width:10px;height:10px;border-radius:3px;background:var(--accent);display:block}
.brand em{font-style:normal;color:var(--muted);font-weight:400;letter-spacing:0;font-size:12px}
.pager{display:flex;gap:8px}
.topright{display:flex;align-items:center;gap:16px}
.lang{display:flex;gap:2px;border:1px solid var(--line2);border-radius:99px;padding:2px}
.lang button{border:0;background:transparent;color:var(--muted);font:11px ui-monospace,monospace;
letter-spacing:.08em;padding:6px 10px;border-radius:99px;cursor:pointer}
.lang button.on{background:var(--accent);color:var(--accent-ink)}
.pill{display:flex;align-items:center;gap:8px;height:34px;padding:0 12px;
border:1px solid var(--line2);border-radius:999px;font:12px ui-monospace,monospace;
letter-spacing:.06em;color:var(--muted);max-width:44px;overflow:hidden;
white-space:nowrap;transition:max-width .6s var(--ease),background .4s,color .4s,border-color .4s}
.pill .t{opacity:0;transition:opacity .3s}
.pill.done{color:var(--accent);border-color:var(--accent)}
.pill.now{max-width:190px;background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.pill.now .t{opacity:1;transition-delay:.25s}
.viewport{flex:1;display:flex;align-items:center;overflow:hidden;padding:18px 0;
-webkit-mask-image:linear-gradient(90deg,transparent,#000 5%,#000 95%,transparent);
mask-image:linear-gradient(90deg,transparent,#000 5%,#000 95%,transparent)}
.track{display:flex;align-items:center;gap:26px;width:max-content;
transition:transform .9s var(--slide);will-change:transform}
.panel{position:relative;display:grid;flex:none;width:212px;min-height:min(430px,54vh);
padding:26px 22px;background:var(--panel);border:1px solid var(--line);
border-radius:18px;align-content:start;gap:18px;box-shadow:0 12px 30px rgba(30,32,24,.05);
opacity:.5;pointer-events:none;overflow:hidden;
transition:width .9s var(--slide),min-height .9s var(--slide),padding .9s var(--slide),opacity .5s}
.panel.cur{width:min(740px,88vw);min-height:min(520px,62vh);padding:40px 40px 34px;
opacity:1;pointer-events:auto;animation:panelIn .55s var(--ease)}
.panel.cur::before{content:"";position:absolute;left:0;top:26px;bottom:26px;width:3px;border-radius:9px;background:var(--accent)}
.num{position:absolute;right:-8px;top:-18px;font-size:150px;font-weight:700;transition:font-size .9s var(--slide),opacity .5s;
letter-spacing:-.06em;line-height:1;color:transparent;
-webkit-text-stroke:1px var(--line2);opacity:.55;pointer-events:none}
.peek{position:absolute;inset:0;display:flex;flex-direction:column;justify-content:space-between;
padding:26px 22px;opacity:0;visibility:hidden;transition:opacity .4s .2s,visibility 0s .2s}
.panel:not(.cur) .peek{opacity:1;visibility:visible}
.panel:not(.cur) .num{font-size:54px;right:14px;top:6px;opacity:.4}
.peek-s{font:11px ui-monospace,monospace;letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
.peek-t{font-size:23px;font-weight:400;letter-spacing:-.02em;line-height:1.15;
color:var(--ink);overflow-wrap:anywhere}
.peek-d{font-size:12px;line-height:1.45;color:var(--muted);margin-top:8px}
.panel:not(.cur)>:not(.peek):not(.num){display:none}
.kicker{font:11px ui-monospace,monospace;letter-spacing:.16em;text-transform:uppercase;
color:var(--accent);margin:0}
h1{margin:0;font-size:52px;line-height:1;font-weight:300;letter-spacing:-.045em}
.lead{margin:0;color:var(--muted);font-size:17px}
.card{border:1px solid var(--line);border-radius:18px;padding:22px;font-size:15px}
.opt{display:flex;justify-content:space-between;gap:16px;align-items:center;padding:10px 0}
.opt+.opt{border-top:1px solid var(--line)}
.opt b{font-weight:500}
.opt small{display:block;color:var(--muted);margin-top:2px}
.sw{width:46px;height:26px;border-radius:99px;background:#cfcec8;position:relative;
cursor:pointer;transition:background .25s}
.sw::after{content:"";position:absolute;top:4px;left:4px;width:18px;height:18px;
border-radius:99px;background:#fff;transition:transform .25s var(--ease)}
.sw.on{background:var(--accent)}
.sw.on::after{transform:translateX(20px)}
.req{font:11px ui-monospace,monospace;letter-spacing:.08em;
color:var(--accent);border:1px solid var(--accent);border-radius:99px;padding:5px 10px;
white-space:nowrap}
.field{width:100%;height:44px;min-width:0;border:1px solid var(--line);border-radius:12px;
background:#f1f0ec;color:var(--ink);padding:0 14px;font:14px system-ui;outline:none}
.field:focus{border-color:var(--line2)}
.row{display:flex;gap:10px;align-items:stretch}
.row .field{flex:1;width:auto}
.btn{border:0;border-radius:12px;height:50px;padding:0 26px;font:15px/1 system-ui;
cursor:pointer;background:var(--accent);color:var(--accent-ink);font-weight:600;
transition:transform .2s var(--ease),opacity .2s}
.btn:hover{transform:translateY(-2px)}
.btn.ghost{background:transparent;color:var(--ink);border:1px solid var(--line2)}
.btn.small{height:42px;font-size:14px;padding:0 18px}
.btn[disabled]{opacity:.45;pointer-events:none}
.keys{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px}
.keys label{font-size:12px;color:var(--muted);display:block;margin-bottom:4px}
.log{height:150px;overflow:auto;background:#f1f0ec;border:1px solid var(--line);
border-radius:14px;padding:12px;font:12px ui-monospace,monospace;color:var(--muted);
white-space:pre-wrap}
.foot{position:fixed;left:0;right:0;bottom:0;display:flex;justify-content:space-between;
padding:14px 32px 22px;background:linear-gradient(180deg,rgba(243,242,236,0),var(--bg) 35%)}
.progressrow{display:flex;align-items:center;gap:14px}
.bar{height:3px;background:var(--line);border-radius:9px;overflow:hidden;flex:1}
.pct{font:600 18px ui-monospace,monospace;color:var(--accent);min-width:64px;text-align:right}
.bar i{display:block;height:100%;width:0;background:var(--accent);transition:width .5s var(--ease)}
[hidden]{display:none!important}
@media (max-width:1280px){
.panel:not(.cur){display:none}
.track{justify-content:center;width:100%}
}
@keyframes panelIn{from{opacity:0;transform:translateY(14px) scale(.985)}to{opacity:1;transform:none}}
</style></head><body>
<div class="top">
<div class="brand"><span class="dot"></span>GRASINT <em data-i18n="installer">установка</em></div>
<div class="topright"><div class="pager" id="pager"></div>
<div class="lang" id="lang"><button data-l="ru">RU</button><button data-l="en">EN</button></div></div>
</div>
<div class="viewport"><div class="track" id="track">
<section class="panel" id="p0"><span class="num">01</span>
<div class="peek"><span class="peek-s" data-i18n="step" data-num="01"></span><div><div class="peek-t" data-i18n="start"></div><div class="peek-d" data-i18n="start_d"></div></div></div>
<p class="kicker" data-i18n="k0"></p><h1 data-i18n="h0"></h1>
<p class="lead" data-i18n="l0"></p>
<div class="card"><p data-i18n="b0"></p><p data-i18n="b1"></p><p data-i18n="b2"></p><p data-i18n="b3"></p></div>
</section>
<section class="panel" id="p1"><span class="num">02</span>
<div class="peek"><span class="peek-s" data-i18n="step" data-num="02"></span><div><div class="peek-t" data-i18n="folder"></div><div class="peek-d" data-i18n="folder_d"></div></div></div>
<p class="kicker" data-i18n="k1"></p><h1 data-i18n="h1"></h1>
<div class="row"><input class="field" id="dir" value=""><button class="btn ghost small" data-i18n="pick" onclick="pickDir()"></button></div>
<div class="card">
<div class="opt"><div><b data-i18n="o1t"></b><small data-i18n="o1s"></small></div><span class="req" data-i18n="req"></span></div>
<div class="opt"><div><b data-i18n="o2t"></b><small data-i18n="o2s"></small></div><div class="sw on" id="models" onclick="this.classList.toggle('on')"></div></div>
<div class="opt"><div><b data-i18n="o3t"></b><small data-i18n="o3s"></small></div><div class="sw on" id="threed" onclick="this.classList.toggle('on')"></div></div>
<div class="opt"><div><b data-i18n="o4t"></b><small data-i18n="o4s"></small></div><div class="sw on" id="shortcut" onclick="this.classList.toggle('on')"></div></div>
</div></section>
<section class="panel" id="p2"><span class="num">03</span>
<div class="peek"><span class="peek-s" data-i18n="step" data-num="03"></span><div><div class="peek-t" data-i18n="keys"></div><div class="peek-d" data-i18n="keys_d"></div></div></div>
<p class="kicker" data-i18n="k2"></p><h1 data-i18n="h2"></h1>
<p class="lead" data-i18n="l2"></p>
<div class="keys" id="keys"></div>
</section>
<section class="panel" id="p3"><span class="num">04</span>
<div class="peek"><span class="peek-s" data-i18n="step" data-num="04"></span><div><div class="peek-t" data-i18n="install"></div><div class="peek-d" data-i18n="install_d"></div></div></div>
<p class="kicker" data-i18n="k3"></p><h1 id="instTitle" data-i18n="inst_title"></h1>
<p class="lead" id="instLead" data-i18n="inst_lead"></p>
<div class="progressrow"><div class="bar"><i id="bar"></i></div><div class="pct" id="pct">0%</div></div>
<div class="log" id="log" data-i18n="log_ready"></div>
</section>
</div></div>
<div class="foot"><button class="btn ghost" id="back" onclick="go(-1)" data-i18n="back"></button>
<button class="btn" id="next" onclick="go(1)" data-i18n="next"></button></div>
<script>
const KEYS=[["mapillary_token","Mapillary","Mapillary"],["windy_key","Windy","Windy"],
["plantnet_key","PlantNet","PlantNet"],["ocr_space_key","OCR.space","OCR.space"],
["opensky_user","OpenSky: пользователь","OpenSky: user"],["opensky_pass","OpenSky: пароль","OpenSky: password"],
["aisstream_key","AISStream","AISStream"]];
const I18N={
ru:{installer:"установка",next:"Далее",back:"Назад",pick:"Выбрать",req:"обязательно",step:"Шаг",
names:["Старт","Папка","Ключи","Установка"],
start:"Старт",start_d:"Что устанавливается и что понадобится.",k0:"Шаг 01 · Старт",
h0:"Установка GRASINT",l0:"Определение места съёмки по фотографии.",
b0:"• Приложение установится в выбранную папку.",
b1:"• Создастся окружение, поставятся библиотеки и ярлык в меню.",
b2:"• Веса моделей скачиваются один раз (~7 ГБ).",
b3:"• Ключи API можно пропустить — приложение всё равно запустится.",
folder:"Папка",folder_d:"Куда ставить, ставить ли окружение и веса.",k1:"Шаг 02 · Папка",
h1:"Куда установить",o1t:"Окружение и зависимости",o1s:"venv, PyTorch CPU, библиотеки — один раз",
o2t:"Веса моделей",o2s:"9 компонентов, ~7 ГБ, только отсутствующие",
o3t:"3D-карта Streets GL",o3s:"солнце и тени в 3D, ~100 МБ",
o4t:"Ярлык в меню",o4s:"добавить GRASINT в меню приложений",
keys:"Ключи",keys_d:"Сервисы карт, погоды и растений — по желанию.",k2:"Шаг 03 · Ключи",
h2:"Ключи API",l2:"Необязательно. Пустое поле — ключ не сохраняется.",
install:"Установка",install_d:"Скачивание, проверка и запуск приложения.",k3:"Шаг 04 · Установка",
inst_title:"Устанавливаю",inst_lead:"Это может занять несколько минут.",log_ready:"Готов к установке.",
launch:"Запустить",retry:"Повторить",installing:"Устанавливаю…",dont_close:"Не закрывайте окно.",
done_title:"Готово",done_lead:"Приложение установлено."},
en:{installer:"installer",next:"Next",back:"Back",pick:"Choose",req:"required",step:"Step",
names:["Start","Folder","Keys","Install"],
start:"Start",start_d:"What gets installed and what you need.",k0:"Step 01 · Start",
h0:"Install GRASINT",l0:"Estimate where a photo was taken.",
b0:"• The app is installed into the folder you choose.",
b1:"• A virtual environment, libraries and a menu shortcut are created.",
b2:"• Model weights are downloaded once (~7 GB).",
b3:"• API keys are optional — the app runs without them.",
folder:"Folder",folder_d:"Where to install, plus environment and weights.",k1:"Step 02 · Folder",
h1:"Install location",o1t:"Environment and dependencies",o1s:"venv, PyTorch CPU, libraries — one time",
o2t:"Model weights",o2s:"9 components, ~7 GB, missing ones only",
o3t:"Streets GL 3D map",o3s:"sun and shadows in 3D, ~100 MB",
o4t:"Menu shortcut",o4s:"add GRASINT to the applications menu",
keys:"Keys",keys_d:"Maps, weather and plant services — optional.",k2:"Step 03 · Keys",
h2:"API keys",l2:"Optional. An empty field is not saved.",
install:"Install",install_d:"Download, verification and launch.",k3:"Step 04 · Install",
inst_title:"Installing",inst_lead:"This may take a few minutes.",log_ready:"Ready to install.",
launch:"Launch",retry:"Retry",installing:"Installing…",dont_close:"Do not close this window.",
done_title:"Done",done_lead:"The app is installed."}};
function t(k){const v=I18N[lang][k];return v!==undefined?v:I18N.ru[k]}
let step=0, done=false, running=false, started=false, poll=null;
let lang=localStorage.getItem('grasint_lang')||'en';
const pager=document.getElementById('pager'), track=document.getElementById('track');
const dirEl=document.getElementById('dir');
dirEl.value=localStorage.getItem('grasint_dir')||'';
dirEl.addEventListener('change',()=>localStorage.setItem('grasint_dir',dirEl.value.trim()));
const keys=document.getElementById('keys');
KEYS.forEach(([id])=>{const d=document.createElement('div');
d.innerHTML='<label data-i18n="key_'+id+'"></label><input class="field" id="'+id+'">';keys.appendChild(d)});
function applyLang(){
document.documentElement.lang=lang;
document.querySelectorAll('[data-i18n]').forEach(el=>{
 const k=el.dataset.i18n;
 if(k==='step')el.textContent=t('step')+' '+(el.dataset.num||'');
 else if(k.indexOf('key_')===0){const row=KEYS.find(r=>r[0]===k.slice(4));
   el.textContent=lang==='en'?(row?row[2]:k):(row?row[1]:k)}
 else el.textContent=t(k);
});
KEYS.forEach(([id,ru,en])=>{const el=document.querySelector('[data-i18n="key_'+id+'"]');if(el)el.textContent=lang==='en'?en:ru});
[...document.querySelectorAll('#lang button')].forEach(b=>b.classList.toggle('on',b.dataset.l===lang));
pager.innerHTML='';
t('names').forEach((n,i)=>{const d=document.createElement('div');d.className='pill';
d.innerHTML='<b>'+(i<9?'0':'')+(i+1)+'</b><span class="t">'+n+'</span>';
d.onclick=()=>{if(!running&&i<=step)show(i)};pager.appendChild(d)});
layout();
}
function setLang(l){lang=l;localStorage.setItem('grasint_lang',l);applyLang()}
[...document.querySelectorAll('#lang button')].forEach(b=>b.onclick=()=>setLang(b.dataset.l));
function layout(){const kids=[...track.children];
kids.forEach((p,i)=>{p.classList.toggle('cur',i===step);p.hidden=Math.abs(i-step)>1});
const vw=document.querySelector('.viewport').clientWidth;
if(vw>1280){
  const gap=26, peekW=212, curW=Math.min(740,vw*.88);
  const left=(step>0?1:0)*(peekW+gap);
  track.style.transform='translateX('+(vw/2-left-curW/2)+'px)';
}else track.style.transform='';
[...pager.children].forEach((p,i)=>{p.classList.toggle('cur',false);
p.classList.toggle('now',i===step);p.classList.toggle('done',i<step)});
document.getElementById('back').disabled=step===0||running;
const next=document.getElementById('next');
if(step===3){next.textContent=done?t('launch'):(running?t('installing'):t('retry'));
next.disabled=running||(!done&&!started);}
else{next.textContent=t('next');next.disabled=running}
}
function show(i){step=i;layout();if(i===3&&!started)start()}
function go(d){if(d>0){if(step===0)return show(1);if(step===1)return show(2);
if(step===2)return show(3);if(step===3&&done)return openApp();}
if(d<0&&step>0)show(step-1)}
async function pickDir(){const r=await fetch('/api/pickdir',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify({dir:dirEl.value,lang:lang})});
const j=await r.json();if(j.path){dirEl.value=j.path;localStorage.setItem('grasint_dir',j.path)}}
async function start(){started=true;running=true;done=false;layout();
const body={dir:dirEl.value,deps:true,models:document.getElementById('models').classList.contains('on'),threed:document.getElementById('threed').classList.contains('on'),shortcut:document.getElementById('shortcut').classList.contains('on'),lang:lang,keys:{}};
KEYS.forEach(([id])=>{const v=document.getElementById(id).value.trim();if(v)body.keys[id]=v});
localStorage.setItem('grasint_dir',body.dir);
await fetch('/api/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
poll=setInterval(refresh,600)}
async function refresh(){const j=await (await fetch('/api/state')).json();
document.getElementById('log').textContent=j.log.join('\n')||t('log_ready');
const pct=Math.round(j.progress||0);
document.getElementById('bar').style.width=pct+'%';
document.getElementById('pct').textContent=pct+'%';
if(j.running){document.getElementById('instTitle').textContent=t('installing');
document.getElementById('instLead').textContent=t('dont_close')}
if(j.done&&!done){done=true;running=false;started=true;clearInterval(poll);
document.getElementById('instTitle').textContent=t('done_title');
document.getElementById('instLead').textContent=t('done_lead');
document.getElementById('bar').style.width='100%';
document.getElementById('pct').textContent='100%'}layout()}
async function openApp(){await fetch('/api/open',{method:'POST'});window.close()}
fetch('/api/init').then(r=>r.json()).then(j=>{if(!dirEl.value)dirEl.value=j.dir;
if(!localStorage.getItem('grasint_lang')&&j.lang)lang=j.lang;applyLang()});
window.addEventListener('resize',layout);applyLang();
</script></body></html>"""


def _installer_dir_file() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "GRASINT" / "installer_dir"


def saved_install_dir() -> str:
    try:
        return _installer_dir_file().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def saved_lang() -> str:
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
        lang = str(cfg.get("lang") or "en").strip().lower()
        return lang if lang in ("ru", "en") else "en"
    except Exception:  # noqa: BLE001
        return "en"


def remember_install_dir(dest: Path):
    try:
        f = _installer_dir_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(str(dest), encoding="utf-8")
    except OSError:
        pass


def pick_directory(initial: Path, lang: str = "ru") -> str:
    """Native folder picker. Returns the chosen path or an empty string."""
    title = "Choose the GRASINT folder" if lang == "en" else "Куда установить GRASINT"
    start = initial if initial.is_dir() else (initial.parent if initial.parent.is_dir() else Path.home())
    if sys.platform == "win32":
        ps = ("Add-Type -AssemblyName System.Windows.Forms;"
              "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
              f"$d.SelectedPath='{start}';"
              "if($d.ShowDialog() -eq 'OK'){[Console]::Write($d.SelectedPath)}")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                               capture_output=True, text=True, timeout=900)
            return r.stdout.strip()
        except Exception:  # noqa: BLE001
            return ""
    if sys.platform == "darwin":
        script = (f"POSIX path of (choose folder with prompt \"{title}\" "
                  f"default location POSIX file \"{start}\")")
        try:
            r = subprocess.run(["osascript", "-e", script],
                               capture_output=True, text=True, timeout=900)
            return r.stdout.strip().rstrip("/") if r.returncode == 0 else ""
        except Exception:  # noqa: BLE001
            return ""
    for cmd in (["zenity", "--file-selection", "--directory",
                 f"--title={title}", f"--filename={start}/"],
                ["kdialog", "--getexistingdirectory", str(start)]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
            if r.returncode == 0:
                return ""
            if "not found" in (r.stderr or "").lower():
                continue
            return ""
        except FileNotFoundError:
            continue
        except Exception:  # noqa: BLE001
            return ""
    # последний вариант — Tk в отдельном процессе, чтобы не трогать поток сервера
    code = ("import tkinter as tk\n"
            "from tkinter import filedialog\n"
            "r=tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
            f"p=filedialog.askdirectory(initialdir={str(start)!r})\n"
            "print(p or '')\n")
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=900)
        return r.stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def _progress_from(msg, current: float) -> float:
    """Stage-based percentage: release, copy, 3D, deps, weights, finish."""
    text = str(msg)
    def bump(value):
        return max(float(current), float(value))
    if "Скачиваю GRASINT" in text or "Скачиваю последний релиз" in text:
        return bump(5)
    if "Скачиваю" in text and "zip" in text:
        return bump(9)
    if "Копирую" in text:
        return bump(12)
    if "Скачиваю 3D" in text:
        return bump(15)
    if "3D-карта готова" in text:
        return bump(24)
    if "Создаю окружение" in text:
        return bump(30)
    if "Проверяю веса" in text:
        return bump(55)
    if "Все модели уже скачаны" in text:
        return bump(85)
    if text.startswith("["):
        try:
            done, total = text[1:text.index("]")].split("/")
            return bump(55 + 30 * int(done) / max(1, int(total)))
        except (ValueError, IndexError):
            pass
    if "Готово" in text:
        return bump(98)
    return min(95.0, float(current) + 0.7)


class _WebState:
    def __init__(self):
        self.log: list[str] = []
        self.running = False
        self.done = False
        self.launcher = None
        self.progress = 0.0


def run_web():
    import json as _json
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from urllib.parse import urlsplit

    st = _WebState()
    home = str(Path.home() / "GRASINT")

    def host_only(value: str) -> str:
        value = (value or "").strip().lower()
        if value.startswith("["):
            return value[1:].split("]", 1)[0]
        return value.rsplit(":", 1)[0] if value.count(":") == 1 else value

    local_names = ("127.0.0.1", "localhost", "::1")

    class H(BaseHTTPRequestHandler):
        def _local(self) -> bool:
            """Только этот компьютер: loopback-адрес и локальный Host/Origin."""
            peer = (self.client_address or ("",))[0]
            if peer not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                return False
            if host_only(self.headers.get("Host", "")) not in local_names:
                return False
            origin = self.headers.get("Origin") or ""
            if origin and host_only(urlsplit(origin).netloc) not in local_names:
                return False
            return True

        def _json(self, obj, code=200):
            data = _json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self._local():
                return self._json({"error": "forbidden"}, 403)
            if self.path in ("/", "/index.html"):
                data = WEB_HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif self.path == "/api/init":
                self._json({"dir": saved_install_dir() or home, "lang": saved_lang()})
            elif self.path == "/api/state":
                self._json({"log": st.log[-400:], "running": st.running,
                            "done": st.done, "progress": st.progress})
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            if not self._local():
                return self._json({"error": "forbidden"}, 403)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = _json.loads(self.rfile.read(n).decode() or "{}")
            except ValueError:
                body = {}
            if self.path == "/api/pickdir":
                cur = Path(str(body.get("dir") or home)).expanduser()
                lang = str(body.get("lang") or "ru")
                path = pick_directory(cur, lang)
                return self._json({"path": path})
            if self.path == "/api/start":
                raw = str(body.get("dir") or "").strip() or home
                p = Path(raw).expanduser()
                if not p.is_absolute():
                    p = Path.home() / p
                dest = str(p)
                remember_install_dir(p)
                keys = body.get("keys") or {}
                lang = str(body.get("lang") or "ru")
                lang = lang if lang in ("ru", "en") else "ru"
                deps = True
                models = bool(body.get("models", True))
                threed = bool(body.get("threed", True))
                shortcut = bool(body.get("shortcut", True))
                if st.running:
                    return self._json({"ok": False, "error": "уже идёт"})
                st.running = True; st.done = False; st.log.clear(); st.progress = 2.0
                st.log.append("Папка установки: " + str(Path(dest).expanduser()))

                def work():
                    try:
                        def log(m):
                            st.log.append(str(m))
                            st.progress = min(99.0, _progress_from(m, st.progress))
                        _, launcher = install(Path(dest), repo=DEFAULT_REPO,
                                              skip_deps=not deps, models=models, threed=threed,
                                              shortcut=shortcut, log=log)
                        save_keys({"lang": lang})
                        if keys:
                            save_keys(keys); log("Ключи API сохранены.")
                        st.launcher = str(launcher)
                        st.done = True
                        st.progress = 100.0
                    except Exception as e:  # noqa: BLE001
                        st.log.append("Ошибка: " + str(e))
                    finally:
                        st.running = False

                threading.Thread(target=work, daemon=True).start()
                return self._json({"ok": True})
            if self.path == "/api/open":
                if st.launcher:
                    launch_app(Path(st.launcher))
                return self._json({"ok": bool(st.launcher)})
            self._json({"error": "not found"}, 404)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    threading.Timer(0.3, lambda: webbrowser.open(url, new=1, autoraise=True)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--silent", action="store_true")
    ap.add_argument("--tk", action="store_true")
    ap.add_argument("--dir", default=str(Path.home() / "GRASINT"))
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--api", default=DEFAULT_API)
    ap.add_argument("--skip-deps", action="store_true")
    ap.add_argument("--venv", default="")
    ap.add_argument("--no-shortcut", action="store_true")
    ap.add_argument("--no-models", action="store_true")
    ap.add_argument("--no-3d", action="store_true")
    ap.add_argument("--no-keys", action="store_true")
    a = ap.parse_args()
    if not a.silent:
        return gui() if a.tk else run_web()
    install(Path(a.dir), repo=a.repo, api=a.api, skip_deps=a.skip_deps,
            venv=a.venv or None, shortcut=not a.no_shortcut, models=not a.no_models,
            threed=not a.no_3d)
    if not a.no_keys:
        ask_keys_cli()


if __name__ == "__main__":
    main()
