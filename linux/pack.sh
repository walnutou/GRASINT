#!/bin/sh
# Собрать архив исходников для GitHub Releases.
set -e
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$DIR"
VER=$(python3 -c "from core.version import __version__; print(__version__)")
NAME="GRASINT-$VER-linux.zip"
rm -f "$NAME"
zip -q -r "$NAME" . \
  -x ".venv/*" -x "dist/*" -x "build/*" -x "__pycache__/*" -x "*.pyc" \
  -x "cache/*" -x "history/*" -x "logs/*" -x "reports/*" -x "backups/*" \
  -x "dist-arch/*" -x "build-arch/*" -x "release-parts/*" \
  -x "assets/streets-gl/*" \
  -x ".git/*" -x "*.backup-*" -x "*.before-restore-*" -x "*.zip" \
  -x "GRASINT.sh"
echo "готово: $DIR/$NAME"
