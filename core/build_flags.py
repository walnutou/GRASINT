"""Флаги сборки.

По умолчанию все функции включены. Для коммерческой/публичной сборки
можно включить строгий режим:

    GRASINT_COMMERCIAL=1 ./launcher

Тогда отключаются AGPL/non-commercial компоненты и автоматический
скрапинг. Отдельные функции можно вернуть точечно:

    GRASINT_ALLOW_AGPL=1
    GRASINT_ALLOW_NONCOMMERCIAL=1
    GRASINT_ALLOW_SCRAPING=1
    GRASINT_ALLOW_ESRI=1
"""
from __future__ import annotations

import os


def _on(name: str) -> bool:
    return str(os.environ.get(name, "")).strip().lower() in ("1", "true", "yes", "on")


# Для личного использования всё включено. Строгий режим — только по флагу.
COMMERCIAL = _on("GRASINT_COMMERCIAL")
if _on("GRASINT_RESEARCH"):
    COMMERCIAL = False


def allow_agpl() -> bool:
    return (not COMMERCIAL) or _on("GRASINT_ALLOW_AGPL")


def allow_noncommercial() -> bool:
    return (not COMMERCIAL) or _on("GRASINT_ALLOW_NONCOMMERCIAL")


def allow_scraping() -> bool:
    return (not COMMERCIAL) or _on("GRASINT_ALLOW_SCRAPING")


def allow_esri() -> bool:
    return (not COMMERCIAL) or _on("GRASINT_ALLOW_ESRI")
