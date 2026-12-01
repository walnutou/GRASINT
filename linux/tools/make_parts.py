#!/usr/bin/env python3
"""Split release files into chunks and write GRASINT-parts.json.

Usage:
    python3 tools/make_parts.py --out release-parts \
        GRASINT-1.0.4-linux.zip streets-gl.zip
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.version import __version__


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def split(path: Path, outdir: Path, chunk: int) -> dict:
    size = path.stat().st_size
    count = math.ceil(size / chunk)
    parts = []
    with path.open("rb") as f:
        for i in range(1, count + 1):
            data = f.read(chunk)
            if not data:
                break
            name = f"{path.name}.part{i:02d}"
            (outdir / name).write_bytes(data)
            parts.append({"name": name, "size": len(data), "sha256": sha256_bytes(data)})
    return {"file": path.name, "size": size, "sha256": sha256_file(path), "parts": parts}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", type=Path, default=Path("release-parts"))
    ap.add_argument("--chunk-mb", type=int, default=8)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    chunk = a.chunk_mb * 1024 * 1024
    doc: dict = {"version": __version__}
    for item in a.files:
        if "=" in item:
            key, name = item.split("=", 1)
        else:
            name = item
            key = "3d" if Path(name).name == "streets-gl.zip" else "app"
        path = Path(name)
        doc[key] = split(path, a.out, chunk)
        print(f"{key}: {path.name} — {len(doc[key]['parts'])} частей по {a.chunk_mb} МБ")
    (a.out / "GRASINT-parts.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("манифест:", a.out / "GRASINT-parts.json")


if __name__ == "__main__":
    main()
