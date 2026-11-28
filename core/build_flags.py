"""Build flags.

AGPL and non-commercial components are enabled for personal use; the strict
mode disables them:

    GRASINT_COMMERCIAL=1 ./launcher

Automatic scraping of Google/Yandex/DuckDuckGo is OFF by default because it
violates their terms of service. Enable it explicitly, at your own risk:

    GRASINT_ALLOW_SCRAPING=1

Other toggles:

    GRASINT_ALLOW_AGPL=1
    GRASINT_ALLOW_NONCOMMERCIAL=1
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
    # Opt-in only: automated search pages violate third-party terms of use.
    return _on("GRASINT_ALLOW_SCRAPING")


def allow_esri() -> bool:
    return (not COMMERCIAL) or _on("GRASINT_ALLOW_ESRI")
