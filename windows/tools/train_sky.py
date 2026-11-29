"""Дообучение головы «состояние неба» на SkyFinder (бесплатно, локально).

Зачем: общая модель погоды путает снег на земле с облачностью и плохо видит ночное
небо. SkyFinder — 9,5 тыс. кадров с 5 вебкамер, у каждого есть метка Conds
(Clear / Cloudy / Rain / Snow / Fog) и время. Эмбеддинги CLIP уже посчитаны.

Проверка честная: «по камерам» (обучение на 4, тест на пятой), а не случайным
перемешиванием соседних кадров.

Запуск:
    python tools/train_sky.py
Результат:
    assets/weather_sky.pt
    reports/sky_training.md
"""
import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

NPZ = ROOT / "data" / "skyfinder" / "embeddings_skyfinder.npz"
CSV = ROOT / "data" / "skyfinder" / "complete_table_with_mcr.csv"
OUT = ROOT / "assets" / "weather_sky.pt"
REPORT = ROOT / "reports" / "sky_training.md"

GROUPS = {
    "ясно": {"Clear"},
    "переменно": {"Partly Cloudy", "Scattered Clouds"},
    "облачно": {"Mostly Cloudy", "Overcast"},
    "дождь": {"Rain", "Light Rain", "Light Rain Showers", "Light Drizzle", "Drizzle"},
    "снег": {"Snow", "Light Snow", "Light Snow Showers", "Snow Showers"},
    "туман": {"Fog", "Mist", "Light Freezing Fog", "Freezing Fog", "Haze"},
}
LABEL = {src: name for name, srcs in GROUPS.items() for src in srcs}
CLASSES = list(GROUPS)


def load():
    z = np.load(NPZ, allow_pickle=True)
    paths = [str(p) for p in z["paths"]]
    emb = np.asarray(z["emb"], dtype=np.float32)
    rows = {}
    with open(CSV, newline="", encoding="utf-8", errors="ignore") as f:
        for r in csv.DictReader(f):
            rows[r["Filename"]] = r
    X, y, cam, hour = [], [], [], []
    for i, p in enumerate(paths):
        r = rows.get(Path(p).name)
        if not r:
            continue
        label = LABEL.get((r.get("Conds") or "").strip())
        if not label:
            continue
        X.append(emb[i])
        y.append(CLASSES.index(label))
        cam.append(Path(p).parent.name)
        try:
            hour.append(int(float(r.get("Hour") or 12)))
        except ValueError:
            hour.append(12)
    X = np.asarray(X, dtype=np.float32)
    X /= np.maximum(np.linalg.norm(X, axis=1, keepdims=True), 1e-6)
    return X, np.asarray(y, dtype=np.int64), np.asarray(cam), np.asarray(hour)


class Head(nn.Module):
    def __init__(self, dim=512, n=len(CLASSES)):
        super().__init__()
        self.net = nn.Sequential(nn.Linear(dim, 256), nn.ReLU(), nn.Dropout(0.25),
                                 nn.Linear(256, n))

    def forward(self, x):
        return self.net(x)


def train_one(X, y, epochs=40, seed=0):
    torch.manual_seed(seed)
    net = Head(X.shape[1])
    opt = torch.optim.AdamW(net.parameters(), lr=1e-3, weight_decay=1e-3)
    counts = Counter(y.tolist())
    weight = torch.tensor([len(y) / (len(CLASSES) * max(1, counts.get(i, 0))) for i in range(len(CLASSES))],
                          dtype=torch.float32)
    loss_fn = nn.CrossEntropyLoss(weight=weight)
    tx, ty = torch.from_numpy(X), torch.from_numpy(y)
    n = len(tx)
    for _ in range(epochs):
        net.train()
        perm = torch.randperm(n)
        for i in range(0, n, 256):
            idx = perm[i:i + 256]
            opt.zero_grad()
            loss = loss_fn(net(tx[idx]), ty[idx])
            loss.backward()
            opt.step()
    return net


@torch.no_grad()
def predict(net, X):
    net.eval()
    out = []
    for i in range(0, len(X), 512):
        out.append(net(torch.from_numpy(X[i:i + 512])).softmax(-1).numpy())
    return np.concatenate(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=40)
    a = ap.parse_args()
    X, y, cam, hour = load()
    print(f"кадров: {len(X)}, классы: {dict(Counter(CLASSES[i] for i in y))}")
    folds = sorted(set(cam.tolist()))
    all_true, all_pred = [], []
    per_cam = {}
    for test_cam in folds:
        tr = cam != test_cam
        te = cam == test_cam
        if te.sum() < 50 or tr.sum() < 500:
            continue
        net = train_one(X[tr], y[tr], a.epochs)
        p = predict(net, X[te])
        pred = p.argmax(1)
        acc = float((pred == y[te]).mean())
        per_cam[test_cam] = (acc, int(te.sum()))
        all_true.append(y[te])
        all_pred.append(pred)
        print(f"камера {test_cam}: acc {acc * 100:.1f}% (n={int(te.sum())})")
    yt = np.concatenate(all_true)
    yp = np.concatenate(all_pred)
    acc = float((yt == yp).mean())
    print(f"общая точность по камерам: {acc * 100:.1f}%")
    # финальная модель на всех данных
    net = train_one(X, y, a.epochs)
    torch.save({"state": net.state_dict(), "classes": CLASSES, "dim": int(X.shape[1])}, OUT)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Обучение головы «состояние неба» (SkyFinder)", "",
             f"Кадров: {len(X)}; камер: {len(folds)}; классов: {len(CLASSES)}", "",
             "## Проверка по камерам", "", f"- Точность: **{acc * 100:.1f}%**", ""]
    for k, (v, n) in per_cam.items():
        lines.append(f"- камера `{k}`: {v * 100:.1f}% (n={n})")
    lines += ["", "## Классы", "", ", ".join(CLASSES), "",
              "Модель: CLIP-эмбеддинг → MLP. Данные: SkyFinder (WACV 2016), метки Conds."]
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("сохранено:", OUT)


if __name__ == "__main__":
    main()
