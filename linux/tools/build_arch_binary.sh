#!/bin/sh
# Build a small single-file Arch/x86_64 installer (ELF, no embedded app).
# The app itself is downloaded from the latest GitHub release.
set -e
DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$DIR"
VER=$(python3 -c "from core.version import __version__; print(__version__)")
./pack.sh
PY=${PYTHON:-python3}
"$PY" -m PyInstaller --noconfirm --clean --onefile --noconsole \
  --name GRASINT-Setup \
  --distpath "$DIR/dist-arch" --workpath "$DIR/build-arch" --specpath "$DIR/build-arch" \
  installer.py
printf 'готово: %s/dist-arch/GRASINT-Setup (приложение скачивается из релиза)\n' "$DIR"
