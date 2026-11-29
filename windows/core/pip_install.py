"""Install optional packages safely.

Automatic installation is allowed only inside the app's virtual environment.
Outside a venv the helper refuses to touch the system Python and returns an
instruction instead.
"""
from __future__ import annotations

import subprocess
import sys


def in_venv() -> bool:
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def install(spec: str, timeout: int = 1500) -> tuple[bool, str]:
    """Run pip install for one requirement. Returns (ok, error)."""
    if not in_venv():
        return False, (f"автоустановка вне .venv отключена; установите вручную: "
                       f"{sys.executable} -m pip install {spec}")
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", spec],
            capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:  # noqa: BLE001
        return False, str(e)[:200]
    if r.returncode == 0:
        return True, ""
    err = ((r.stderr or r.stdout or "").strip().splitlines() or ["ошибка pip"])[-1][:200]
    return False, err
