"""Автономное обучение и калибровка голов «Погоды» на Transient Attributes.

Что делает скрипт, без участия человека:
  1. скачивает и распаковывает Transient Attributes (CC-BY 4.0);
  2. читает 40 атрибутов (погода, сезон, время суток, тепло/холод, ветер);
  3. один раз считает эмбеддинги CLIP ViT-B/32 и кэширует их;
  4. обучает небольшую multi-label голову на замороженном backbone;
  5. калибрует вероятности по отложенной выборке;
  6. оценивает погоду/сезон/время/тепло/ветер и пишет отчёт.

Запуск:
    python tools/train_weather.py --download
    python tools/train_weather.py --download --device cuda
    python tools/train_weather.py --limit 200 --device cpu   # быстрый дым-тест

Результат:
    models/weather_heads.pt
    reports/weather_training.md

Данные: http://transattr.cs.brown.edu (CC-BY 4.0, 8571 изображений, 40 атрибутов).
"""
import argparse
import logging
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import ImageFile

ImageFile.LOAD_TRUNCATED_IMAGES = True

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE = "http://transattr.cs.brown.edu/files"
URLS = {
    "annotations.tar": f"{BASE}/annotations.tar",
    "training_test_splits.tar": f"{BASE}/training_test_splits.tar",
    "aligned_images.tar": f"{BASE}/aligned_images.tar",
}
ATTRS_URL = "annotations/attributes.txt"
ANNOT_URL = "annotations/annotations.tsv"

# Группы для отчёта. Сами головы предсказывают все 40 атрибутов.
GROUPS = {
    "weather": ["sunny", "clouds", "fog", "storm", "snow", "rain"],
    "season": ["spring", "summer", "autumn", "winter"],
    "time": ["daylight", "night", "sunrisesunset", "dawndusk", "midday"],
    "temperature": ["warm", "cold", "ice"],
    "wind": ["windy"],
}
RU = {
    "sunny": "ясно", "clouds": "облачно", "fog": "туман", "storm": "гроза",
    "snow": "снег", "rain": "дождь", "spring": "весна", "summer": "лето",
    "autumn": "осень", "winter": "зима", "daylight": "день", "night": "ночь",
    "sunrisesunset": "рассвет/закат", "dawndusk": "сумерки", "midday": "полдень",
    "warm": "тепло", "cold": "холодно", "ice": "лёд", "windy": "ветрено",
}

log = logging.getLogger("grasint.train")


def say(msg):
    print(msg, flush=True)
    log.info(msg)


