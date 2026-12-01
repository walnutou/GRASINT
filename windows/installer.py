#!/usr/bin/env python3
"""GRASINT Windows installer.

Does the same as the official installer.py (downloads the release archive from
GitHub Releases, verifies SHA-256 and the Ed25519 signature, unpacks it,
creates .venv with PyTorch CPU and the dependencies, makes shortcuts), and in
addition applies the Windows compatibility patches to the unpacked sources:

* app.py   - show the main window on Windows with customtkinter 6.x
             (CTk 6 keeps it withdrawn if withdraw() was called before the
             first map; we update() + deiconify() before mainloop()).
* app.py   - mouse wheel scrolls a sensible distance and the scrollbar drag
             is coalesced to ~60 fps instead of redrawing for every event.
* install.py - non-UTF-8 console (cp1251/cp866) no longer crashes on "→".
* requirements.txt - pin customtkinter 6.0.0 (ui/map_page.py uses a private
             CTk method that does not exist in 5.2.x).

Usage:
    install.exe                  install to %USERPROFILE%\\GRASINT
    install.exe --dir D:\\Apps\\GRASINT
    install.exe --models         also download all neural-network weights (~7 GB)
    install.exe --patch-only DIR patch an already installed copy
    install.exe --repo owner/name --api https://api.github.com
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_REPO = "walnutou/GRASINT"
DEFAULT_API = "https://api.github.com"
PUBKEY_B64 = "byrveAymFz8EAaAOlAzBVRKZMueFNH9D6G2WO55ci4c="
SKIP = {".git", ".venv", ".opencode", "__pycache__", "cache", "history", "logs",
        "reports", "dist", "build", ".ruff_cache", "backups", "runs"}
MIN_PY = (3, 10)
MAX_PY = (3, 15)
CFLAGS = {"creationflags": 0x08000000} if os.name == "nt" else {}


try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass


def log(msg=""):
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        enc = (getattr(sys.stdout, "encoding", None) or "utf-8")
        print(str(msg).encode(enc, "replace").decode(enc, "replace"), flush=True)


# --------------------------------------------------------------------------- #
# python discovery
# --------------------------------------------------------------------------- #
def _probe(cmd):
    try:
        r = subprocess.run(cmd + ["-c", "import sys, tkinter; print('%d.%d' % sys.version_info[:2])"],
                           capture_output=True, text=True, timeout=30, **CFLAGS)
        if r.returncode != 0:
            return None
        ver = tuple(int(x) for x in r.stdout.strip().split("."))
        if MIN_PY <= ver < MAX_PY:
            return cmd
    except Exception:
        pass
    return None


def find_python():
    for cmd in (["py", "-3.12"], ["py", "-3.11"], ["py", "-3.10"], ["py", "-3"],
                ["python"], ["python3"]):
        found = _probe(cmd)
        if found:
            return found
    return None


# --------------------------------------------------------------------------- #
# release download
# --------------------------------------------------------------------------- #
def http_json(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-windows-installer"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_release(repo, api):
    log(f"Смотрю последний релиз {repo}…")
    doc = http_json(f"{api.rstrip('/')}/repos/{repo}/releases/latest")
    assets = doc.get("assets") or []
    zips = [a for a in assets if str(a.get("name", "")).lower().endswith(".zip")
            and not str(a.get("name", "")).lower().endswith(".sig")]
    if not zips:
        raise SystemExit("В релизе нет zip-архива.")
    asset = (next((a for a in zips if "win" in a["name"].lower()), None)
             or next((a for a in zips if "linux" in a["name"].lower()), None)
             or zips[0])
    name = asset["name"]
    digest = str(asset.get("digest") or "")
    if not digest.lower().startswith("sha256:"):
        raise SystemExit("В релизе нет SHA-256 — установка отменена.")
    expected = digest.split(":", 1)[1].lower()
    log(f"Скачиваю {name} ({int(asset.get('size') or 0) // 1048576} МБ)…")
    tmp = Path(tempfile.mkdtemp(prefix="grasint-win-"))
    zip_path = tmp / "app.zip"
    _download(asset["browser_download_url"], zip_path)
    got = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    if got != expected:
        shutil.rmtree(tmp, ignore_errors=True)
        raise SystemExit("SHA-256 не совпал — установка отменена.")
    log("SHA-256 совпал.")
    _verify_sig(assets, name, zip_path)
    return zip_path, doc.get("tag_name") or "", tmp


def _download(url, out):
    for attempt in range(6):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-windows-installer"})
            with urllib.request.urlopen(req, timeout=120) as r, out.open("wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                last = 0.0
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if now - last > 1:
                        last = now
                        pct = f"{done * 100 // total}%" if total else f"{done // 1048576} МБ"
                        log(f"  {pct}")
            return out
        except Exception as e:  # noqa: BLE001
            log(f"  сбой загрузки ({type(e).__name__}: {e}), попытка {attempt + 2}/6")
            time.sleep(3)
    raise SystemExit("Не удалось скачать архив.")


def _verify_sig(assets, name, zip_path):
    sig = next((a for a in assets if a.get("name") == name + ".sig"), None)
    if sig is None:
        log("Подписи .sig нет — пропускаю проверку Ed25519.")
        return
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        sig_path = zip_path.with_suffix(zip_path.suffix + ".sig")
        _download(sig["browser_download_url"], sig_path)
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBKEY_B64))
        key.verify(sig_path.read_bytes(), zip_path.read_bytes())
        log("Подпись Ed25519 совпала.")
    except InvalidSignature:
        raise SystemExit("Подпись Ed25519 не совпала — установка отменена.")
    except ImportError:
        log("Модуль cryptography недоступен — проверка подписи пропущена.")


# --------------------------------------------------------------------------- #
# unpack / patch
# --------------------------------------------------------------------------- #
SKIP_FILES = {".grasint-version", "install.exe", "installer.py",
              "install_windows.py", "installer_gui.py", "build_installer.ps1",
              "build_grasint.ps1", "SHA256SUMS", "sha256sums.txt"}


def copy_tree(root: Path, dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    for item in root.iterdir():
        if item.name in SKIP or item.name in SKIP_FILES or item.suffix == ".zip":
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(*SKIP, "*.pyc"))
        else:
            shutil.copy2(item, target)
    log(f"Исходники скопированы в {dest}")


def unpack(zip_path, dest):
    tmp = Path(tempfile.mkdtemp(prefix="grasint-src-"))
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(tmp)
    root = tmp
    if not (root / "app.py").is_file():
        dirs = [p for p in root.iterdir() if p.is_dir()]
        if len(dirs) == 1 and (dirs[0] / "app.py").is_file():
            root = dirs[0]
    if not (root / "app.py").is_file():
        raise SystemExit("В архиве нет app.py.")
    copy_tree(root, dest)
    shutil.rmtree(tmp, ignore_errors=True)


def local_source():
    """Папка рядом с install.exe / installer.py, если в ней лежит приложение."""
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) \
        else Path(__file__).resolve().parent
    return base if (base / "app.py").is_file() and (base / "core").is_dir() else None


def _replace(text, old, new, what):
    if new in text:
        log(f"  {what}: уже применено")
        return text
    if old not in text:
        log(f"  ВНИМАНИЕ: {what}: фрагмент не найден — пропускаю")
        return text
    return text.replace(old, new, 1)


def patch_tree(dest: Path):
    # --- app.py ----------------------------------------------------------- #
    app = (dest / "app.py").read_text(encoding="utf-8")

    app = _replace(
        app,
        "        App().mainloop()\n",
        "        _win = App()\n"
        "        _win.update()\n"
        "        _win.deiconify()\n"
        "        _win.mainloop()\n",
        "app.py: показ окна при customtkinter 6.x",
    )

    app = _replace(
        app,
        "        try:\n"
        "            sf._parent_canvas.yview_scroll(step * 3, \"units\")\n"
        "        except Exception:  # noqa: BLE001\n"
        "            pass\n",
        "        try:\n"
        "            _c = sf._parent_canvas\n"
        "            _inc = int(float(_c.cget(\"yscrollincrement\")) or 0)\n"
        "            _px = max(48, min(96, int(max(1, _c.winfo_height()) * 0.10)))\n"
        "            _units = max(1, _px // _inc) if _inc > 0 else 1\n"
        "            _c.yview_scroll(step * _units, \"units\")\n"
        "            _c.update_idletasks()\n"
        "        except Exception:  # noqa: BLE001\n"
        "            pass\n"
        "        return \"break\"\n",
        "app.py: скорость колеса",
    )

    throttle = (
        "    def _install_scroll_throttle(self, sf):\n"
        "        \"\"\"Скроллбар: склеиваем частые перетаскивания в один кадр (~60 fps).\"\"\"\n"
        "        canvas = getattr(sf, \"_parent_canvas\", None)\n"
        "        bar = getattr(sf, \"_scrollbar\", None)\n"
        "        if canvas is None or bar is None:\n"
        "            return\n"
        "        orig = canvas.yview\n"
        "        state = {\"args\": None, \"job\": None}\n"
        "        def _apply():\n"
        "            state[\"job\"] = None\n"
        "            args = state[\"args\"]\n"
        "            state[\"args\"] = None\n"
        "            if args is not None:\n"
        "                try:\n"
        "                    orig(*args)\n"
        "                    canvas.update_idletasks()\n"
        "                except Exception:  # noqa: BLE001\n"
        "                    pass\n"
        "        def _command(*args):\n"
        "            if not args:\n"
        "                return orig()\n"
        "            state[\"args\"] = args\n"
        "            if state[\"job\"] is None:\n"
        "                state[\"job\"] = canvas.after(16, _apply)\n"
        "        try:\n"
        "            bar.configure(command=_command)\n"
        "        except Exception:  # noqa: BLE001\n"
        "            pass\n"
        "\n"
        "    def _on_wheel(self, event):\n"
    )
    app = _replace(app, "    def _on_wheel(self, event):\n", throttle,
                   "app.py: троттлинг скроллбара")

    app = _replace(
        app,
        "        self.overlays = OverlayManager(self)\n",
        "        for _pg in self.pages.values():\n"
        "            _sf = getattr(_pg, \"sf\", None)\n"
        "            if _sf is not None:\n"
        "                self._install_scroll_throttle(_sf)\n"
        "        self.overlays = OverlayManager(self)\n",
        "app.py: подключение троттлинга",
    )
    (dest / "app.py").write_text(app, encoding="utf-8")

    # --- install.py ------------------------------------------------------- #
    inst = (dest / "install.py").read_text(encoding="utf-8")
    inst = _replace(
        inst,
        "ROOT = Path(__file__).resolve().parent\n",
        "try:\n"
        "    sys.stdout.reconfigure(errors=\"replace\")\n"
        "    sys.stderr.reconfigure(errors=\"replace\")\n"
        "except Exception:  # noqa: BLE001\n"
        "    pass\n"
        "\n"
        "ROOT = Path(__file__).resolve().parent\n",
        "install.py: кодировка консоли Windows",
    )
    (dest / "install.py").write_text(inst, encoding="utf-8")

    # --- requirements.txt ------------------------------------------------- #
    req = (dest / "requirements.txt").read_text(encoding="utf-8")
    req = _replace(req, "customtkinter>=5.2,<7", "customtkinter==6.0.0",
                   "requirements.txt: версия customtkinter")
    (dest / "requirements.txt").write_text(req, encoding="utf-8")

    # --- core/updates.py: выбирать windows-архив на Windows ---------------- #
    upd_path = dest / "core" / "updates.py"
    if upd_path.is_file():
        upd = upd_path.read_text(encoding="utf-8")
        upd = _replace(
            upd,
            '    asset = next((a for a in assets if str(a.get("name", "")).endswith(("-linux.zip", ".zip"))), None)\n',
            "    import os as _os\n"
            '    _suf = ("-windows.zip", "-linux.zip") if _os.name == "nt" else ("-linux.zip", "-windows.zip")\n'
            '    asset = next((a for a in assets if str(a.get("name", "")).lower().endswith(_suf)), None)\n',
            "core/updates.py: выбор архива под ОС",
        )
        upd_path.write_text(upd, encoding="utf-8")
    log("Патчи Windows применены.")


# --------------------------------------------------------------------------- #
# install steps
# --------------------------------------------------------------------------- #
def _stream(cmd, cwd, log):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([str(c) for c in cmd], cwd=str(cwd), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", bufsize=1,
                            **CFLAGS)
    for line in proc.stdout:
        log(line.rstrip())
    return proc.wait()


def ensure_deps(dest: Path, python_cmd, log=log):
    log("Ставлю зависимости (venv + PyTorch CPU + библиотеки)…")
    rc = _stream(python_cmd + ["install.py"], dest, log)
    venv_py = dest / ".venv" / "Scripts" / "python.exe"
    if rc != 0 or not venv_py.is_file():
        raise RuntimeError("Зависимости не установились — смотрите лог выше.")
    return venv_py


def make_ico(dest: Path, venv_py: Path):
    png = dest / "assets" / "grasint_icon.png"
    ico = dest / "assets" / "grasint.ico"
    # Готовый .ico уже содержит отдельно прорисованные 16–64 px: не
    # пересобираем его из одного PNG, иначе мелкий значок снова мылится.
    if ico.is_file() and ico.stat().st_size > 1024:
        return ico
    if not png.is_file():
        return None
    code = ("from PIL import Image; im=Image.open(r'%s').convert('RGBA'); "
            "im.save(r'%s', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"
            % (png, ico))
    try:
        subprocess.run([str(venv_py), "-c", code], check=True, cwd=str(dest), **CFLAGS)
        return ico
    except Exception:
        return None


def make_launcher(dest: Path, venv_py: Path):
    launcher = dest / "launcher.bat"
    launcher.write_text(
        "@echo off\r\n"
        f'"{venv_py.with_name("pythonw.exe")}" "{dest / "app.py"}" %*\r\n',
        encoding="ascii")
    return launcher


def make_exe_shortcuts(dest: Path):
    """Ярлыки прямо на готовый GRASINT.exe (портативная установка)."""
    exe = dest / "GRASINT.exe"
    lnks = [
        Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "GRASINT.lnk",
        _desktop() / "GRASINT.lnk",
    ]
    ps = ["$w=New-Object -ComObject WScript.Shell"]
    for lnk in lnks:
        lnk.parent.mkdir(parents=True, exist_ok=True)
        ps.append(f"$s=$w.CreateShortcut('{lnk}')")
        ps.append(f"$s.TargetPath='{exe}'")
        ps.append(f"$s.WorkingDirectory='{dest}'")
        ps.append(f"$s.IconLocation='{exe},0'")
        ps.append("$s.Description='GRASINT - определение места съёмки'")
        ps.append("$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ";".join(ps)],
                   check=False, **CFLAGS)
    return lnks


PORTABLE_README = """GRASINT — Windows

