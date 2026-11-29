"""Склейка 6 классов RSCD в 4 понятных класса покрытия.

asphalt + concrete → hard   (твёрдое покрытие)
gravel + mud       → ground (грунт)
snow               → snow
ice                → ice

Берёт data/road_surface, создаёт data/road_surface4 с симлинками.
Пример:
  .venv/bin/python tools/merge_road_surface.py
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "road_surface"
DST = ROOT / "data" / "road_surface4"

MAP = {
    "asphalt": "hard",
    "concrete": "hard",
    "gravel": "ground",
    "mud": "ground",
    "snow": "snow",
    "ice": "ice",
}


def main():
    if not SRC.is_dir():
        raise SystemExit(f"нет датасета: {SRC}")
    for split in ("train", "val"):
        for cls in set(MAP.values()):
            (DST / split / cls).mkdir(parents=True, exist_ok=True)
    counts = {}
    for split in ("train", "val"):
        for src_cls, dst_cls in MAP.items():
            for p in (SRC / split / src_cls).glob("*.jpg"):
                dst = DST / split / dst_cls / p.name
                if dst.exists() or dst.is_symlink():
                    continue
                dst.symlink_to(p.resolve())
                counts[(split, dst_cls)] = counts.get((split, dst_cls), 0) + 1
    print("готово:", DST)
    for split in ("train", "val"):
        row = {c: len(list((DST / split / c).glob("*.jpg"))) for c in sorted(set(MAP.values()))}
        print(split, row)


if __name__ == "__main__":
    main()
