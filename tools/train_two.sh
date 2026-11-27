#!/usr/bin/env bash
# Два обучения сразу: ЖД — на GPU, погода — на CPU. Повторный запуск не плодит копии.
set -u
cd "$(dirname "$0")/.." || exit 1
PY=".venv/bin/python"
INHIBIT="systemd-inhibit --what=sleep:idle:handle-lid-switch"

if pgrep -f "tools/train_rail_small.py" >/dev/null || pgrep -f "tools/train_rail_until_good.py" >/dev/null; then
  echo "ЖД: уже обучается"
else
  echo "ЖД: запускаю на GPU"
  nohup $INHIBIT --why="GRASINT rail small training" "$PY" tools/train_rail_small.py \
    > /tmp/grasint_rail_small.log 2>&1 &
fi

if pgrep -f "tools/train_weather.py" >/dev/null || pgrep -f "tools/train_temperature.py" >/dev/null; then
  echo "Погода: уже обучается"
else
  echo "Погода: запускаю на CPU (головы, затем температура)"
  nohup $INHIBIT --why="GRASINT weather training" bash -c \
    'OMP_NUM_THREADS=3 MKL_NUM_THREADS=3 .venv/bin/python tools/train_weather.py --device cpu > /tmp/grasint_weather_heads.log 2>&1; OMP_NUM_THREADS=3 MKL_NUM_THREADS=3 .venv/bin/python tools/train_temperature.py --device cpu > /tmp/grasint_weather_temp.log 2>&1' \
    > /tmp/grasint_weather_all.log 2>&1 &
fi

sleep 2
echo "---"
pgrep -af "tools/train_(rail_small|weather|temperature)" | grep -v pgrep | sed 's/^/  /'
