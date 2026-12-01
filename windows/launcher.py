"""GRASINT launcher: starts runtime\\pythonw.exe with app\\app.py.

Lives in the installation root next to runtime\\, libs\\, torch\\, app\\.
Keeps the tree relocatable: all paths are derived from this exe.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000


def main() -> int:
    base = Path(sys.executable).resolve().parent
    python = base / "runtime" / "pythonw.exe"
    app = base / "app" / "app.py"
    if not python.is_file() or not app.is_file():
        return 1
    env = os.environ.copy()
    paths = [str(base / "libs"), str(base / "torch")]
    old = env.get("PYTHONPATH")
    if old:
        paths.append(old)
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["GRASINT_BASE"] = str(base)
    env["GRASINT_HEADS_ASSETS"] = str(base / "app" / "assets")
    env.setdefault("HF_HUB_DISABLE_XET", "1")
    try:
        subprocess.Popen([str(python), str(app), *sys.argv[1:]],
                         cwd=str(base / "app"), env=env,
                         creationflags=CREATE_NO_WINDOW)
    except OSError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
