"""Обучение скорости ветра по SkyFinder (WspdM).

Использует те же изображения и CLIP-эмбеддинги, что и температура.
Проверка — по камерам, итог — MAE и 80%-интервал.

Запуск:
    python tools/train_wind.py --device cpu
"""
import argparse
import csv
import logging
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import train_temperature as tt  # noqa: E402

log = logging.getLogger("grasint.wind")


def say(msg):
    print(msg, flush=True)
    log.info(msg)


def load_wind(meta: Path, idir: Path):
    meta_rows = {}
    with open(meta, newline="", encoding="utf-8", errors="replace") as f:
        for r in csv.DictReader(f):
            try:
                w = float(r.get("WspdM"))
                t = float(r.get("TempM"))
            except (TypeError, ValueError):
                continue
            if w < 0 or w > 80 or t <= -100 or t > 60:
                continue
            cam, name = str(r.get("CamId")), str(r.get("Filename"))
            p = idir / cam / name
            if p.is_file():
                meta_rows[p] = w
    rows = [(p, meta_rows[p], p.parent.name) for p in meta_rows]
    say(f"кадров с ветром: {len(rows)}")
    return rows


def main():
    ap = argparse.ArgumentParser(description="Обучение скорости ветра по SkyFinder")
    ap.add_argument("--data-dir", default=str(ROOT / "data" / "skyfinder"))
    ap.add_argument("--out", default=str(ROOT / "models" / "weather_wind.pt"))
    ap.add_argument("--report", default=str(ROOT / "reports" / "wind_training.md"))
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--seeds", type=int, default=3)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    data = Path(a.data_dir).expanduser().resolve()
    meta = data / "complete_table_with_mcr.csv"
    idir = data / "images"
    if not meta.exists():
        raise SystemExit(f"нет {meta}; сначала запустите tools/train_temperature.py --download")
    rows = load_wind(meta, idir)
    if not rows:
        raise SystemExit("нет кадров с ветром")
    import torch
    device = "cuda" if (a.device == "auto" and torch.cuda.is_available()) else ("cpu" if a.device == "auto" else a.device)
    say(f"устройство: {device}")
    x = tt.embeddings(data, rows, device, a.batch_size)
    y = np.asarray([w for _, w, _ in rows], dtype=np.float32)
    cams = np.asarray([c for _, _, c in rows])
    ymean, ystd = float(y.mean()), float(y.std() or 1.0)
    yn = (y - ymean) / ystd
    unique = sorted(set(cams))
    preds = np.zeros(len(y), dtype=np.float32)
    for cam in unique:
        te = cams == cam
        val_cam = unique[(unique.index(cam) + 1) % len(unique)]
        va = cams == val_cam
        tr = ~(te | va)
        acc = np.zeros(int(te.sum()), dtype=np.float32)
        for seed in range(a.seeds):
            torch.manual_seed(seed)
            m = tt.train_one(x[tr], yn[tr], x[va], yn[va], epochs=a.epochs)
            acc += tt.predict(m, x[te]) * ystd + ymean
        preds[te] = acc / a.seeds
        say(f"  камера {cam}: MAE {np.mean(np.abs(preds[te] - y[te])):.1f} м/с")
    e = preds - y
    mae = float(np.mean(np.abs(e)))
    rmse = float(np.sqrt(np.mean(e ** 2)))
    q80 = float(np.quantile(np.abs(e), 0.8))
    cover = float(np.mean(np.abs(e) <= q80))
    say(f"кросс-камерно: MAE {mae:.1f} м/с, RMSE {rmse:.1f}, 80% ±{q80:.1f} м/с, покрытие {cover * 100:.0f}%")

    rng = np.random.default_rng(0)
    idx = rng.permutation(len(x))
    nval = max(1, len(x) // 10)
    va, tr = idx[:nval], idx[nval:]
    final = tt.train_one(x[tr], yn[tr], x[va], yn[va], epochs=a.epochs)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "state_dict": final.state_dict(), "input_dim": int(x.shape[1]),
        "target_mean": ymean, "target_std": ystd, "q80": q80,
        "backbone": "openai/clip-vit-base-patch32",
        "metrics": {"mae": mae, "rmse": rmse, "coverage80": cover, "q80": q80},
        "version": 1, "trained": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }, out)
    report = Path(a.report)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        "# Обучение скорости ветра SkyFinder\n\n"
        f"Дата: {time.strftime('%Y-%m-%d %H:%M')}\n\n"
        f"Кадров: {len(y)}, камер: {len(unique)}\n\n"
        f"- MAE: **{mae:.1f} м/с**\n- RMSE: {rmse:.1f} м/с\n"
        f"- 80%-интервал: ±{q80:.1f} м/с, покрытие {cover * 100:.0f}%\n\n"
        "Данные: SkyFinder / AMOS, метеостанции. Это оценка по кадру, а не измерение.\n",
        encoding="utf-8")
    say(f"модель: {out}")
    say(f"отчёт: {report}")


if __name__ == "__main__":
    main()
