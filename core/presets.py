"""Пресеты дела: сохранённые наборы условий, чтобы не вводить одно и то же.

Пресет хранит только то, что вводит человек: страну, область, город, пояс и
режим тени. Всё остальное (дату, время, фото) дело берёт из материала.
Свои пресеты лежат в ~/.config/GRASINT/presets.json с правами 600.
"""
from __future__ import annotations

import json
import os

from . import logbus
from .paths import CONFIG_DIR

log = logbus.get("presets")

FILE = CONFIG_DIR / "presets.json"
FIELDS = ("country", "region", "city", "tz")
SHADOW = ("auto", "none", "overhead", "skip")

BUILTIN = {
    "Город": {"fields": {"country": "", "region": "", "city": "", "tz": ""},
              "shadow": "auto",
              "note": "Улица, вывески, транспорт: тень и солнце важны."},
    "Трасса / природа": {"fields": {"country": "", "region": "", "city": "", "tz": ""},
                         "shadow": "auto",
                         "note": "Рельеф, растительность и дорога сильнее города."},
    "Переписка": {"fields": {"country": "", "region": "", "city": "", "tz": ""},
                  "shadow": "skip",
                  "note": "Главное — дата, время и названия из сообщений."},
    "Видео": {"fields": {"country": "", "region": "", "city": "", "tz": ""},
              "shadow": "auto",
              "note": "Метаданные контейнера + ключевые кадры."},
}


def _read() -> dict:
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, FILE)
        try:
            os.chmod(FILE, 0o600)
        except OSError:
            pass
    except OSError as e:
        log.warning("пресеты не сохранены: %s", e)


def all_presets() -> dict:
    """Встроенные + пользовательские (пользовательские важнее по имени)."""
    data = dict(BUILTIN)
    for name, p in _read().items():
        if isinstance(p, dict):
            data[str(name)] = p
    return data


def names() -> list[str]:
    return list(all_presets())


def get(name: str) -> dict | None:
    p = all_presets().get(name)
    return dict(p) if isinstance(p, dict) else None


def save(name: str, fields: dict, shadow: str = "auto", note: str = "") -> bool:
    name = str(name or "").strip()
    if not name:
        return False
    data = {k: str((fields or {}).get(k) or "") for k in FIELDS}
    row = {"fields": data, "shadow": shadow if shadow in SHADOW else "auto",
           "note": str(note or "")[:200], "custom": True}
    store = _read()
    store[name] = row
    _write(store)
    log.info("пресет сохранён: %s", name)
    return True


def delete(name: str) -> bool:
    store = _read()
    if name in store:
        del store[name]
        _write(store)
        return True
    return False


def is_builtin(name: str) -> bool:
    return name in BUILTIN and name not in _read()
