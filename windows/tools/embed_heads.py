#!/usr/bin/env python3
"""Вложить головы (models/*.pt, assets/*.pt) в исполняемый файл GRASINT.

После сборки релиза создаётся native-лаунчер `GRASINT` с моделями внутри.
Лаунчер при первом запуске распаковывает их рядом с собой и запускает run.sh.

    python tools/embed_heads.py --dir dist/GRASINT-arch
"""
from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAGIC = b"GRASINT-HEADS1"


def build_bundle(release: Path, out: Path, source: Path | None = None) -> int:
    entries = []
    source = Path(source) if source else release
    for sub in ("models", "assets"):
        base = source / sub
        if not base.is_dir():
            continue
        for p in sorted(base.glob("*.pt")):
            rel = p.relative_to(source).as_posix()
            entries.append((rel, p.read_bytes()))
    with out.open("wb") as fh:
        fh.write(MAGIC)
        fh.write(struct.pack("<I", len(entries)))
        for rel, data in entries:
            name = rel.encode("utf-8")
            fh.write(struct.pack("<H", len(name)))
            fh.write(name)
            fh.write(struct.pack("<Q", len(data)))
            fh.write(data)
    return sum(len(d) for _, d in entries)


def compile_launcher(release: Path, bundle: Path, out: Path):
    src = ROOT / "tools" / "launcher.cpp"
    with tempfile.TemporaryDirectory(prefix="grasint-heads-") as td:
        tmp = Path(td)
        shutil.copy2(bundle, tmp / "heads.bin")
        obj = tmp / "heads.o"
        subprocess.run(["ld", "-r", "-b", "binary", "-o", str(obj), "heads.bin"],
                       cwd=tmp, check=True)
        try:
            subprocess.run(["objcopy", "--rename-section",
                            ".data=.rodata,alloc,load,readonly,data,contents", str(obj)],
                           check=True)
        except (OSError, subprocess.CalledProcessError):
            pass
        subprocess.run(["g++", "-O2", "-s", str(src), str(obj), "-o", str(out)],
                       check=True)
    os.chmod(out, 0o755)


def embed(release: Path, keep: bool = False, heads_from: Path | None = None) -> Path:
    release = Path(release)
    bundle = release / "heads.bin"
    build_bundle(release, bundle, source=heads_from)
    exe = release / "GRASINT"
    compile_launcher(release, bundle, exe)
    bundle.unlink(missing_ok=True)
    if not keep:
        for sub in ("models", "assets"):
            base = release / sub
            if base.is_dir():
                for p in base.rglob("*.pt"):
                    p.unlink()
    return exe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(ROOT / "dist" / "GRASINT-arch"))
    ap.add_argument("--keep", action="store_true", help="не удалять .pt после вложения")
    ap.add_argument("--heads-from", default=None, help="откуда брать .pt (по умолчанию из --dir)")
    a = ap.parse_args()
    release = Path(a.dir)
    exe = embed(release, keep=a.keep,
                heads_from=Path(a.heads_from) if a.heads_from else None)
    print(f"готово: {exe} ({exe.stat().st_size / 1048576:.1f} МБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
