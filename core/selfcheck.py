"""«Проверить установку»: что на машине есть, чего не хватает и как починить.

Проверка ничего не меняет. Возвращает список пунктов:
    {"name": ..., "status": "ok" | "warn" | "fail", "detail": ..., "fix": ...}
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from . import logbus, netcfg, paths

log = logbus.get("selfcheck")

HEADS = ("road_surface_cls.pt", "weather_heads.pt", "weather_temp.pt", "weather_wind.pt")


def _item(name, status, detail, fix=""):
    return {"name": name, "status": status, "detail": str(detail), "fix": str(fix)}


def _tool(name, args=("-version",), hint=""):
    exe = shutil.which(name)
    if not exe:
        return _item(name, "fail", "не найден", hint or f"установите {name}")
    try:
        import subprocess
        r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=12)
        first = (r.stdout or r.stderr or "").strip().splitlines()
        ver = first[0][:90] if first else "есть"
    except (OSError, subprocess.SubprocessError):
        ver = exe
    return _item(name, "ok", f"{ver} · {exe}")


def _python_module(module: str, label: str, hint: str = ""):
    try:
        __import__(module)
    except Exception as e:  # noqa: BLE001
        return _item(label, "fail", f"нет модуля {module}: {e}", hint or f"pip install {module}")
    return _item(label, "ok", f"модуль {module} загружается")


def _writable(path: Path, label: str):
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".grasint_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        return _item(label, "fail", f"{path}: {e}", "проверьте права на папку")
    return _item(label, "ok", str(path))


def _models(cfg: dict | None = None):
    """Модели ищутся и в папке GRASINT, и в общем кэше Hugging Face."""
    from . import ai_status
    items = ai_status.status(cfg or {})
    missing = [i["name"] for i in items if not i["ready"]]
    ready = len(items) - len(missing)
    if not missing:
        return _item("Модели", "ok", f"готово {ready} из {len(items)}")
    detail = f"готово {ready} из {len(items)} · нет: " + ", ".join(missing)
    if ready:
        return _item("Модели", "warn", detail, "скачайте недостающие в Настройках → «Скачать для работы»")
    return _item("Модели", "fail", detail, "скачайте модели в Настройках → «Скачать для работы»")


def _heads():
    base = paths.HEADS_ASSETS
    missing = [h for h in HEADS if not (base / h).is_file()]
    if missing:
        return _item("Головы .pt", "fail", f"нет: {', '.join(missing)}",
                     "переустановите GRASINT — головы входят в сборку")
    size = sum((base / h).stat().st_size for h in HEADS)
    return _item("Головы .pt", "ok", f"{len(HEADS)} шт · {size / 1048576:.1f} МБ · {base}")


def _config():
    cfg = paths.CONFIG_DIR
    if not cfg.exists():
        return _item("Настройки", "warn", f"папки ещё нет: {cfg}", "запустите GRASINT один раз")
    file = cfg / "config.json"
    if not file.exists():
        return _item("Настройки", "warn", f"config.json ещё не создан в {cfg}", "")
    try:
        mode = os.stat(file).st_mode & 0o777
    except OSError as e:
        return _item("Настройки", "warn", str(e), "")
    if mode & 0o077:
        return _item("Настройки", "warn", f"{file} · права {mode:o}",
                     "GRASINT сам выставит 600 при следующем сохранении")
    return _item("Настройки", "ok", f"{file} · права {mode:o}")


def run(cfg: dict | None = None) -> dict:
    """Полная проверка. Возвращает {"items": [...], "ok": bool, "summary": str}."""
    items = [
        _item("Python", "ok" if sys.version_info >= (3, 10) else "fail",
              f"{sys.version.split()[0]} · {sys.executable}",
              "" if sys.version_info >= (3, 10) else "нужен Python 3.10+"),
        _tool("exiftool", ("-ver",), "установите exiftool: он читает метаданные фото и видео"),
        _tool("ffmpeg", ("-version",), "установите ffmpeg: он достаёт кадры из видео"),
        _tool("ffprobe", ("-version",), "ffprobe ставится вместе с ffmpeg"),
        _python_module("torch", "PyTorch", "поставьте torch для своей платформы"),
        _python_module("PIL", "Pillow"),
        _models(cfg),
        _heads(),
        _writable(paths.CACHE_DIR, "Кэш"),
        _writable(paths.REPORTS_DIR, "Отчёты"),
        _writable(paths.LOG_DIR, "Логи"),
        _config(),
    ]
    failed = [i for i in items if i["status"] == "fail"]
    warned = [i for i in items if i["status"] == "warn"]
    if failed:
        summary = f"Не хватает {len(failed)} — часть функций не заработает"
    elif warned:
        summary = f"Всё критичное на месте, замечаний: {len(warned)}"
    else:
        summary = "Всё на месте"
    result = {"items": items, "failed": len(failed), "warned": len(warned),
              "ok": not failed, "summary": summary}
    log.info("проверка установки: %s", summary)
    return result


def text(report: dict) -> str:
    marks = {"ok": "✓", "warn": "≈", "fail": "✗"}
    lines = [(f"{marks.get(i['status'], '?')}  {i['name']}: {i['detail']}"
              + (f"  →  {i['fix']}" if i["status"] != "ok" and i.get("fix") else ""))
             for i in report.get("items") or []]
    return "\n".join(lines)
