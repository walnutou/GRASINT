"""Калибровка уверенности голов погоды: точная температура по группам.

Меняет только уверенность, не метки: argmax остаётся прежним. Температура
подбирается на валидации мелкой сеткой (минимум ECE), проверяется на holdout.

Запуск:
    python tools/calibrate_heads.py --device cuda
Результат:
    models/weather_heads_cal.pt
    reports/weather_calibration.md
"""
import argparse
import sys
import time
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import train_weather as tw  # noqa: E402
from core import weather_heads  # noqa: E402

DATA = ROOT / "data" / "transient_attributes"
SRC = ROOT / "models" / "weather_heads.pt"
OUT = ROOT / "models" / "weather_heads_cal.pt"
REPORT = ROOT / "reports" / "weather_calibration.md"


def ece(q, yq):
    pred, true = q.argmax(1), yq.argmax(1)
    conf = q.max(1)
    out = 0.0
    for lo in np.linspace(0, 1, 11)[:-1]:
        m = (conf >= lo) & (conf < lo + 0.1)
        if m.any():
            out += m.mean() * abs(float((pred[m] == true[m]).mean()) - float(conf[m].mean()))
    return float(out)


def flat(q, t):
    r = np.power(np.clip(q, 1e-9, 1.0), 1.0 / max(t, 1e-3))
    return r / np.maximum(r.sum(1, keepdims=True), 1e-12)


def fit_temp(q, yq):
    best_t, best = 1.0, float("inf")
    for t in np.linspace(0.12, 1.5, 277):
        e = ece(flat(q, t), yq)
        if e < best:
            best_t, best = float(t), e
    return best_t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    ap.add_argument("--model", default=str(SRC))
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    device = "cuda" if (a.device == "cuda" and torch.cuda.is_available()) else "cpu"
    print("устройство:", device)

    attrs = tw.load_attrs(DATA)
    ann, _ = tw.load_annotations(DATA, attrs)
    val = [p for p in tw.load_split(DATA, "random_split/test.txt") if p in ann]
    test = [p for p in tw.load_split(DATA, "holdout_split/test.txt") if p in ann] or val[:len(val) // 2]
    z = np.load(DATA / "embeddings_clip_vitb32.npz", allow_pickle=True)
    pos = {p: i for i, p in enumerate(z["paths"])}
    emb = np.asarray(z["emb"], dtype=np.float32)
    emb /= np.maximum(np.linalg.norm(emb, axis=1, keepdims=True), 1e-6)

    def xy(paths):
        idx = [pos[p] for p in paths if p in pos]
        return emb[idx], np.stack([ann[z["paths"][i]] for i in idx])

    xv, yv = xy(val)
    xt, yt = xy(test)
    payload = torch.load(a.model, map_location="cpu", weights_only=False)
    heads = weather_heads.Heads(payload)
    net = heads.net.to(device).eval()
    with torch.no_grad():
        lv = net(torch.from_numpy(xv).to(device)).cpu().numpy()
        lt = net(torch.from_numpy(xt).to(device)).cpu().numpy()

    temps = np.asarray(payload["temperatures"], dtype=np.float32)
    old = dict(payload.get("group_temperatures") or {})
    new, lines = {}, []
    for group in ("weather", "season", "time"):
        names = weather_heads.GROUPS[group]
        idx = [attrs.index(nm) for nm in names if nm in attrs]
        yqv = yv[:, idx]
        yqv /= np.maximum(yqv.sum(1, keepdims=True), 1e-6)
        yqt = yt[:, idx]
        yqt /= np.maximum(yqt.sum(1, keepdims=True), 1e-6)
        pv = 1 / (1 + np.exp(-(lv[:, idx] / temps[idx])))
        pt = 1 / (1 + np.exp(-(lt[:, idx] / temps[idx])))
        qv = pv / np.maximum(pv.sum(1, keepdims=True), 1e-9)
        qt = pt / np.maximum(pt.sum(1, keepdims=True), 1e-9)
        e_old = ece(flat(qt, old.get(group, 1.0)), yqt)
        t = fit_temp(qv, yqv)
        q_te = flat(qt, t)
        new[group] = t
        e_new = ece(q_te, yqt)
        acc = float((q_te.argmax(1) == yqt.argmax(1)).mean())
        lines.append((group, e_old, e_new, acc, t))
        print(f"{group}: ECE {e_old*100:.1f}% -> {e_new*100:.1f}% | top-1 {acc*100:.1f}% | T={t:.2f}")

    payload = dict(payload)
    payload["group_temperatures"] = new
    payload["calibrated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    payload["calibration_note"] = "температура группы подобрана мелкой сеткой по ECE на валидации"
    torch.save(payload, a.out)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    rep = ["# Калибровка уверенности погоды", "", f"Дата: {time.strftime('%Y-%m-%d %H:%M')}",
           f"Устройство: {device}", "", "| группа | ECE было | ECE стало | top-1 | T |",
           "|---|---|---|---|---|"]
    for g, eo, en, acc, t in lines:
        rep.append(f"| {g} | {eo*100:.1f}% | {en*100:.1f}% | {acc*100:.1f}% | {t:.2f} |")
    rep += ["", "Метки не менялись: argmax тот же, изменилась только уверенность."]
    REPORT.write_text("\n".join(rep) + "\n", encoding="utf-8")
    print("модель:", a.out)
    print("отчёт:", REPORT)


if __name__ == "__main__":
    main()
