"""Резервный сбор датасета дорог из Wikimedia Commons.

Нужен, когда Overpass/Mapillary недоступны. Разметка слабая: класс = поисковый запрос.
Результат кладётся в тот же data/road_cls, что и у Mapillary-сборщика.
"""
import argparse
import json
import random
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "road_cls"
CFG = Path.home() / ".config" / "GRASINT" / "config.json"
API = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "GRASINT-road-dataset/1.0 (educational dataset)"}

QUERIES = {
    "highway": ["motorway", "controlled-access highway", "freeway"],
    "street": ["city street", "residential street", "urban street"],
    "unpaved": ["dirt road", "gravel road", "unpaved road"],
    "bridge": ["road bridge", "highway bridge"],
    "roundabout": ["roundabout", "traffic circle"],
}


def search(query: str, limit: int = 50, offset: int = 0):
    params = {
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrsearch": f"filetype:bitmap {query}",
        "gsrnamespace": "6", "gsrlimit": str(limit), "gsroffset": str(offset),
        "prop": "imageinfo", "iiprop": "url", "iiurlwidth": "512",
    }
    try:
        r = requests.get(API, params=params, headers=UA, timeout=30)
        if r.status_code != 200:
            print("commons", r.status_code, r.text[:100])
            return []
        pages = ((r.json().get("query") or {}).get("pages") or [])
        return [p for p in pages if (p.get("imageinfo") or [])]
    except requests.RequestException as e:
        print("commons error", str(e)[:120])
        return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-class", type=int, default=250)
    args = ap.parse_args()

    DATA.mkdir(parents=True, exist_ok=True)
    manifest_path = DATA / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        manifest = {}

    counts = {c: 0 for c in QUERIES}
    for split in ("train", "val"):
        for c in counts:
            (DATA / split / c).mkdir(parents=True, exist_ok=True)

    for cls, queries in QUERIES.items():
        print("==", cls)
        got = 0
        seen = set()
        for q in queries:
            for offset in range(0, 500, 50):
                if got >= args.per_class:
                    break
                pages = search(q, 50, offset)
                if not pages:
                    break
                random.shuffle(pages)
                for page in pages:
                    if got >= args.per_class:
                        break
                    info = (page.get("imageinfo") or [{}])[0]
                    url = info.get("thumburl") or info.get("url") or ""
                    title = str(page.get("title") or "")
                    if not url or title in seen:
                        continue
                    seen.add(title)
                    split = "val" if random.random() < 0.15 else "train"
                    name = title.rsplit("/", 1)[-1].replace(" ", "_")
                    if len(name) > 80:
                        name = name[-80:]
                    dst = DATA / split / cls / name
                    try:
                        r = requests.get(url, headers=UA, timeout=30)
                        if r.status_code != 200 or not r.content:
                            continue
                        dst.write_bytes(r.content)
                    except OSError:
                        continue
                    manifest[title] = {"class": cls, "split": split, "source": "commons"}
                    counts[cls] += 1
                    got += 1
                    if got % 25 == 0:
                        print(cls, got)
                        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                                                 encoding="utf-8")
                    time.sleep(0.05)
                time.sleep(0.2)

    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print("done", counts)
    print("dataset:", DATA)


if __name__ == "__main__":
    main()
