#!/bin/sh
# Build a single-file Arch/x86_64 executable (ELF) with the app + web installer.
set -e
DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$DIR"
VER=$(python3 -c "from core.version import __version__; print(__version__)")
./pack.sh
BASE="GRASINT-$VER-linux.zip"
PY=${PYTHON:-python3}
"$PY" -m PyInstaller --noconfirm --clean --onefile --noconsole \
  --name GRASINT-Setup \
  --distpath "$DIR/dist-arch" --workpath "$DIR/build-arch" --specpath "$DIR/build-arch" \
  --add-data "$DIR/$BASE:." tools/linux_boot.py
printf 'готово: %s/dist-arch/GRASINT-Setup\n' "$DIR"