# --------------------------------------------------------------- загрузка ----
def download(url, dst: Path):
    if dst.exists() and dst.stat().st_size > 0:
        say(f"уже есть: {dst.name} ({dst.stat().st_size / 2**20:.0f} МБ)")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    say(f"скачиваю {dst.name} …")
    req = urllib.request.Request(url, headers={"User-Agent": "GRASINT/1.0 training"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        last = 0.0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if time.time() - last > 2:
                last = time.time()
                pct = f"{done * 100 / total:.0f}%" if total else f"{done / 2**20:.0f} МБ"
                say(f"  {pct}  {done / 2**20:.0f} МБ  ({time.time() - t0:.0f} с)")
    tmp.replace(dst)
    say(f"готово: {dst.name} ({dst.stat().st_size / 2**20:.0f} МБ)")


def extract(tar_path: Path, out_dir: Path):
    marker = out_dir / (tar_path.stem + ".done")
    if marker.exists():
        return
    say(f"распаковываю {tar_path.name} …")
    out_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path) as t:
        t.extractall(out_dir)
    marker.write_text("ok", encoding="utf-8")


def prepare(data_dir: Path, do_download=True):
    if do_download:
        for name in ("annotations.tar", "training_test_splits.tar", "aligned_images.tar"):
            download(f"{BASE}/{name}", data_dir / name)
    else:
        missing = [n for n in ("annotations.tar", "training_test_splits.tar", "aligned_images.tar")
                   if not (data_dir / n).exists()]
        if missing:
            raise SystemExit("нет архивов: " + ", ".join(missing) + "\nЗапустите с --download или положите архивы в " + str(data_dir))
    for name in ("annotations.tar", "training_test_splits.tar"):
        extract(data_dir / name, data_dir)
    extract(data_dir / "aligned_images.tar", data_dir)
    ann = data_dir / ANNOT_URL
    if not ann.exists():
        raise SystemExit(f"не найден {ann} — архив annotations.tar распаковался не туда")
    return ann


# ---------------------------------------------------------------- данные ----
def load_attrs(data_dir: Path):
    p = data_dir / ATTRS_URL
    attrs = [x.strip() for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    if len(attrs) != 40:
        raise SystemExit(f"ожидалось 40 атрибутов, найдено {len(attrs)}")
    return attrs


def load_annotations(data_dir: Path, attrs):
    rows, weights = {}, {}
    for line in (data_dir / ANNOT_URL).read_text(encoding="utf-8").splitlines():
        parts = line.rstrip("\n").split("\t")
        if len(parts) < 2:
            continue
        path = parts[0].strip()
        vals, ws = [], []
        for cell in parts[1:]:
            try:
                score, conf = cell.split(",")
                vals.append(float(score))
                ws.append(1.0 if float(conf) >= 5 else 0.25)
            except ValueError:
                vals.append(0.0)
                ws.append(0.25)
        if len(vals) == len(attrs):
            rows[path] = np.asarray(vals, dtype=np.float32)
            weights[path] = np.asarray(ws, dtype=np.float32)
    if not rows:
        raise SystemExit("annotations.tsv пуст или не разобран")
    return rows, weights


def load_split(data_dir: Path, name: str):
    p = data_dir / name
    if not p.exists():
        return []
    return [x.strip() for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def find_images_root(data_dir: Path, sample: str):
    """Ищем папку, от которой путь вида 00000064/1.jpg существует."""
    parts = Path(sample).parts
    candidates = [data_dir, data_dir / "aligned_images", data_dir / "aligned_images" / "aligned_images"]
    for c in candidates:
        if (c / sample).exists():
            return c
    say("ищу папку с изображениями (один раз)…")
    name = Path(sample).name
    for p in data_dir.rglob(name):
        if len(p.parts) >= len(parts) and Path(*p.parts[-len(parts):]).as_posix() == Path(sample).as_posix():
            return p.parents[len(parts) - 1]
    raise SystemExit(f"не нашёл изображение {sample} под {data_dir}")


# ------------------------------------------------------------- эмбеддинги ----
def load_pil(path, size=512):
    from PIL import Image, ImageOps

    with Image.open(path) as im0:
        try:
            im = ImageOps.exif_transpose(im0).convert("RGB")
        except Exception:  # noqa: BLE001 — повреждённый/обрезанный кадр SkyFinder
            im = im0.convert("RGB")
    im.thumbnail((size, size))
    return im


def extract_embeddings(paths, root: Path, proc, model, device, batch=16):
    import torch

    out = []
    t0 = time.time()
    for i in range(0, len(paths), batch):
        chunk = paths[i:i + batch]
        ims = [load_pil(root / p) for p in chunk]
        inputs = proc(images=ims, return_tensors="pt").to(device)
        with torch.no_grad():
            f = model.get_image_features(**inputs)
            f = f / f.norm(dim=-1, keepdim=True)
        out.append(f.float().cpu().numpy())
        if i % (batch * 10) == 0:
            done = min(i + batch, len(paths))
            speed = done / max(1e-6, time.time() - t0)
            say(f"  эмбеддинги: {done}/{len(paths)} ({speed:.1f} фото/с)")
    return np.concatenate(out, axis=0).astype(np.float32)


def cache_embeddings(data_dir, paths, root, device, batch, force=False):
    cache = data_dir / "embeddings_clip_vitb32.npz"
    if cache.exists() and not force:
        z = np.load(cache, allow_pickle=True)
        if "paths" in z and len(z["paths"]) == len(paths) and list(z["paths"]) == list(paths):
            say(f"эмбеддинги из кэша: {cache.name}")
            return z["emb"]
    say("загружаю CLIP ViT-B/32 …")
    import torch
    from transformers import CLIPModel, CLIPProcessor

    model = CLIPModel.from_pretrained("openai/clip-vit-base-patch32").eval().to(device)
    proc = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")
    try:
        emb = extract_embeddings(paths, root, proc, model, device, batch=batch)
    except Exception as e:  # noqa: BLE001
        if device == "cpu" or "out of memory" not in str(e).lower():
            raise
        say("видеопамяти не хватило — пересчитываю на CPU")
        torch.cuda.empty_cache()
        model.to("cpu")
        emb = extract_embeddings(paths, root, proc, model, "cpu", batch=8)
    np.savez_compressed(cache, paths=np.asarray(paths, dtype=object), emb=emb)
    say(f"эмбеддинги сохранены: {cache.name}")
    return emb


# ---------------------------------------------------------------- модель ----
def build_heads(dim=512, n=40):
    import torch.nn as nn

    return nn.Sequential(
        nn.Linear(dim, 512), nn.GELU(), nn.Dropout(0.15),
        nn.Linear(512, 512), nn.GELU(), nn.Dropout(0.15),
        nn.Linear(512, n),
    )


def fit_heads(x, y, w, xv, yv, wv, epochs=300, lr=1e-3, patience=25):
    import torch
    import torch.nn as nn

    torch.manual_seed(0)
    model = build_heads(x.shape[1], y.shape[1])
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-3)
    lossf = nn.BCEWithLogitsLoss(reduction="none")
    xt, yt, wt = map(lambda a: torch.from_numpy(a), (x, y, w))
    xv_, yv_, wv_ = map(lambda a: torch.from_numpy(a), (xv, yv, wv))
    best, best_state, bad = float("inf"), None, 0
    n = len(xt)
    for ep in range(1, epochs + 1):
        model.train()
        perm = torch.randperm(n)
        total = 0.0
        for i in range(0, n, 256):
            idx = perm[i:i + 256]
            opt.zero_grad()
            loss = (lossf(model(xt[idx]), yt[idx]) * wt[idx]).mean()
            loss.backward()
            opt.step()
            total += float(loss.item()) * len(idx)
        model.eval()
        with torch.no_grad():
            vl = float((lossf(model(xv_), yv_) * wv_).mean())
        if vl < best - 1e-5:
            best, best_state, bad = vl, {k: v.clone() for k, v in model.state_dict().items()}, 0
        else:
            bad += 1
        if ep % 20 == 0 or ep == 1:
            say(f"  эпоха {ep}: val BCE {vl:.4f} (лучшая {best:.4f})")
        if bad >= patience:
            say(f"  ранняя остановка на эпохе {ep}")
            break
    if best_state:
        model.load_state_dict(best_state)
    return model


def calibrate(logits, targets, weights):
    """Подбираем температуру на валидации для каждого атрибута (уменьшает переуверенность).
    Без scipy: сетка из 46 значений, этого более чем достаточно для 40 скаляров."""
    grid = np.linspace(0.5, 5.0, 46)
    temps = []
    for j in range(logits.shape[1]):
        best_t, best_loss = 1.0, float("inf")
        for t in grid:
            z = logits[:, j] / t
            p = np.clip(1 / (1 + np.exp(-z)), 1e-6, 1 - 1e-6)
            loss = float((-(targets[:, j] * np.log(p) + (1 - targets[:, j]) * np.log(1 - p)) * weights[:, j]).mean())
            if loss < best_loss:
                best_t, best_loss = float(t), loss
        temps.append(best_t)
    return np.asarray(temps, dtype=np.float32)


def best_thresholds(probs, targets, weights):
    ths = []
    for j in range(probs.shape[1]):
        best, bt = -1.0, 0.5
        for t in np.linspace(0.2, 0.8, 25):
            pred = probs[:, j] >= t
            true = targets[:, j] >= 0.5
            tp = np.sum(pred & true)
            fp = np.sum(pred & ~true)
            fn = np.sum(~pred & true)
            f1 = 2 * tp / max(1, 2 * tp + fp + fn)
            if f1 > best:
                best, bt = f1, float(t)
        ths.append(bt)
    return np.asarray(ths, dtype=np.float32)


def metrics(y, p, attrs, ths):
    out = {}
    for j, name in enumerate(attrs):
        pred = p[:, j] >= ths[j]
        true = y[:, j] >= 0.5
        tp = int(np.sum(pred & true))
        fp = int(np.sum(pred & ~true))
        fn = int(np.sum(~pred & true))
        out[name] = {"precision": tp / max(1, tp + fp), "recall": tp / max(1, tp + fn),
                     "f1": 2 * tp / max(1, 2 * tp + fp + fn)}
    return out


def group_scores(p, attrs, group):
    idx = [attrs.index(a) for a in GROUPS[group] if a in attrs]
    q = p[:, idx]
    q = q / np.maximum(q.sum(1, keepdims=True), 1e-6)
    return idx, q


def group_top1(y, p, attrs, group, q=None):
    idx, q0 = group_scores(p, attrs, group)
    q = q if q is not None else q0
    yq = y[:, idx]
    yq = yq / np.maximum(yq.sum(1, keepdims=True), 1e-6)
    pred = q.argmax(1)
    true = yq.argmax(1)
    acc = float((pred == true).mean())
    conf = q.max(1)
    ece = 0.0
    for lo in np.linspace(0, 1, 11)[:-1]:
        m = (conf >= lo) & (conf < lo + 0.1)
        if m.any():
            ece += m.mean() * abs(float((pred[m] == true[m]).mean()) - float(conf[m].mean()))
    return acc, float(ece), [GROUPS[group][i] for i in pred[:5]]


def _ece(q, yq):
    pred, true = q.argmax(1), yq.argmax(1)
    conf = q.max(1)
    ece = 0.0
    for lo in np.linspace(0, 1, 11)[:-1]:
        m = (conf >= lo) & (conf < lo + 0.1)
        if m.any():
            ece += m.mean() * abs(float((pred[m] == true[m]).mean()) - float(conf[m].mean()))
    return float(ece)


def fit_group_temp(q, yq):
    """Температура для группы: q^(1/T) с перенормировкой, минимизируем ECE на валидации."""
    q = np.clip(q, 1e-8, 1.0)
    best_t, best = 1.0, float("inf")
    for t in np.linspace(0.5, 5.0, 46):
        qq = apply_group_temp(q, t)
        e = _ece(qq, yq)
        if e < best:
            best_t, best = float(t), e
    return best_t


def apply_group_temp(q, t):
    qq = np.power(np.clip(q, 1e-8, 1.0), 1.0 / t)
    return qq / np.maximum(qq.sum(1, keepdims=True), 1e-9)


def write_report(path: Path, attrs, metrics_all, group_metrics, n_train, n_val, n_test, temps, ths):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Обучение голов погоды", "",
             f"Дата: {time.strftime('%Y-%m-%d %H:%M')}", "",
             f"Train: {n_train}, val: {n_val}, test: {n_test}", "",
             "## Группы", ""]
    for name, (acc, ece) in group_metrics.items():
        lines.append(f"- **{name}**: top-1 {acc * 100:.1f}%, ECE {ece * 100:.1f}%")
    lines += ["", "## Атрибуты (F1 на отложенной выборке)", ""]
    for name in attrs:
        m = metrics_all.get(name, {})
        lines.append(f"- `{name}`: F1 {m.get('f1', 0):.2f}, precision {m.get('precision', 0):.2f}, recall {m.get('recall', 0):.2f}")
    lines += ["", "## Калибровка", "",
              f"Температуры: min {temps.min():.2f}, max {temps.max():.2f}, средняя {temps.mean():.2f}",
              f"Порогов: {len(ths)}", "",
              "Данные: Transient Attributes (CC-BY 4.0). Это субъективные краудсорсинговые оценки, а не метеостанция."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ main ----
def main():
    ap = argparse.ArgumentParser(description="Обучение голов погоды GRASINT на Transient Attributes")
    ap.add_argument("--data-dir", default=str(ROOT / "data" / "transient_attributes"))
    ap.add_argument("--out", default=str(ROOT / "models" / "weather_heads.pt"))
    ap.add_argument("--report", default=str(ROOT / "reports" / "weather_training.md"))
    ap.add_argument("--download", action="store_true", help="скачать архивы (~1,9 ГБ)")
    ap.add_argument("--limit", type=int, default=0, help="ограничить число изображений для дым-теста")
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--epochs", type=int, default=300)
    ap.add_argument("--force-embeddings", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    data = Path(a.data_dir).expanduser().resolve()
    prepare(data, a.download)
    attrs = load_attrs(data)
    ann, weights = load_annotations(data, attrs)
    train_paths = load_split(data, "random_split/training.txt") or sorted(ann)
    val_paths = load_split(data, "random_split/test.txt") or train_paths[:max(1, len(train_paths) // 5)]
    test_paths = load_split(data, "holdout_split/test.txt") or val_paths
    train_paths = [p for p in train_paths if p in ann]
    val_paths = [p for p in val_paths if p in ann]
    test_paths = [p for p in test_paths if p in ann]
    if a.limit:
        train_paths = train_paths[:a.limit]
        val_paths = val_paths[:max(1, a.limit // 4)]
        test_paths = test_paths[:max(1, a.limit // 4)]
    if not test_paths:
        test_paths = val_paths[:max(1, len(val_paths) // 2)]
    all_paths = train_paths + val_paths + test_paths
    if not all_paths:
        raise SystemExit("не выбрано ни одного изображения")
    root = find_images_root(data, all_paths[0])
    say(f"изображения: {root}")

    import torch
    if a.device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    else:
        device = a.device
    say(f"устройство: {device}")

    emb = cache_embeddings(data, all_paths, root, device, a.batch_size, a.force_embeddings)
    pos = {p: i for i, p in enumerate(all_paths)}
    x = emb
    y = np.stack([ann[p] for p in all_paths])
    w = np.stack([weights[p] for p in all_paths])
    itr = np.asarray([pos[p] for p in train_paths])
    iva = np.asarray([pos[p] for p in val_paths])
    ite = np.asarray([pos[p] for p in test_paths])
    say(f"train {len(itr)}, val {len(iva)}, test {len(ite)}")

    model = fit_heads(x[itr], y[itr], w[itr], x[iva], y[iva], w[iva], epochs=a.epochs)
    model.eval()
    with torch.no_grad():
        logits_va = model(torch.from_numpy(x[iva])).numpy()
        logits_te = model(torch.from_numpy(x[ite])).numpy()
    temps = calibrate(logits_va, y[iva], w[iva])
    p_va = 1 / (1 + np.exp(-(logits_va / temps[None, :])))
    p_te = 1 / (1 + np.exp(-(logits_te / temps[None, :])))
    ths = best_thresholds(p_va, y[iva], w[iva])
    group_temps = {}
    for g in ("weather", "season", "time"):
        idx, q_va = group_scores(p_va, attrs, g)
        yq_va = y[iva][:, idx]
        yq_va = yq_va / np.maximum(yq_va.sum(1, keepdims=True), 1e-6)
        group_temps[g] = fit_group_temp(q_va, yq_va)
    metrics_all = metrics(y[ite], p_te, attrs, ths)
    group_metrics = {}
    for g in ("weather", "season", "time"):
        idx, q_te = group_scores(p_te, attrs, g)
        q_te = apply_group_temp(q_te, group_temps[g])
        acc, ece, _ = group_top1(y[ite], p_te, attrs, g, q=q_te)
        group_metrics[g] = (acc, ece)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "state_dict": model.state_dict(), "attributes": attrs, "backbone": "openai/clip-vit-base-patch32",
        "input_dim": int(x.shape[1]), "temperatures": temps, "thresholds": ths,
        "group_temperatures": group_temps,
        "metrics": {"attributes": metrics_all, "groups": {k: {"top1": v[0], "ece": v[1]} for k, v in group_metrics.items()}},
        "version": 1, "trained": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }, out)
    write_report(Path(a.report), attrs, metrics_all, group_metrics, len(itr), len(iva), len(ite), temps, ths)
    say("температуры групп: " + ", ".join(f"{k} {v:.2f}" for k, v in group_temps.items()))
    say(f"модель: {out}")
    say(f"отчёт: {a.report}")
    for g, (acc, ece) in group_metrics.items():
        say(f"  {g}: top-1 {acc * 100:.1f}%, ECE {ece * 100:.1f}%")
    say("готово")


if __name__ == "__main__":
    main()
