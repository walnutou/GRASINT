#!/bin/sh
# Установка GRASINT: ./install.sh [--dir ~/GRASINT]
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 "$DIR/installer.py" "$@"
