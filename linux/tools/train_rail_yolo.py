"""RailSem19 (Mendeley-копия) → YOLO-датасет → обучение детектора ЖД.

Данные: data/railsem19/Railsem19/{jpgs,jsons}
Результат: data/railsem19/yolo + runs/rail_yolo
"""
import argparse
import json
import os
import random
import shutil
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "railsem19"


MERGE = {
    "rail-occluder": "rail",
    "switch-left": "switch", "switch-right": "switch",
    "switch-static": "switch", "switch-unknown": "switch",
    "track-sign-front": "track-sign",
    "track-signal-front": "track-signal", "track-signal-back": "track-signal",
}


def prepare(src: Path, dst: Path, val_ratio=0.12, merge=False):
    imgs = src / "Railsem19" / "jpgs"
    jsons = src / "Railsem19" / "jsons"
    if not imgs.exists() or not jsons.exists():
        raise SystemExit(f"нет {imgs} или {jsons}")
    by_frame = defaultdict(list)
    classes = set()
    for jp in jsons.glob("*.json"):
        try:
            d = json.loads(jp.read_text(encoding="utf-8"))
        except Exception:
            continue
        frame = str(d.get("frame") or jp.stem.split("-")[0]).strip()
        if not frame:
            continue
        w, h = float(d.get("imgWidth") or 0), float(d.get("imgHeight") or 0)
        if w <= 0 or h <= 0:
            continue
        for o in d.get("objects") or []:
            lab = str(o.get("label") or "").strip()
            bb = o.get("boundingbox")
            if not lab:
                continue
            if not (isinstance(bb, list) and len(bb) == 4):
                pts = []
                pp = o.get("polyline-pair")
                if isinstance(pp, list):
                    for line in pp:
                        if isinstance(line, list):
                            pts.extend(line)
                pg = o.get("polygon")
                if isinstance(pg, list):
                    pts.extend(pg)
                pts = [q for q in pts if isinstance(q, list) and len(q) >= 2]
                if not pts:
                    continue
                xs = [float(q[0]) for q in pts]
                ys = [float(q[1]) for q in pts]
                bb = [min(xs), min(ys), max(xs), max(ys)]
            try:
                x0, y0, x1, y1 = (float(x) for x in bb)
            except (TypeError, ValueError):
                continue
            x0, x1 = sorted((max(0, x0), min(w, x1)))
            y0, y1 = sorted((max(0, y0), min(h, y1)))
            if x1 - x0 < 2 or y1 - y0 < 2:
                continue
            if merge:
                lab = MERGE.get(lab, lab)
            box = (round((x0 + x1) / 2 / w, 6), round((y0 + y1) / 2 / h, 6),
                   round((x1 - x0) / w, 6), round((y1 - y0) / h, 6))
            if (lab, box) not in by_frame[frame]:
                by_frame[frame].append((lab, *box))
                classes.add(lab)
    pairs = [(f, boxes) for f, boxes in by_frame.items() if (imgs / f"{f}.jpg").is_file()]
    if not pairs:
        raise SystemExit("не нашёл ни одной пары изображение+разметка")
    names = sorted(classes)
    idx = {n: i for i, n in enumerate(names)}
    rng = random.Random(0)
    rng.shuffle(pairs)
    nval = max(1, int(len(pairs) * val_ratio))
    split = {"val": pairs[:nval], "train": pairs[nval:]}
    for part, items in split.items():
        for sub in ("images", "labels"):
            p = dst / part / sub
            if p.exists():
                shutil.rmtree(p)
            p.mkdir(parents=True)
        for f, boxes in items:
            src_img = imgs / f"{f}.jpg"
            dst_img = dst / part / "images" / f"{f}.jpg"
            os.symlink(src_img, dst_img)
            lines = []
            for lab, cx, cy, bw, bh in boxes:
                lines.append(f"{idx[lab]} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}")
            (dst / part / "labels" / f"{f}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (dst / "data.yaml").write_text(
        f"path: {dst}\ntrain: train/images\nval: val/images\nnames:\n"
        + "\n".join(f"  {i}: {n}" for i, n in enumerate(names)) + "\n", encoding="utf-8")
    print(f"готово: {len(pairs)} кадров, {len(names)} классов, train {len(split['train'])}, val {len(split['val'])}")
    print("классы:", ", ".join(names))


def train(dst: Path, epochs=30, imgsz=512, batch=4, device="0", workers=4, base="yolo11n.pt", name="rail_yolo"):
    from ultralytics import YOLO

    model = YOLO(base)
    model.train(data=str(dst / "data.yaml"), epochs=epochs, imgsz=imgsz, batch=batch,
                device=device, workers=workers, project=str(ROOT / "runs"), name=name,
                exist_ok=True, patience=12, cache=False, verbose=True,
                cos_lr=True, close_mosaic=8, mosaic=0.5, scale=0.4, hsv_h=0.02)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepare-only", action="store_true")
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--imgsz", type=int, default=512)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--device", default="0")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--merge", action="store_true", help="объединить редкие классы")
    ap.add_argument("--base", default="yolo11n.pt")
    ap.add_argument("--name", default="rail_yolo")
    a = ap.parse_args()
    dst = DATA / ("yolo_v2" if a.merge else "yolo")
    prepare(DATA, dst, merge=a.merge)
    if not a.prepare_only:
        train(dst, a.epochs, a.imgsz, a.batch, a.device, a.workers, base=a.base, name=a.name)


if __name__ == "__main__":
    main()
