#!/usr/bin/env python3
"""Портативный Chromium (Chrome for Testing) для 3D-карты GRASINT.

Скачивается в каталог данных GRASINT, системные пакеты и другие диски
не затрагиваются. Используется для 3D, потому что Chromium заметно
эффективнее Firefox по CPU/GPU.

    python tools/chromium.py --status
    python tools/chromium.py install
    python tools/chromium.py path
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

JSON_URL = ("https://googlechromelabs.github.io/chrome-for-testing/"
            "last-known-good-versions-with-downloads.json")


def data_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA")
                    or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".local" / "share"
    return base / "GRASINT"


def root() -> Path:
    return data_dir() / "chromium"


def current() -> Path:
    return root() / "current"


def platform_key() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "linux":
        return "linux64"
    if system == "windows":
        return "win64" if "64" in machine else "win32"
    if system == "darwin":
        return "mac-arm64" if machine in ("arm64", "aarch64") else "mac-x64"
    return "linux64"


def executable_name(key: str) -> str:
    if key.startswith("win"):
        return "chrome.exe"
    if key.startswith("mac"):
        return "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
    return "chrome"


def _fix_perms() -> None:
    base = current()
    if not base.is_dir():
        return
    for item in base.rglob("*"):
        if not item.is_file():
            continue
        try:
            mode = item.stat().st_mode
            if mode & 0o111 != 0o111:
                item.chmod(mode | 0o111)
        except OSError:
            pass


def path() -> str:
    exe = current() / executable_name(platform_key())
    if exe.is_file():
        # Распаковка zip не сохраняет права на запуск — чиним один раз,
        # а не при каждом обращении к path().
        if not os.access(exe, os.X_OK):
            _fix_perms()
        return str(exe)
    return ""


def version() -> str:
    try:
        return (root() / "version.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _fetch() -> tuple[str, str]:
    key = platform_key()
    if requests is None:
        raise RuntimeError("нет модуля requests")
    r = requests.get(JSON_URL, timeout=30)
    r.raise_for_status()
    stable = (r.json().get("channels") or {}).get("Stable") or {}
    ver = str(stable.get("version") or "")
    for item in (stable.get("downloads") or {}).get("chrome") or []:
        if item.get("platform") == key:
            return ver, str(item.get("url") or "")
    raise RuntimeError(f"нет сборки Chromium для {key}")


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    root_dir = dest.resolve()
    for name in zf.namelist():
        target = (dest / name).resolve()
        if root_dir != target and root_dir not in target.parents:
            raise ValueError("небезопасный путь в архиве Chromium")
    zf.extractall(dest)


def ensure(progress=None) -> str:
    """Скачать и распаковать Chromium, если его ещё нет. Вернуть путь к exe."""
    found = path()
    if found:
        return found
    ver, url = _fetch()
    root().mkdir(parents=True, exist_ok=True)
    tmp_zip = root() / f".download-{ver}.zip"
    tmp_dir = Path(tempfile.mkdtemp(prefix="grasint-chromium-"))
    try:
        if requests is None:
            raise RuntimeError("нет модуля requests")
        with requests.get(url, stream=True, timeout=60) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            with open(tmp_zip, "wb") as fh:
                for chunk in r.iter_content(1024 * 256):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
        with zipfile.ZipFile(tmp_zip) as zf:
            _safe_extract(zf, tmp_dir)
        targets = [p for p in tmp_dir.iterdir() if p.is_dir()]
        if len(targets) != 1:
            raise RuntimeError("неожиданная структура архива Chromium")
        if current().exists():
            shutil.rmtree(current(), ignore_errors=True)
        shutil.move(str(targets[0]), str(current()))
        (root() / "version.txt").write_text(ver + "\n", encoding="utf-8")
        exe = path()
        if not exe:
            raise RuntimeError("в архиве нет исполняемого файла Chromium")
        try:
            out = subprocess.run([exe, "--version"], capture_output=True,
                                 text=True, timeout=20)
            if ver.split(".")[0] not in (out.stdout + out.stderr):
                raise RuntimeError("Chromium не запускается после распаковки")
        except OSError as exc:
            raise RuntimeError(f"Chromium не запускается: {exc}") from exc
        return exe
    finally:
        try:
            tmp_zip.unlink()
        except OSError:
            pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


def status() -> dict:
    return {
        "path": path(),
        "version": version(),
        "platform": platform_key(),
        "root": str(root()),
        "installed": bool(path()),
    }


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in ("--status", "status"):
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    if len(sys.argv) > 1 and sys.argv[1] == "path":
        p = path()
        if p:
            print(p)
            return 0
        return 1
    try:
        ver, url = _fetch()
        print(f"Chromium {ver}: {url}", flush=True)

        def show(done, total):
            if total:
                print(f"\r{done * 100 // total}%", end="", flush=True)

        exe = ensure(show)
        print(f"\nготово: {exe}")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
