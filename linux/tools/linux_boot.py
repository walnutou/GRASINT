"""One-file Linux launcher: extract the bundled app and open the web installer."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def fail(message: str) -> None:
    if shutil.which("zenity"):
        subprocess.run(["zenity", "--error", "--text", message], check=False)
    elif shutil.which("xmessage"):
        subprocess.run(["xmessage", message], check=False)
    sys.exit(1)


def main() -> None:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    zips = sorted(root.glob("GRASINT-*-linux.zip"))
    if not zips:
        fail("GRASINT: в сборке нет архива приложения.")
    python = shutil.which("python3") or shutil.which("python")
    if not python:
        fail("GRASINT: нужен Python 3.10+ (python3). Установите его и запустите снова.")
    tmp = Path(tempfile.mkdtemp(prefix="grasint-installer-"))
    app = tmp / "app"
    try:
        with zipfile.ZipFile(zips[0]) as zf:
            zf.extractall(app)
    except Exception as exc:  # noqa: BLE001
        fail(f"GRASINT: не удалось распаковать установщик: {exc}")
    log = open("/tmp/grasint-installer.log", "ab")
    subprocess.Popen(
        [python, str(app / "installer.py")] + sys.argv[1:],
        cwd=str(app), stdout=log, stderr=log, stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    log.close()


if __name__ == "__main__":
    main()
