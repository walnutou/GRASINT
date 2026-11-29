"""Build flags.

AGPL and non-commercial components are enabled for personal use; the strict
mode disables them:

    GRASINT_COMMERCIAL=1 ./launcher

Automatic scraping of Google/Yandex/DuckDuckGo is not implemented: it
violates their terms of service. There is no flag to enable it.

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



def allow_esri() -> bool:
    return (not COMMERCIAL) or _on("GRASINT_ALLOW_ESRI")
