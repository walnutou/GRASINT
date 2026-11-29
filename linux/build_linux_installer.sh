#!/bin/sh
# Build the Linux single-file binary installer and put it into the Linux zip.
# Run on Linux (PyInstaller does not cross-compile) from the repository root:
#
#   sh build_linux_installer.sh
#
# Requires: python3 with tkinter (python3-tk), pip, zip.
set -e

VER=$(python3 -c "from core.version import __version__; print(__version__)")
python3 -m pip install --user --upgrade pyinstaller
python3 -m PyInstaller --onefile --name installer-linux installer.py

# pack.sh builds GRASINT-<ver>-linux.zip from the current tree; the binary above
# is in the root, so it is included automatically. Add it explicitly if not.
sh pack.sh
zip -q "GRASINT-$VER-linux.zip" installer-linux
sha256sum "GRASINT-$VER-linux.zip" > SHA256SUMS

# Sign if the release key is available (tools/sign_release.py).
if [ -f "$HOME/.config/GRASINT/release_ed25519.pem" ]; then
  python3 tools/sign_release.py "GRASINT-$VER-linux.zip"
fi

echo "Готово: GRASINT-$VER-linux.zip (с installer.py и installer-linux)"
