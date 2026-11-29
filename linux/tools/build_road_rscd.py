"""Скачивание готового дорожного датасета RSCD с Hugging Face.

Источник: https://huggingface.co/datasets/rezzzq/RSCD-1million
RSCD — фото дорожного полотна с капота автомобиля, ~1 млн снимков.
Классы в именах файлов: <влажность>_<материал>[_<неровность>].

Для классификатора покрытия берём 6 классов:
  asphalt, concrete, gravel, mud, snow, ice

Пример:
  .venv/bin/python tools/build_road_rscd.py --per-class 600
Результат: data/road_surface/{train,val}/<класс>/*.jpg
"""
import argparse
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "road_surface"
REPO = "rezzzq/RSCD-1million"
API = "https://huggingface.co/api/datasets"
RESOLVE = f"https://huggingface.co/datasets/{REPO}/resolve/main"
UA = {"User-Agent": "GRASINT-road-surface-dataset/1.0"}

MATERIALS = {
    "asphalt": ("asphalt",),
    "concrete": ("concrete",),
    "gravel": ("gravel",),
    "mud": ("mud",),
    "snow": ("snow",),
    "ice": ("ice",),
}
SKIP = ("melted_snow", "water_")


def _get(url, **kw):
    kw.setdefault("headers", UA)
    kw.setdefault("timeout", 40)
    return requests.get(url, **kw)


def train_dirs():
    r = _get(f"{API}/{REPO}/tree/main/train", params={"recursive": "false"})
    r.raise_for_status()
    return [x["path"] for x in r.json() if x.get("type") == "directory"]


def files_in(path, limit=1000):
    r = _get(f"{API}/{REPO}/tree/main/{path}", params={"recursive": "false", "limit": limit})
    r.raise_for_status()
    return [x["path"] for x in r.json() if x.get("type") == "file" and x["path"].lower().endswith(".jpg")]


def class_of(dir_path):
    name = dir_path.rsplit("/", 1)[-1].lower()
    if any(s in name for s in SKIP):
        return None
    parts = name.split("_")
    for cls, keys in MATERIALS.items():
        if any(k == p for k in keys for p in parts):
            return cls
    return None


def download(rel, dst):
    if dst.is_file() and dst.stat().st_size > 0:
        return True
    try:
        r = _get(f"{RESOLVE}/{rel}", stream=True)
        if r.status_code != 200:
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(".part")
        with open(tmp, "wb") as fh:
            for chunk in r.iter_content(65536):
                if chunk:
                    fh.write(chunk)
        if tmp.stat().st_size < 1000:
            tmp.unlink(missing_ok=True)
            return False
        tmp.replace(dst)
        return True
    except (requests.RequestException, OSError):
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-class", type=int, default=600)
    ap.add_argument("--val-share", type=float, default=0.15)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    random.seed(args.seed)
    dirs = [d for d in train_dirs() if class_of(d)]
    print("классы и папки:")
    picked = {c: [] for c in MATERIALS}
    for d in sorted(dirs):
        cls = class_of(d)
        try:
            fl = files_in(d)
        except requests.RequestException as e:
            print("  пропуск", d, str(e)[:100])
            continue
        print(f"  {cls:9s} {d}  ({len(fl)} файлов в выдаче)")
        picked[cls].extend((d, f) for f in fl)

    manifest_path = DATA / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        manifest = {}

    counts = {c: 0 for c in MATERIALS}
    for c in MATERIALS:
        for split in ("train", "val"):
            (DATA / split / c).mkdir(parents=True, exist_ok=True)
        random.shuffle(picked[c])

    # сколько ещё нужно добрать с учётом уже скачанного
    jobs = []
    for cls, items in picked.items():
        have = sum(1 for p in (DATA / "train" / cls).glob("*") if p.is_file()) + \
               sum(1 for p in (DATA / "val" / cls).glob("*") if p.is_file())
        need = max(0, args.per_class - have)
        if need == 0:
            continue
        take = items[:need]
        print(f"== {cls}: уже {have}, качаю {len(take)}")
        for _, rel in take:
            name = rel.rsplit("/", 1)[-1]
            split = "val" if random.random() < args.val_share else "train"
            jobs.append((rel, DATA / split / cls / name, cls, split))

    done = 0
    lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(download, rel, dst): (rel, dst, cls, split) for rel, dst, cls, split in jobs}
        for fut in as_completed(futs):
            rel, dst, cls, split = futs[fut]
            ok = False
            try:
                ok = fut.result()
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                with lock:
                    manifest[rel] = {"class": cls, "split": split, "source": "rscd"}
                    counts[cls] += 1
                    done += 1
                    if done % 100 == 0:
                        print("скачано", done, "/", len(jobs), counts)
                        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                                                 encoding="utf-8")

    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    total = {c: len(list((DATA / "train" / c).glob("*.jpg"))) + len(list((DATA / "val" / c).glob("*.jpg")))
             for c in MATERIALS}
    print("готово:", total)
    print("датасет:", DATA)


if __name__ == "__main__":
    main()
