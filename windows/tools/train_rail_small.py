"""Дообучение детектора ЖД на мелких объектах (кропы светофоров, знаков, стрелок)."""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=str(ROOT / "runs" / "rail_auto_1" / "weights" / "best.pt"))
    ap.add_argument("--epochs", type=int, default=14)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--device", default="0")
    ap.add_argument("--name", default="rail_small")
    a = ap.parse_args()
    from ultralytics import YOLO

    model = YOLO(a.base)
    model.train(data=str(ROOT / "data" / "railsem19" / "yolo_small" / "data.yaml"),
                epochs=a.epochs, imgsz=a.imgsz, batch=a.batch, device=a.device, workers=4,
                project=str(ROOT / "runs"), name=a.name, exist_ok=True, patience=5,
                cos_lr=True, close_mosaic=4, mosaic=0.4, scale=0.35, hsv_h=0.02, seed=0)


if __name__ == "__main__":
    main()
