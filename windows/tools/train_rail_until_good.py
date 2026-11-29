#!/usr/bin/env python3
"""Обучение детектора ЖД (RailSem19) до целевого качества.

Что делает скрипт:
  * учит по стадиям: 640 px -> 768 px -> YOLO11s;
  * после каждой стадии считает mAP на валидации;
  * следующую стадию начинает от лучшей модели, а не с нуля;
  * останавливается, когда качество достигнуто или рост прекратился;
  * переживает выключение/перезагрузку: продолжает с последнего чекпоинта;
  * ставит автозапуск (systemd --user) и убирает его, когда закончил.

Примеры:
  .venv/bin/python tools/train_rail_until_good.py --status
  .venv/bin/python tools/train_rail_until_good.py
  .venv/bin/python tools/train_rail_until_good.py --target-map50 0.5 --max-hours 12
"""
from __future__ import annotations

import argparse
import fcntl
import json
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "data" / "railsem19" / "yolo_v2"
DATA_YAML = DATASET / "data.yaml"
RUNS = ROOT / "runs"
AUTO = RUNS / "rail_auto"
STATE = AUTO / "state.json"
LOCK = AUTO / "lock"
MODELS = ROOT / "models"
BEST_WEIGHTS = MODELS / "rail_yolo_best.pt"
BEST_JSON = MODELS / "rail_yolo.json"
LOG = AUTO / "train.log"
UNIT = Path.home() / ".config" / "systemd" / "user" / "grasint-rail-train.service"
DEVICE = "0"

STAGES = [
    {"name": "rail_auto_1", "model": "prev_best", "imgsz": 640, "batch": 4, "epochs": 30, "patience": 8},
    {"name": "rail_auto_2", "model": "prev_best", "imgsz": 768, "batch": 2, "epochs": 25, "patience": 8},
    {"name": "rail_auto_3", "model": "yolo11s.pt", "imgsz": 640, "batch": 2, "epochs": 30, "patience": 8},
]


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def say(msg: str) -> None:
    line = f"[{now()}] {msg}"
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ состояние
def default_state() -> dict:
    return {
        "status": "new",
        "stage": 0,
        "stale": 0,
        "best_map50": 0.0,
        "best_map50_95": 0.0,
        "best_stage": "",
        "best_weights": "",
        "history": [],
        "started": now(),
        "updated": now(),
    }


def load_state() -> dict:
    if STATE.is_file():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return default_state()


def save_state(st: dict) -> None:
    st["updated"] = now()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


# ------------------------------------------------------------------ автозапуск
def unit_text() -> str:
    py = ROOT / ".venv" / "bin" / "python"
    script = ROOT / "tools" / "train_rail_until_good.py"
    inhibit = "/usr/bin/systemd-inhibit"
    if not Path(inhibit).is_file():
        inhibit = shutil.which("systemd-inhibit") or ""
    prefix = (
        f"{inhibit} --what=sleep:idle:handle-lid-switch --why=GRASINT-rail-training "
        if inhibit else ""
    )
    return f"""[Unit]
Description=GRASINT: обучение детектора ЖД до целевого качества

[Service]
Type=simple
WorkingDirectory={ROOT}
ExecStart={prefix}{py} {script} --resume
Restart=no
Nice=5
TimeoutStopSec=30

[Install]
WantedBy=default.target
"""


