"""Проверка улучшения: оригинал → ухудшение → апскейл → PSNR/SSIM.

Пример:
  .venv/bin/python tools/check_restore.py image.png --factor 4
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import upscale  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--factor", type=int, default=4)
    args = ap.parse_args()
    print(upscale.restore_check(args.image, args.factor))


if __name__ == "__main__":
    main()
