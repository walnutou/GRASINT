#!/usr/bin/env python3
"""Автоматический выбор браузера и GPU-настроек для 3D-карты GRASINT.

При открытии карты GRASINT запускает не «какой попало» браузер, а лучший
доступный вариант:

* встроенный Chromium (скачивается установщиком в каталог данных GRASINT);
* системный Chromium/Chrome/Edge/Brave — отдельный профиль с GPU-флагами;
* Firefox — только если Chromium недоступен;
* если ничего не найдено — браузер по умолчанию.

Chromium выбран основным, потому что он заметно эффективнее Firefox:
карта на нём идёт плавно без нагрузки на процессор и без ручной
оптимизации.

    python tools/map_browser.py --status
    python tools/map_browser.py http://127.0.0.1:PORT/

Принудительный выбор: GRASINT_MAP_BROWSER=auto|chromium|firefox|default
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import chromium as bundled_chromium  # noqa: E402
from tools import firefox_gpu  # noqa: E402


def os_name() -> str:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def data_dir() -> Path:
    if os_name() == "windows":
        base = Path(os.environ.get("LOCALAPPDATA")
                    or Path.home() / "AppData" / "Local")
    elif os_name() == "macos":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".local" / "share"
    return base / "GRASINT"


def chromium_profile() -> Path:
    return data_dir() / "chromium-profile"


def has_nvidia() -> bool:
    return firefox_gpu.has_nvidia()


def detect_browsers() -> list[dict]:
    out: list[dict] = []

    bundled = bundled_chromium.path()
    if bundled:
        out.append({"kind": "chromium", "name": "Chromium (GRASINT)",
                    "path": bundled, "bundled": True})

    def add(kind: str, name: str, path: str | Path) -> None:
        p = str(path)
        if p and Path(p).exists() and all(b["path"] != p for b in out):
            out.append({"kind": kind, "name": name, "path": p})

    ff = firefox_gpu.firefox_path()
    if ff:
        add("firefox", "Firefox", ff)

    if os_name() == "windows":
        bases = [os.environ.get("PROGRAMFILES"),
                 os.environ.get("PROGRAMFILES(X86)"),
                 os.environ.get("LOCALAPPDATA")]
        rels = [
            ("Google\\Chrome\\Application\\chrome.exe", "Chrome"),
            ("Microsoft\\Edge\\Application\\msedge.exe", "Edge"),
            ("BraveSoftware\\Brave-Browser\\Application\\brave.exe", "Brave"),
            ("Programs\\Opera\\opera.exe", "Opera"),
        ]
        # Сначала Chrome во всех возможных папках, потом Edge/Brave/Opera:
        # иначе Edge из Program Files добавляется раньше Chrome из LocalAppData.
        for rel, name in rels:
            for base in bases:
                if not base:
                    continue
                p = Path(base) / rel
                if p.is_file():
                    add("chromium", name, p)
    elif os_name() == "macos":
        rels = [
            ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "Chrome"),
            ("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "Edge"),
            ("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", "Brave"),
            ("/Applications/Opera.app/Contents/MacOS/Opera", "Opera"),
        ]
        for p, name in rels:
            if Path(p).is_file():
                add("chromium", name, p)
        if Path("/Applications/Safari.app").is_dir():
            add("safari", "Safari", "/Applications/Safari.app")
    else:
        for cmd, name in (
            ("google-chrome-stable", "Chrome"),
            ("google-chrome", "Chrome"),
            ("chromium", "Chromium"),
            ("chromium-browser", "Chromium"),
            ("microsoft-edge-stable", "Edge"),
            ("microsoft-edge", "Edge"),
            ("brave-browser", "Brave"),
            ("opera", "Opera"),
        ):
            p = shutil.which(cmd)
            if p:
                add("chromium", name, p)
    return out


def preferred_kind() -> str:
    mode = os.environ.get("GRASINT_MAP_BROWSER", "").strip().lower()
    if mode in ("default", "firefox"):
        return mode
    if mode in ("chromium", "chrome", "edge", "brave", "opera"):
        return "chromium"
    return ""


def choose() -> dict:
    browsers = detect_browsers()
    kind = preferred_kind()
    if kind == "default":
        return {"kind": "default", "name": "браузер по умолчанию",
                "path": "", "gpu": "auto"}
    firefox = next((b for b in browsers if b["kind"] == "firefox"), None)
    chromium = next((b for b in browsers if b["kind"] == "chromium"), None)
    safari = next((b for b in browsers if b["kind"] == "safari"), None)
    if kind == "firefox" and firefox:
        gpu = "nvidia" if os_name() == "linux" and has_nvidia() else "auto"
        return {**firefox, "gpu": gpu}
    # Chromium — основной путь для 3D: он быстрее Firefox и не требует
    # ручной оптимизации. Встроенный идёт первым.
    if chromium:
        return {**chromium, "gpu": "auto"}
    if firefox:
        gpu = "nvidia" if os_name() == "linux" and has_nvidia() else "auto"
        return {**firefox, "gpu": gpu}
    if safari:
        return {**safari, "gpu": "auto"}
    return {"kind": "default", "name": "браузер по умолчанию",
            "path": "", "gpu": "auto"}


def chromium_env() -> dict:
    env = os.environ.copy()
    if os_name() == "linux" and has_nvidia():
        # PRIME-offload: карта рендерится на дискретной карте, а не на
        # встроенной Intel. На Intel HD 630 полный город даёт ~9 FPS,
        # на GTX 1050 — стабильные 60+.
        env.update({
            "__NV_PRIME_RENDER_OFFLOAD": "1",
            "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
        })
    return env


def chromium_flags() -> list[str]:
    flags = [
        "--enable-gpu-rasterization",
        "--ignore-gpu-blocklist",
        "--enable-zero-copy",
        "--no-first-run",
        "--no-default-browser-check",
        # Не трогать системную связку ключей: без этого Chromium показывает
        # диалог «Разблокирование связки ключей» и не открывает карту.
        "--password-store=basic",
        # Убирает плашку «Chrome for Testing предназначен только для
        # автоматизированного тестирования» из окна карты.
        "--disable-infobars",
        "--start-maximized",
        f"--user-data-dir={chromium_profile()}",
    ]
    if os_name() == "windows":
        flags.append("--use-angle=d3d11")
    elif os_name() == "linux" and has_nvidia():
        # PRIME-offload надёжно работает только через XWayland/EGL.
        flags.append("--ozone-platform=x11")
    return flags


def open_chromium(browser: dict, url: str) -> bool:
    try:
        chromium_profile().mkdir(parents=True, exist_ok=True)
        cmd = [browser["path"], *chromium_flags(), "--new-window", url]
        subprocess.Popen(cmd, env=chromium_env(), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except Exception:  # noqa: BLE001
        return False


def open_safari(url: str) -> bool:
    try:
        subprocess.Popen(["open", "-a", "Safari", url],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:  # noqa: BLE001
        return False


def open_url(url: str) -> dict:
    choice = choose()
    kind = choice["kind"]
    if kind == "firefox":
        ok = firefox_gpu.open_url(url, force=True)
        name = "Firefox" + (" (NVIDIA)" if choice.get("gpu") == "nvidia" else "")
        return {"opened": ok, "browser": name, "gpu": choice.get("gpu", "auto")}
    if kind == "chromium":
        ok = open_chromium(choice, url)
        return {"opened": ok, "browser": choice["name"],
                "gpu": choice.get("gpu", "auto")}
    if kind == "safari":
        return {"opened": open_safari(url), "browser": "Safari", "gpu": "auto"}
    try:
        return {"opened": bool(webbrowser.open(url)),
                "browser": "браузер по умолчанию", "gpu": "auto"}
    except Exception:  # noqa: BLE001
        return {"opened": False, "browser": "", "gpu": "auto"}


def status() -> dict:
    browsers = detect_browsers()
    return {
        "os": os_name(),
        "nvidia": has_nvidia(),
        "wayland": firefox_gpu.is_wayland(),
        "browsers": browsers,
        "choice": choose(),
        "bundled_chromium": bundled_chromium.status(),
        "firefox_profile": str(firefox_gpu.PROFILE),
        "chromium_profile": str(chromium_profile()),
        "mode": preferred_kind() or "auto",
    }


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in ("--status", "status"):
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    url = sys.argv[1] if len(sys.argv) > 1 else "about:blank"
    print(json.dumps(open_url(url), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