def install_autostart() -> None:
    try:
        UNIT.parent.mkdir(parents=True, exist_ok=True)
        UNIT.write_text(unit_text(), encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["systemctl", "--user", "enable", UNIT.name], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        say(f"автозапуск включён: {UNIT.name} (после перезагрузки обучение продолжится)")
    except Exception as e:  # noqa: BLE001
        say(f"автозапуск не включился: {e}")


def remove_autostart() -> None:
    try:
        if UNIT.exists():
            subprocess.run(["systemctl", "--user", "disable", UNIT.name], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            UNIT.unlink(missing_ok=True)
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            say("автозапуск убран — обучение закончено")
    except Exception as e:  # noqa: BLE001
        say(f"не смог убрать автозапуск: {e}")


# ------------------------------------------------------------------ обучение
def ensure_dataset() -> None:
    if DATA_YAML.is_file():
        return
    say("датасета нет — собираю из RailSem19…")
    subprocess.run([sys.executable, str(ROOT / "tools" / "train_rail_yolo.py"),
                    "--prepare-only", "--merge"], check=True, cwd=str(ROOT))


def base_for(stage: dict) -> str:
    if stage["model"] != "prev_best":
        return stage["model"]
    if BEST_WEIGHTS.is_file():
        return str(BEST_WEIGHTS)
    old = RUNS / "rail_yolo" / "weights" / "best.pt"
    if old.is_file():
        return str(old)
    return "yolo11n.pt"


def train_stage(stage: dict) -> Path:
    from ultralytics import YOLO

    out = RUNS / stage["name"]
    last = out / "weights" / "last.pt"
    marker = out / ".incomplete"
    base = base_for(stage)
    args = {
        "data": str(DATA_YAML), "epochs": stage["epochs"], "imgsz": stage["imgsz"],
        "batch": stage["batch"], "device": DEVICE, "workers": 4,
        "project": str(RUNS), "name": stage["name"], "exist_ok": True,
        "patience": stage["patience"], "cos_lr": True, "close_mosaic": 6,
        "mosaic": 0.5, "scale": 0.4, "hsv_h": 0.02, "cache": False,
        "plots": True, "seed": 0, "verbose": True,
    }
    if marker.is_file() and last.is_file():
        say(f"продолжаю прерванную стадию «{stage['name']}» с {last}")
        YOLO(str(last)).train(resume=True)
    else:
        out.mkdir(parents=True, exist_ok=True)
        marker.write_text(now(), encoding="utf-8")
        say(f"стадия «{stage['name']}»: база {base}, {stage['imgsz']} px, "
            f"batch {stage['batch']}, {stage['epochs']} эпох")
        try:
            YOLO(base).train(**args)
        except RuntimeError as e:  # noqa: PERF203
            if "out of memory" not in str(e).lower():
                raise
            say("не хватило памяти GPU — повторяю с batch 1 и без AMP")
            YOLO(base).train(**{**args, "batch": 1, "amp": False})
    marker.unlink(missing_ok=True)
    best = out / "weights" / "best.pt"
    if not best.is_file():
        raise RuntimeError(f"после обучения нет {best}")
    return best


def evaluate(weights: Path, imgsz: int) -> dict:
    from ultralytics import YOLO

    model = YOLO(str(weights))
    res = model.val(data=str(DATA_YAML), imgsz=imgsz, device=DEVICE, verbose=False,
                    plots=False, project=str(AUTO), name="val", exist_ok=True)
    box = res.box
    out = {"mAP50": float(getattr(box, "map50", 0.0)), "mAP50-95": float(getattr(box, "map", 0.0)),
           "per_class": {}}
    try:
        names = res.names if isinstance(res.names, dict) else dict(enumerate(res.names))
        idx = list(getattr(box, "ap_class_index", []))
        maps = list(getattr(box, "maps", []))
        ap50 = list(getattr(box, "ap50", []))
        for k, ci in enumerate(idx):
            name = names.get(int(ci), str(ci))
            out["per_class"][name] = {
                "mAP50": round(float(ap50[k]), 4) if k < len(ap50) else 0.0,
                "mAP50-95": round(float(maps[k]), 4) if k < len(maps) else 0.0,
            }
        out["class_names"] = [names.get(int(c), str(c)) for c in idx]
    except Exception:  # noqa: BLE001
        out["class_names"] = []
    return out


def publish(weights: Path, imgsz: int, metrics: dict, stage: str) -> None:
    MODELS.mkdir(parents=True, exist_ok=True)
    shutil.copy2(weights, BEST_WEIGHTS)
    payload = {
        "weights": str(BEST_WEIGHTS),
        "imgsz": imgsz,
        "mAP50": round(metrics["mAP50"], 4),
        "mAP50-95": round(metrics["mAP50-95"], 4),
        "per_class": metrics.get("per_class", {}),
        "stage": stage,
        "updated": now(),
    }
    BEST_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def print_metrics(title: str, m: dict) -> None:
    say(f"{title}: mAP50 {m['mAP50']:.3f}, mAP50-95 {m['mAP50-95']:.3f}")
    for name, v in sorted(m.get("per_class", {}).items(), key=lambda kv: -kv[1]["mAP50"]):
        say(f"    {name:<18} mAP50 {v['mAP50']:.3f}   mAP50-95 {v['mAP50-95']:.3f}")


# ------------------------------------------------------------------ главный цикл
def run(args) -> int:
    ensure_dataset()
    st = load_state()
    if st.get("status") == "done" and not args.force:
        say("обучение уже завершено — целевое качество достигнуто")
        remove_autostart()
        return 0
    if args.install_autostart:
        install_autostart()
        return 0
    if not args.no_autostart:
        install_autostart()

    st["status"] = "running"
    st.setdefault("started", now())
    save_state(st)
    started = time.monotonic()
    budget = args.max_hours * 3600

    while st["stage"] < len(STAGES):
        if time.monotonic() - started > budget:
            st["status"] = "timeout"
            save_state(st)
            say(f"вышел лимит {args.max_hours:g} ч — останавливаюсь на лучшей модели")
            return 0
        stage = STAGES[st["stage"]]
        say(f"=== стадия {st['stage'] + 1}/{len(STAGES)} ===")
        try:
            weights = train_stage(stage)
            metrics = evaluate(weights, stage["imgsz"])
        except Exception:  # noqa: BLE001
            say("стадия упала:\n" + traceback.format_exc())
            st["status"] = "error"
            save_state(st)
            return 1
        print_metrics(f"стадия «{stage['name']}»", metrics)

        improved = metrics["mAP50"] > st["best_map50"] + 1e-9
        if improved:
            delta = metrics["mAP50"] - st["best_map50"]
            st["best_map50"] = metrics["mAP50"]
            st["best_map50_95"] = max(st["best_map50_95"], metrics["mAP50-95"])
            st["best_stage"] = stage["name"]
            st["best_weights"] = str(weights)
            publish(weights, stage["imgsz"], metrics, stage["name"])
            st["stale"] = 0 if delta >= args.min_delta else st["stale"] + 1
        else:
            st["stale"] += 1
        st["history"].append({
            "stage": stage["name"], "imgsz": stage["imgsz"], "epochs": stage["epochs"],
            "mAP50": round(metrics["mAP50"], 4), "mAP50-95": round(metrics["mAP50-95"], 4),
            "at": now(),
        })
        st["stage"] += 1
        save_state(st)

        good = (st["best_map50"] >= args.target_map50
                and st["best_map50_95"] >= args.target_map95)
        if good:
            st["status"] = "done"
            save_state(st)
            say(f"качество достигнуто: mAP50 {st['best_map50']:.3f}, "
                f"mAP50-95 {st['best_map50_95']:.3f}")
            remove_autostart()
            return 0
        if st["stale"] >= args.patience:
            st["status"] = "plateau"
            save_state(st)
            say(f"рост остановился ({st['stale']} стадии без прироста) — "
                f"беру лучшую модель: mAP50 {st['best_map50']:.3f}")
            remove_autostart()
            return 0

    st["status"] = "finished"
    save_state(st)
    say(f"все стадии пройдены. лучший результат: mAP50 {st['best_map50']:.3f}, "
        f"mAP50-95 {st['best_map50_95']:.3f}")
    remove_autostart()
    return 0


def show_status() -> int:
    st = load_state()
    print(json.dumps(st, ensure_ascii=False, indent=2))
    if BEST_JSON.is_file():
        print("\nопубликованная модель:")
        print(BEST_JSON.read_text(encoding="utf-8"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Обучение детектора ЖД до целевого качества")
    ap.add_argument("--status", action="store_true", help="показать состояние и выйти")
    ap.add_argument("--resume", action="store_true", help="служебный флаг автозапуска")
    ap.add_argument("--install-autostart", action="store_true", help="только поставить автозапуск")
    ap.add_argument("--no-autostart", action="store_true", help="не ставить автозапуск")
    ap.add_argument("--force", action="store_true", help="учить заново, даже если готово")
    ap.add_argument("--max-hours", type=float, default=20.0, help="лимит времени, часов")
    ap.add_argument("--target-map50", type=float, default=0.45, help="цель mAP50")
    ap.add_argument("--target-map95", type=float, default=0.27, help="цель mAP50-95")
    ap.add_argument("--min-delta", type=float, default=0.005, help="минимальный прирост")
    ap.add_argument("--patience", type=int, default=2, help="стадий без прироста до остановки")
    a = ap.parse_args()
    if a.status:
        return show_status()

    AUTO.mkdir(parents=True, exist_ok=True)
    with LOCK.open("w") as lk:
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            say("уже идёт другое обучение (lock занят) — выхожу")
            return 0
        return run(a)


if __name__ == "__main__":
    sys.exit(main())
