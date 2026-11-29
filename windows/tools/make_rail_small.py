"""Датасет мелких объектов ЖД из текущей разметки RailSem19.

Вырезает вокруг светофоров, знаков, стрелок и упоров кроп с запасом, увеличивает
до 640×640 и переносит все рамки, попавшие в кроп. Редкие классы повторяются.
Плюс небольшая доля исходных кадров, чтобы модель не забыла контекст.

Результат: data/railsem19/yolo_small (data.yaml, train/val).
"""
import argparse
import random
from collections import defaultdict
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "railsem19" / "yolo_v2"
DST = ROOT / "data" / "railsem19" / "yolo_small"

TARGETS = {
    "track-signal": 2600, "track-sign": 2600, "switch": 2600,
    "switch-indicator": 1500, "buffer-stop": 400, "crossing": 1000, "pole": 800,
}
SMALL_PX = 64          # объект считается мелким, если его большая сторона ≤ 64 px
ORIGINAL_SHARE = 0.18  # доля исходных кадров


def names():
    out = []
    for line in (SRC / "data.yaml").read_text(encoding="utf-8").splitlines():
        if line.strip().startswith(tuple("0123456789")):
            out.append(line.split(":", 1)[1].strip())
    return out


def boxes(path, w, h):
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        p = line.split()
        if len(p) < 5:
            continue
        c = int(p[0])
        cx, cy, bw, bh = (float(x) for x in p[1:5])
        out.append((c, cx * w, cy * h, bw * w, bh * h))
    return out


def crop(im, box, names_list, all_boxes, size=640, ctx=None):
    c, cx, cy, bw, bh = box
    side = ctx or max(160.0, min(700.0, max(bw, bh) * 3.0))
    x0 = min(max(0.0, cx - side / 2), max(0.0, im.width - side))
    y0 = min(max(0.0, cy - side / 2), max(0.0, im.height - side))
    x1, y1 = min(im.width, x0 + side), min(im.height, y0 + side)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return None
    patch = im.crop((int(x0), int(y0), int(x1), int(y1))).resize((size, size), Image.Resampling.LANCZOS)
    labels = []
    for cc, bx, by, bwd, bht in all_boxes:
        ix0, iy0 = max(bx - bwd / 2, x0), max(by - bht / 2, y0)
        ix1, iy1 = min(bx + bwd / 2, x1), min(by + bht / 2, y1)
        if ix1 - ix0 < 3 or iy1 - iy0 < 3:
            continue
        nx = ((ix0 + ix1) / 2 - x0) / (x1 - x0)
        ny = ((iy0 + iy1) / 2 - y0) / (y1 - y0)
        nw = (ix1 - ix0) / (x1 - x0)
        nh = (iy1 - iy0) / (y1 - y0)
        labels.append(f"{cc} {nx:.6f} {ny:.6f} {nw:.6f} {nh:.6f}")
    return patch, labels


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    cls = names()
    idx = {n: i for i, n in enumerate(cls)}
    caps = {idx[k]: v for k, v in TARGETS.items() if k in idx}
    DST.mkdir(parents=True, exist_ok=True)
    made = defaultdict(int)
    total = 0
    for split in ("train", "val"):
        (DST / split / "images").mkdir(parents=True, exist_ok=True)
        (DST / split / "labels").mkdir(parents=True, exist_ok=True)
        frames = sorted((SRC / split / "labels").glob("*.txt"))
        rng.shuffle(frames)
        originals = set(rng.sample(frames, max(1, int(len(frames) * ORIGINAL_SHARE))))
        for lab in frames:
            img = SRC / split / "images" / (lab.stem + ".jpg")
            if not img.is_file():
                continue
            if lab in originals:
                dst_img = DST / split / "images" / f"{lab.stem}__orig.jpg"
                dst_lab = DST / split / "labels" / f"{lab.stem}__orig.txt"
                try:
                    dst_img.symlink_to(img.resolve())
                except OSError:
                    continue
                dst_lab.write_text(lab.read_text(encoding="utf-8"), encoding="utf-8")
                total += 1
            try:
                with Image.open(img) as src:
                    src = src.convert("RGB")
                    W, H = src.size
                    bs = boxes(lab, W, H)
                    targets = [(c, cx, cy, w, h) for c, cx, cy, w, h in bs
                               if c in caps and max(w, h) <= SMALL_PX]
                    rng.shuffle(targets)
                    for k, box in enumerate(targets[:3]):
                        c = box[0]
                        if made[c] >= caps[c]:
                            continue
                        got = crop(src, box, cls, bs)
                        if not got:
                            continue
                        patch, labels = got
                        if not labels:
                            continue
                        stem = f"{lab.stem}_{cls[c]}_{k}"
                        patch.save(DST / split / "images" / f"{stem}.jpg", quality=92)
                        (DST / split / "labels" / f"{stem}.txt").write_text(
                            "\n".join(labels) + "\n", encoding="utf-8")
                        made[c] += 1
                        total += 1
            except Exception:  # noqa: BLE001
                continue
            if all(made[c] >= caps[c] for c in caps):
                pass
    yaml = [f"path: {DST}", "train: train/images", "val: val/images", "names:"]
    yaml += [f"  {i}: {n}" for i, n in enumerate(cls)]
    (DST / "data.yaml").write_text("\n".join(yaml) + "\n", encoding="utf-8")
    print("всего кадров:", total)
    for c, n in sorted(made.items()):
        print(f"  {cls[c]}: {n}")
    print("data.yaml:", DST / "data.yaml")


if __name__ == "__main__":
    main()
