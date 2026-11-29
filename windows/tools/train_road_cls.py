"""Обучение классификатора дороги YOLO11n-cls.

Данные: <data>/{train,val}/<класс>/*.jpg
Результат: <out> (резерв — assets/<имя>).

Примеры:
  .venv/bin/python tools/train_road_cls.py --epochs 20 --batch 8
  .venv/bin/python tools/train_road_cls.py --data data/road_surface \
      --out models/road_surface_cls.pt --epochs 30
"""
import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/road_cls")
    ap.add_argument("--out", default="models/road_cls.pt")
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--imgsz", type=int, default=224)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--device", default="")
    ap.add_argument("--run", default="train")
    args = ap.parse_args()

    data = Path(args.data)
    if not data.is_absolute():
        data = ROOT / data
    model_path = Path(args.out)
    if not model_path.is_absolute():
        model_path = ROOT / model_path
    asset = ROOT / "assets" / model_path.name

    if not (data / "train").is_dir():
        raise SystemExit(f"нет датасета: {data}")

    from ultralytics import YOLO
    device = args.device
    if not device:
        try:
            import torch
            device = "0" if torch.cuda.is_available() else "cpu"
        except Exception:
            device = "cpu"

    model = YOLO("yolo11n-cls.pt")
    model.train(
        data=str(data),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=device,
        project=str(ROOT / "runs" / model_path.stem),
        name=args.run,
        exist_ok=True,
        pretrained=True,
        workers=2,
    )
    best = Path(model.trainer.save_dir) / "weights" / "best.pt"
    if not best.is_file():
        raise SystemExit(f"не найден best.pt: {best}")
    model_path.parent.mkdir(parents=True, exist_ok=True)
    asset.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(best, model_path)
    shutil.copy2(best, asset)
    print("[+] model:", model_path)
    print("[+] model:", asset)


if __name__ == "__main__":
    main()
