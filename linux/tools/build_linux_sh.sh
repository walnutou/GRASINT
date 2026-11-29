#!/bin/sh
# Build a single-file Linux installer: GRASINT.sh (app zip + web installer).
set -e
DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$DIR"
VER=$(python3 -c "from core.version import __version__; print(__version__)")
./pack.sh
BASE="GRASINT-$VER-linux.zip"
cat > GRASINT.sh <<'HEADER'
#!/bin/sh
# GRASINT — one-file Linux installer. Extracts the app to a temp folder and
# opens the local browser installer. No console window is kept open.
set -eu

if ! command -v python3 >/dev/null 2>&1; then
  MSG="GRASINT: нужен Python 3.10+ (python3). Установите его и запустите снова."
  if command -v zenity >/dev/null 2>&1; then zenity --error --text="$MSG" 2>/dev/null || true
  elif command -v xmessage >/dev/null 2>&1; then xmessage "$MSG" 2>/dev/null || true
  fi
  exit 1
fi

TMP=$(mktemp -d /tmp/grasint-installer.XXXXXX)
LOG=/tmp/grasint-installer.log
LINE=$(awk '/^__PAYLOAD_BELOW__/{print NR+1; exit}' "$0")
tail -n +"$LINE" "$0" | base64 -d > "$TMP/app.zip" 2>>"$LOG" || {
  if command -v zenity >/dev/null 2>&1; then zenity --error --text="GRASINT: не удалось распаковать установщик." 2>/dev/null || true; fi
  exit 1
}
python3 -m zipfile -e "$TMP/app.zip" "$TMP/app" >>"$LOG" 2>&1 || {
  if command -v zenity >/dev/null 2>&1; then zenity --error --text="GRASINT: повреждён архив установщика." 2>/dev/null || true; fi
  exit 1
}

if command -v setsid >/dev/null 2>&1; then
  setsid python3 "$TMP/app/installer.py" >>"$LOG" 2>&1 < /dev/null &
else
  nohup python3 "$TMP/app/installer.py" >>"$LOG" 2>&1 < /dev/null &
fi
exit 0
__PAYLOAD_BELOW__
HEADER
base64 -w0 "$BASE" >> GRASINT.sh
chmod +x GRASINT.sh
echo "готово: $DIR/GRASINT.sh"
