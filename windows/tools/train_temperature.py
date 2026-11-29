"""Обучение числовой температуры по SkyFinder.

SkyFinder: ~8 000 кадров с 5 вебкамер, у каждого — реальная температура с метеостанции.
Скрипт сам скачивает архивы камер, метаданные, считает CLIP-эмбеддинги, обучает
регрессию температуры с честной проверкой «по камерам» и калибрует 80%-интервал.

Запуск:
    python tools/train_temperature.py --download
    python tools/train_temperature.py --limit 1000 --device cpu

Результат:
    models/weather_temp.pt
    reports/temperature_training.md
"""
import argparse
import csv
import logging
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import train_weather as tw  # noqa: E402

log = logging.getLogger("grasint.temp")
BASE = "https://zenodo.org/records/5884485/files"
META_URL = "https://cs.valdosta.edu/~rpmihail/skyfinder/analysis/complete_table_with_mcr.csv"
CAMERAS = ["10917", "10066", "10870", "1093", "11160"]


def say(msg):
    print(msg, flush=True)
    log.info(msg)


def download(url, dst: Path, timeout=120):
    if dst.exists() and dst.stat().st_size > 0:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    say(f"скачиваю {dst.name} …")
    req = urllib.request.Request(url, headers={"User-Agent": "GRASINT/1.0 training"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if total and done % (50 << 20) < (1 << 20):
                say(f"  {done * 100 / total:.0f}%")
    tmp.replace(dst)
    say(f"готово: {dst.name} ({dst.stat().st_size / 2**20:.0f} МБ)")


def prepare(data: Path, do_download: bool):
    data.mkdir(parents=True, exist_ok=True)
    meta = data / "complete_table_with_mcr.csv"
    if do_download:
        try:
            download(META_URL, meta)
        except Exception as e:  # noqa: BLE001
            say(f"метаданные не скачались: {e}")
    if not meta.exists():
        raise SystemExit(f"нет {meta}; запустите с --download")
    zdir = data / "zips"
    idir = data / "images"
    zdir.mkdir(exist_ok=True)
    idir.mkdir(exist_ok=True)
    for cam in CAMERAS:
        z = zdir / f"{cam}.zip"
        if z.exists() and not zipfile.is_zipfile(z):
            say(f"{z.name} недокачан/повреждён — удаляю")
            z.unlink()
        if do_download:
            download(f"{BASE}/{cam}.zip", z)
        if not z.exists():
            raise SystemExit(f"нет {z}; запустите с --download")
        marker = idir / f"{cam}.done"
        if not marker.exists():
            try:
                with zipfile.ZipFile(z) as zf:
                    zf.extractall(idir)
                marker.write_text("ok", encoding="utf-8")
            except zipfile.BadZipFile:
                say(f"{z.name} битый — удаляю, скачайте заново")
                z.unlink(missing_ok=True)
                raise
    return meta, idir


def load_rows(meta: Path, idir: Path, limit=0):
    rows = []
    with open(meta, newline="", encoding="utf-8", errors="replace") as f:
        for r in csv.DictReader(f):
            cam = str(r.get("CamId") or "").strip()
            name = str(r.get("Filename") or "").strip()
            try:
                t = float(r.get("TempM"))
            except (TypeError, ValueError):
                continue
            if not cam or not name or t <= -100 or t > 60:
                continue
            p = idir / cam / name
            if p.is_file():
                rows.append((p, t, cam))
    if not rows:
        raise SystemExit("не найдено ни одного изображения с температурой")
    say(f"кадров с температурой: {len(rows)}; камеры: {', '.join(sorted({x[2] for x in rows}))}")
    if limit:
        rng = np.random.default_rng(0)
        idx = rng.choice(len(rows), size=min(limit, len(rows)), replace=False)
        rows = [rows[i] for i in idx]
    return rows


def embeddings(data: Path, rows, device, batch, force=False):
    cache = data / "embeddings_skyfinder.npz"
    paths = [str(p) for p, _, _ in rows]
    if cache.exists() and not force:
        z = np.load(cache, allow_pickle=True)
        if list(z["paths"]) == paths:
            say("эмбеддинги из кэша")
            return z["emb"]
    say("загружаю CLIP ViT-B/32 …")
    from transformers import CLIPModel, CLIPProcessor

    model = CLIPModel.from_pretrained("openai/clip-vit-base-patch32").eval().to(device)
    proc = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")
    emb = tw.extract_embeddings(paths, Path("/"), proc, model, device, batch=batch)
    np.savez_compressed(cache, paths=np.asarray(paths, dtype=object), emb=emb)
    say(f"эмбеддинги сохранены: {cache.name}")
    return emb


def net(dim=512):
    import torch.nn as nn

    return nn.Sequential(
        nn.Linear(dim, 512), nn.GELU(), nn.Dropout(0.2),
        nn.Linear(512, 256), nn.GELU(), nn.Dropout(0.2),
        nn.Linear(256, 1),
    )


def train_one(x, y, xt, yt, epochs=200, lr=1e-3):
    import torch
    import torch.nn as nn

    torch.manual_seed(0)
    model = net(x.shape[1])
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-3)
    lossf = nn.SmoothL1Loss()
    xt_ = torch.from_numpy(x)
    yt_ = torch.from_numpy(y).float().view(-1, 1)
    xv = torch.from_numpy(xt)
    yv = torch.from_numpy(yt).float().view(-1, 1)
    best, state, bad = float("inf"), None, 0
    for _ep in range(1, epochs + 1):
        model.train()
        perm = torch.randperm(len(xt_))
        for i in range(0, len(xt_), 256):
            idx = perm[i:i + 256]
            opt.zero_grad()
            loss = lossf(model(xt_[idx]), yt_[idx])
            loss.backward()
            opt.step()
        model.eval()
        with torch.no_grad():
            vl = float(lossf(model(xv), yv))
        if vl < best - 1e-4:
            best, state, bad = vl, {k: v.clone() for k, v in model.state_dict().items()}, 0
        else:
            bad += 1
        if bad >= 25:
            break
    if state:
        model.load_state_dict(state)
    return model


def predict(model, x):
    import torch

    model.eval()
    with torch.no_grad():
        return model(torch.from_numpy(x)).numpy().reshape(-1)


def metrics(y, p):
    e = p - y
    return {"mae": float(np.mean(np.abs(e))), "rmse": float(np.sqrt(np.mean(e ** 2))),
            "bias": float(np.mean(e)), "n": int(len(y))}


def main():
    ap = argparse.ArgumentParser(description="Обучение температуры по SkyFinder")
    ap.add_argument("--data-dir", default=str(ROOT / "data" / "skyfinder"))
    ap.add_argument("--out", default=str(ROOT / "models" / "weather_temp.pt"))
    ap.add_argument("--report", default=str(ROOT / "reports" / "temperature_training.md"))
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--force-embeddings", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    data = Path(a.data_dir).expanduser().resolve()
    meta, idir = prepare(data, a.download)
    rows = load_rows(meta, idir, a.limit)
    import torch
    device = "cuda" if (a.device == "auto" and torch.cuda.is_available()) else ("cpu" if a.device == "auto" else a.device)
    say(f"устройство: {device}")
    x = embeddings(data, rows, device, a.batch_size, a.force_embeddings)
    y = np.asarray([t for _, t, _ in rows], dtype=np.float32)
    cams = np.asarray([c for _, _, c in rows])
    ymean, ystd = float(y.mean()), float(y.std() or 1.0)
    yn = (y - ymean) / ystd
    say(f"температура: {y.min():.1f}…{y.max():.1f} °C, среднее {ymean:.1f}, std {ystd:.1f}")

    unique = sorted(set(cams))
    preds = np.zeros(len(y), dtype=np.float32)
    for cam in unique:
        te = cams == cam
        # валидация — другая камера, чтобы не подгонять порог по тесту
        val_cam = unique[(unique.index(cam) + 1) % len(unique)]
        va = cams == val_cam
        tr = ~(te | va)
        m = train_one(x[tr], yn[tr], x[va], yn[va], epochs=a.epochs)
        preds[te] = predict(m, x[te]) * ystd + ymean
        say(f"  камера {cam}: MAE {np.mean(np.abs(preds[te] - y[te])):.1f} °C")
    overall = metrics(y, preds)
    resid = np.abs(preds - y)
    q80 = float(np.quantile(resid, 0.8))
    cover80 = float(np.mean(resid <= q80))
    say(f"кросс-камерная проверка: MAE {overall['mae']:.1f} °C, RMSE {overall['rmse']:.1f}, "
        f"80%-интервал ±{q80:.1f} °C, покрытие {cover80 * 100:.0f}%")

    # финальная модель на всех данных; ранняя остановка на 10% случайной валидации
    rng = np.random.default_rng(0)
    idx = rng.permutation(len(x))
    nval = max(1, len(x) // 10)
    va, tr = idx[:nval], idx[nval:]
    final = train_one(x[tr], yn[tr], x[va], yn[va], epochs=a.epochs)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "state_dict": final.state_dict(), "input_dim": int(x.shape[1]),
        "target_mean": ymean, "target_std": ystd, "q80": q80,
        "backbone": "openai/clip-vit-base-patch32",
        "metrics": {"cross_camera": overall, "coverage80": cover80, "q80": q80,
                    "per_camera": {c: metrics(y[cams == c], preds[cams == c]) for c in unique}},
        "cameras": unique, "version": 1, "trained": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }, out)
    report = Path(a.report)
    report.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Обучение температуры SkyFinder", "",
             f"Дата: {time.strftime('%Y-%m-%d %H:%M')}", "",
             f"Кадров: {len(y)}, камер: {len(unique)}", "",
             "## Кросс-камерная проверка", "",
             f"- MAE: **{overall['mae']:.1f} °C**",
             f"- RMSE: {overall['rmse']:.1f} °C",
             f"- Смещение: {overall['bias']:+.1f} °C",
             f"- 80%-интервал: ±{q80:.1f} °C, покрытие {cover80 * 100:.0f}%", "",
             "## По камерам", ""]
    for c in unique:
        m = metrics(y[cams == c], preds[cams == c])
        lines.append(f"- `{c}`: MAE {m['mae']:.1f} °C, RMSE {m['rmse']:.1f} °C, n={m['n']}")
    lines += ["", "Данные: SkyFinder (Mihail et al., WACV 2016), метеостанции AMOS.",
              "Это оценка по одному кадру, а не измерение."]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    say(f"модель: {out}")
    say(f"отчёт: {report}")


if __name__ == "__main__":
    main()
