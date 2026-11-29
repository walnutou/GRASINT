#!/usr/bin/env python3
"""Запуск Firefox с аппаратным GPU для 3D-карты GRASINT.

На Linux-ноутбуках с Intel + NVIDIA Firefox по умолчанию часто рендерит
WebGL на встроенной графике. Этот запуск использует отдельный профиль
(в каталоге данных GRASINT) и PRIME-offload на NVIDIA.

    python tools/firefox_gpu.py --status
    python tools/firefox_gpu.py http://127.0.0.1:PORT/
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PREFS = [
    ("webgl.force-enabled", "true"),
    ("webgl.disabled", "false"),
    ("webgl.enable-webgl2", "true"),
    ("gfx.webrender.all", "true"),
    ("gfx.webrender.software", "false"),
    # Эти два префа ломали PRIME-offload на X11/EGL: Firefox выбирал
    # встроенную Intel и рисовал карту на CPU. Явно выключаем.
    ("gfx.x11-egl.force-enabled", "false"),
    ("layers.acceleration.force-enabled", "false"),
    ("browser.aboutwelcome.enabled", "false"),
    ("browser.startup.page", "0"),
    ("browser.newtabpage.enabled", "false"),
    ("browser.shell.checkDefaultBrowser", "false"),
    ("datareporting.policy.dataSubmissionEnabled", "false"),
    ("toolkit.telemetry.reportingpolicy.firstRun", "false"),
    ("browser.sessionstore.resume_from_crash", "false"),
]


def data_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA")
                    or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".local" / "share"
    return base / "GRASINT"


PROFILE = data_dir() / "firefox-profile"


def firefox_path() -> str:
    found = shutil.which("firefox")
    if found:
        return found
    if os.name == "nt":
        for base in (os.environ.get("PROGRAMFILES"),
                     os.environ.get("PROGRAMFILES(X86)"),
                     os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            p = Path(base) / "Mozilla Firefox" / "firefox.exe"
            if p.is_file():
                return str(p)
    elif sys.platform == "darwin":
        p = Path("/Applications/Firefox.app/Contents/MacOS/firefox")
        if p.is_file():
            return str(p)
    return ""


def has_nvidia() -> bool:
    if sys.platform.startswith("linux"):
        return (Path("/proc/driver/nvidia/version").exists()
                or shutil.which("nvidia-smi") is not None)
    if os.name == "nt":
        return shutil.which("nvidia-smi") is not None
    return False


def is_wayland() -> bool:
    return sys.platform.startswith("linux") and (
        "wayland" in os.environ.get("XDG_SESSION_TYPE", "").lower()
        or bool(os.environ.get("WAYLAND_DISPLAY")))


def default_is_firefox() -> bool:
    if not sys.platform.startswith("linux"):
        return bool(firefox_path())
    for cmd in (["xdg-settings", "get", "default-web-browser"],
                ["gio", "mime", "x-scheme-handler/http"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True,
                                 timeout=3).stdout.lower()
            if "firefox" in out:
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def should_use() -> bool:
    mode = os.environ.get("GRASINT_MAP_BROWSER", "").strip().lower()
    if mode == "default":
        return False
    if mode == "firefox":
        return True
    return default_is_firefox()


def write_prefs() -> Path:
    PROFILE.mkdir(parents=True, exist_ok=True)
    path = PROFILE / "user.js"
    text = "\n".join(f'user_pref("{key}", {value});' for key, value in PREFS)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def launch_env() -> dict:
    env = os.environ.copy()
    if sys.platform.startswith("linux"):
        if has_nvidia():
            env.update({
                "__NV_PRIME_RENDER_OFFLOAD": "1",
                "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
                "MOZ_X11_EGL": "1",
                "MOZ_ENABLE_WAYLAND": "0",
                "GDK_BACKEND": "x11",
            })
        else:
            env.setdefault("MOZ_ENABLE_WAYLAND", "1")
            env.setdefault("GDK_BACKEND", "wayland")
    return env


def _lock_pid() -> int | None:
    try:
        target = os.readlink(PROFILE / "lock")
        return int(str(target).rsplit("+", 1)[1])
    except (OSError, ValueError, IndexError):
        return None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def open_url(url: str, force: bool = False) -> bool:
    if not force and not should_use():
        return False
    firefox = firefox_path()
    if not firefox:
        return False
    write_prefs()
    env = launch_env()
    pid = _lock_pid()
    lock = PROFILE / "lock"
    # lock — симлинк на несуществующий путь, exists() его не видит
    locked = lock.is_symlink() or lock.exists()
    if locked and pid and _alive(pid):
        # Уже открыто наше окно — просто новая вкладка в нём.
        cmd = [firefox, "--profile", str(PROFILE), "--new-tab", url]
    else:
        if locked:
            try:
                (PROFILE / "lock").unlink()
            except OSError:
                pass
        cmd = [firefox, "--new-instance", "--profile", str(PROFILE), url]
    try:
        subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except Exception:  # noqa: BLE001
        return False


def status() -> dict:
    env = launch_env()
    return {
        "profile": str(PROFILE),
        "profile_exists": PROFILE.is_dir(),
        "firefox": firefox_path(),
        "nvidia": has_nvidia(),
        "wayland": is_wayland(),
        "default_is_firefox": default_is_firefox(),
        "should_use": should_use(),
        "env": {k: env[k] for k in
                ("__NV_PRIME_RENDER_OFFLOAD", "__GLX_VENDOR_LIBRARY_NAME",
                 "MOZ_X11_EGL", "MOZ_ENABLE_WAYLAND", "GDK_BACKEND")
                if k in env},
    }


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in ("--status", "status"):
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    url = sys.argv[1] if len(sys.argv) > 1 else "about:blank"
    ok = open_url(url)
    print(json.dumps({"opened": ok, **status()}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