УСТАНОВКА
Программа уже установлена. Запуск: GRASINT.exe с рабочего стола или из «Пуска».
Папка портативная: её можно скопировать целиком на другой диск или флешку.

ВЕСА МОДЕЛЕЙ (~7 ГБ)
Скачиваются в самой программе: Настройки → Download for work
(или автоматически при первом анализе).

3D-КАРТА
Уже внутри GRASINT.exe; интернет нужен только для подгрузки домов.

ОБНОВЛЕНИЕ
Скачайте новый установщик и поставьте поверх: настройки и ключи
в %APPDATA%\\GRASINT не затрагиваются.

УДАЛЕНИЕ
Удалите папку с программой и ярлыки. Настройки — %APPDATA%\\GRASINT.
"""


UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\GRASINT"

UNINSTALL_PS1 = r"""$ErrorActionPreference = 'SilentlyContinue'
$dest = Split-Path -Parent $MyInvocation.MyCommand.Path
Get-Process GRASINT -ErrorAction SilentlyContinue | Stop-Process -Force
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -like "*$dest*app.py*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
Remove-Item (Join-Path $env:USERPROFILE 'Desktop\GRASINT.lnk') -Force
Remove-Item (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\GRASINT.lnk') -Force
Remove-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\GRASINT' -Recurse -Force
for ($i = 0; $i -lt 10; $i++) {
    if (-not (Test-Path -LiteralPath $dest)) { break }
    Remove-Item -LiteralPath $dest -Recurse -Force
    Start-Sleep -Seconds 1
}
if (Test-Path -LiteralPath $dest) {
    $script = "Start-Sleep -Seconds 2; Remove-Item -LiteralPath '$dest' -Recurse -Force"
    Start-Process powershell -WindowStyle Hidden -ArgumentList '-NoProfile','-Command',$script
}
"""


def _app_version() -> str:
    here = Path(__file__).resolve().parent
    candidates = [
        here / "core" / "version.py",
        Path(getattr(sys, "_MEIPASS", here)) / "appsrc" / "core" / "version.py",
        here / "appsrc" / "core" / "version.py",
    ]
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        found = re.search(r'__version__\s*=\s*"([^"]+)"', text)
        if found:
            return found.group(1)
    return "1.0.4"


def register_uninstall(dest: Path) -> None:
    """Запись в «Установка и удаление программ» (HKCU, без прав админа)."""
    if os.name != "nt":
        return
    dest = Path(dest).resolve()
    uninstall = dest / "uninstall.ps1"
    try:
        uninstall.write_text(UNINSTALL_PS1, encoding="utf-8")
    except OSError:
        return
    version = _app_version()
    command = (f'powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass '
               f'-File "{uninstall}"')
    try:
        import winreg

        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
        strings = {
            "DisplayName": f"GRASINT {version}",
            "DisplayVersion": version,
            "Publisher": "walnutou",
            "DisplayIcon": str(dest / "GRASINT.exe"),
            "InstallLocation": str(dest),
            "UninstallString": command,
            "QuietUninstallString": command,
        }
        for name, value in strings.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        size_kb = 0
        for root, _dirs, files in os.walk(dest):
            for fname in files:
                try:
                    size_kb += os.path.getsize(os.path.join(root, fname)) // 1024
                except OSError:
                    pass
        winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, size_kb)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.CloseKey(key)
    except Exception:  # noqa: BLE001
        pass


def install_portable(dest: Path, payload: Path, *, models=True, shortcuts=True,
                     three_d=True, progress=lambda p, m: None, log=log):
    """Установка готового GRASINT.exe из встроенного payload (без venv и Python)."""
    dest = Path(dest).expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)
    total = max(1, payload.stat().st_size)
    tmp = dest / "GRASINT.exe.part"
    done = 0
    last = -1
    log("Копирую готовую программу со всеми библиотеками и 3D-картой…")
    with payload.open("rb") as fin, tmp.open("wb") as fout:
        while True:
            chunk = fin.read(1024 * 1024)
            if not chunk:
                break
            fout.write(chunk)
            done += len(chunk)
            pct = 5 + int(82 * done / total)
            if pct != last:
                last = pct
                progress(pct, "")
    tmp.replace(dest / "GRASINT.exe")
    log("Скопировано: " + str(dest / "GRASINT.exe"))
    (dest / "README-Windows.txt").write_text(PORTABLE_README, encoding="utf-8")
    register_uninstall(dest)
    if models:
        progress(60, "Скачиваю веса моделей (~7 ГБ)…")
        log("Скачиваю веса моделей (~7 ГБ, это надолго)…")
        log_path = dest / "models.log"
        try:
            if log_path.exists():
                log_path.unlink()
        except OSError:
            pass
        try:
            proc = subprocess.Popen(
                [str(dest / "GRASINT.exe"), "--download-models", "--log", str(log_path)],
                cwd=str(dest),
                env={**os.environ, "HF_HUB_DISABLE_XET": "1"},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            while proc.poll() is None:
                time.sleep(2)
                try:
                    text = log_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                lines = [ln for ln in text.splitlines() if ln.strip()]
                if not lines:
                    continue
                last = lines[-1]
                found = re.search(r"\[(\d+)/(\d+)\]", last)
                if found:
                    total = max(1, int(found.group(2)))
                    progress(60 + int(32 * int(found.group(1)) / total), last[:140])
                else:
                    progress(60, last[:140])
            proc.wait()
            try:
                finished = "DONE" in log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                finished = False
            log("Веса моделей скачаны." if finished
                else "Модели: часть не скачалась, подробности в models.log")
        except Exception as exc:  # noqa: BLE001
            log("Модели не скачались: " + str(exc)[:160])
    else:
        log("Веса моделей не скачивались — их можно загрузить в программе: "
            "Настройки → Download for work.")
    if shortcuts:
        progress(94, "Создаю ярлыки")
        for lnk in make_exe_shortcuts(dest):
            log("Ярлык: " + str(lnk))
    log("3D-карта уже внутри программы.")
    progress(97, "Готово")
    return dest / "GRASINT.exe"


def make_shortcuts(dest: Path, venv_py: Path, icon):
    """Ярлыки запускают pythonw.exe app.py напрямую — без окна консоли."""
    pyw = Path(venv_py).with_name("pythonw.exe")
    app = dest / "app.py"
    lnks = [
        Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "GRASINT.lnk",
        _desktop() / "GRASINT.lnk",
    ]
    ps = ["$w=New-Object -ComObject WScript.Shell"]
    for lnk in lnks:
        lnk.parent.mkdir(parents=True, exist_ok=True)
        ps.append(f"$s=$w.CreateShortcut('{lnk}')")
        ps.append(f"$s.TargetPath='{pyw}'")
        ps.append(f"$s.Arguments='\"{app}\"'")
        ps.append(f"$s.WorkingDirectory='{dest}'")
        if icon and Path(icon).is_file():
            ps.append(f"$s.IconLocation='{icon}'")
        ps.append("$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ";".join(ps)], check=False, **CFLAGS)
    return lnks


def _desktop() -> Path:
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "[Environment]::GetFolderPath('Desktop')"],
                           capture_output=True, text=True, timeout=30, **CFLAGS)
        if r.stdout.strip():
            return Path(r.stdout.strip())
    except Exception:
        pass
    return Path.home() / "Desktop"


def install_models(dest: Path, venv_py: Path, log=log):
    log("Скачиваю веса моделей (~7 ГБ, это надолго)…")
    code = ("import sys; sys.path.insert(0, r'%s'); "
            "from core.models_install import download_all; "
            "r=download_all(); print(r); "
            "from core.geoclip import GeoCLIPLocator; "
            "GeoCLIPLocator(None, device='cpu').load(); print('GeoCLIP готов'); "
            "sys.exit(0 if not r['failed'] else 1)" % dest)
    _stream([str(venv_py), "-u", "-c", code], dest, log)


def fetch_3d_asset(repo: str, dest: Path, log=log, api: str = DEFAULT_API) -> bool:
    """Скачивает необязательный архив 3D-карты Streets GL из последнего релиза."""
    target = dest / "assets" / "streets-gl"
    if (target / "index.html").is_file():
        log("3D-карта уже на месте.")
        return True
    try:
        url = f"{api.rstrip('/')}/repos/{repo}/releases/latest"
        req = urllib.request.Request(url, headers={"User-Agent": "GRASINT-installer"})
        with urllib.request.urlopen(req, timeout=30) as r:
            doc = json.loads(r.read().decode("utf-8"))
        asset = next((a for a in (doc.get("assets") or [])
                      if str(a.get("name", "")) == "streets-gl.zip"), None)
        if asset is None:
            log("3D-карта: в релизе нет streets-gl.zip — пропускаю.")
            return False
        log("Скачиваю 3D-карту Streets GL (~100 МБ)…")
        tmp = dest / ".streets-gl.zip.part"
        _download(asset["browser_download_url"], tmp)
        digest = str(asset.get("digest") or "")
        if digest.lower().startswith("sha256:"):
            got = hashlib.sha256(tmp.read_bytes()).hexdigest()
            if got != digest.split(":", 1)[1].lower():
                tmp.unlink(missing_ok=True)
                log("3D-карта: SHA-256 не совпал — пропускаю.")
                return False
        target_root = (dest / "assets").resolve()
        target_root.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(tmp) as z:
            for name in z.namelist():
                out = (target_root / name).resolve()
                if target_root != out and target_root not in out.parents:
                    raise ValueError("небезопасный путь в архиве 3D-карты")
            z.extractall(target_root)
        tmp.unlink(missing_ok=True)
        ok = (target / "index.html").is_file()
        log("3D-карта установлена." if ok else "3D-карта: в архиве нет папки streets-gl.")
        return ok
    except Exception as e:  # noqa: BLE001
        log("3D-карта не установилась: " + str(e)[:160])
        return False


def install_source(src: Path, dest: Path, *, models=True, shortcuts=True, three_d=True,
                   progress=lambda p, m: None, log=log):
    """Установка из локальной папки с исходниками (встроенной в install.exe)."""
    src = src.resolve()
    dest = dest.expanduser().resolve()
    progress(4, "Копирую приложение")
    if src != dest:
        copy_tree(src, dest)
    patch_tree(dest)
    try:
        ver = re.search(r'__version__\s*=\s*"([^"]+)"',
                        (dest / "core" / "version.py").read_text(encoding="utf-8")).group(1)
    except Exception:
        ver = "0.0.0"
    (dest / ".grasint-version").write_text(ver + "\n", encoding="utf-8")

    progress(8, "Ищу Python 3.10–3.14 с tkinter")
    python_cmd = find_python()
    if not python_cmd:
        raise RuntimeError("Не найден Python 3.10–3.14 с tkinter. Установите Python с python.org "
                           "и отметьте «tcl/tk».")
    log("Системный Python: " + " ".join(python_cmd))

    progress(12, "Создаю .venv и ставлю PyTorch и библиотеки")
    venv_py = ensure_deps(dest, python_cmd, log)

    progress(78, "Создаю ярлыки")
    icon = make_ico(dest, venv_py)
    launcher = make_launcher(dest, venv_py)
    if shortcuts:
        for lnk in make_shortcuts(dest, venv_py, icon):
            log("Ярлык: " + str(lnk))
    else:
        log("Ярлыки не создавались.")

    if three_d:
        progress(88, "Скачиваю 3D-карту (~100 МБ)")
        fetch_3d_asset(DEFAULT_REPO, dest, log)

    if models:
        progress(92, "Скачиваю веса моделей (~7 ГБ)")
        install_models(dest, venv_py, log)

    progress(100, "Готово")
    return venv_py, launcher


def install(dest: Path, repo: str, api: str, models: bool,
            deps: bool = True, shortcuts: bool = True):
    dest = dest.expanduser().resolve()
    src = local_source()
    if src is not None:
        log(f"Использую исходники рядом с установщиком: {src}")
        if src.resolve() != dest.resolve():
            copy_tree(src, dest)
        try:
            ver = re.search(r'__version__\s*=\s*"([^"]+)"',
                            (src / "core" / "version.py").read_text(encoding="utf-8")).group(1)
        except Exception:
            ver = "0.0.0"
    else:
        zip_path, tag, tmp = fetch_release(repo, api)
        try:
            unpack(zip_path, dest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        ver = str(tag).lstrip("vV")
    patch_tree(dest)
    (dest / ".grasint-version").write_text(ver + "\n", encoding="utf-8")

    if not deps:
        log("Зависимости пропущены (--no-deps).")
        return
    python_cmd = find_python()
    if not python_cmd:
        raise SystemExit("Не найден Python 3.10–3.14 с tkinter. Установите Python с python.org "
                         "и отметьте «tcl/tk».")
    log(f"Системный Python: {' '.join(python_cmd)}")
    venv_py = ensure_deps(dest, python_cmd)

    if shortcuts:
        icon = make_ico(dest, venv_py)
        launcher = make_launcher(dest, venv_py)
        lnks = make_shortcuts(dest, venv_py, icon)
        for lnk in lnks:
            log(f"Ярлык: {lnk}")
    else:
        make_launcher(dest, venv_py)
        log("Ярлыки не создавались (--no-shortcut).")

    if models:
        install_models(dest, venv_py)
    else:
        log("\nМодели не скачаны (--no-models). Это можно сделать в приложении: "
            "Settings -> Download for work.")

    register_uninstall(dest)
    log("\nГотово. Запуск: " + str(dest / "launcher.bat"))
    log("ExifTool (необязательно): положите exiftool.exe в папку tools/.")


def patch_only(dest: Path):
    dest = dest.expanduser().resolve()
    if not (dest / "app.py").is_file():
        raise SystemExit(f"{dest} не похож на папку GRASINT.")
    patch_tree(dest)
    log("Готово.")


def main():
    ap = argparse.ArgumentParser(description="GRASINT Windows installer")
    ap.add_argument("--dir", default=str(Path.home() / "GRASINT"))
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--api", default=DEFAULT_API)
    ap.add_argument("--no-models", action="store_true", help="не скачивать веса моделей (~7 ГБ)")
    ap.add_argument("--models", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--no-deps", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--no-shortcut", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--patch-only", metavar="DIR", help="только применить патчи к папке")
    a = ap.parse_args()
    if a.patch_only:
        patch_only(Path(a.patch_only))
        return
    install(Path(a.dir), a.repo, a.api, not a.no_models,
            deps=not a.no_deps, shortcuts=not a.no_shortcut)


if __name__ == "__main__":
    main()
