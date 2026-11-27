"""Сбор датасета для классификатора типа дороги: OSM-теги + фото Mapillary.

Классы:
  highway    — шоссе/трасса
  street     — городская улица
  unpaved    — грунтовка/гравий
  bridge     — мост
  roundabout — кольцо

Разметка слабая: класс берётся из OSM-тегов дороги, фото — из Mapillary рядом с ней.
Это учебный датасет, а не эталонная разметка.

Пример:
  .venv/bin/python tools/build_road_dataset.py --max-images 3000
"""
import argparse
import json
import os
import random
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
import sys
sys.path.insert(0, str(ROOT))

from core import overpass as overpass_mod  # noqa: E402
DATA = ROOT / "data" / "road_cls"
CFG = Path.home() / ".config" / "GRASINT" / "config.json"
OVERPASS = "https://overpass-api.de/api/interpreter"
GRAPH = "https://graph.mapillary.com/images"
UA = {"User-Agent": "GRASINT-road-dataset/1.0"}
PROXIES = None
try:
    _cfg = json.loads(CFG.read_text(encoding="utf-8"))
    _proxy = str(_cfg.get("proxy") or "").strip()
    if _proxy and _proxy.lower() not in ("direct", "none", "нет"):
        if "://" not in _proxy:
            _proxy = "http://" + _proxy
        PROXIES = {"http": _proxy, "https": _proxy}
        os.environ["HTTP_PROXY"] = _proxy
        os.environ["HTTPS_PROXY"] = _proxy
        os.environ["http_proxy"] = _proxy
        os.environ["https_proxy"] = _proxy
except Exception:
    pass

DEFAULT_CENTERS = [
    (55.7558, 37.6173),   # Москва
    (59.9343, 30.3351),   # Санкт-Петербург
    (55.7963, 49.1088),   # Казань
    (56.8389, 60.6057),   # Екатеринбург
    (55.0084, 82.9357),   # Новосибирск
    (43.5855, 39.7231),   # Сочи
    (54.7104, 20.4522),   # Калининград
    (48.7080, 44.5133),   # Волгоград
    (56.3269, 44.0059),   # Нижний Новгород
    (53.1959, 50.1002),   # Самара
]


def road_class(tags: dict) -> str | None:
    if tags.get("bridge") == "yes":
        return "bridge"
    if tags.get("junction") == "roundabout":
        return "roundabout"
    surf = (tags.get("surface") or "").lower()
    hw = (tags.get("highway") or "").lower()
    if hw == "track" or surf in ("unpaved", "gravel", "dirt", "ground", "compacted", "sand", "cobblestone"):
        return "unpaved"
    if hw in ("motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"):
        return "highway"
    if hw in ("secondary", "secondary_link", "tertiary", "tertiary_link",
              "residential", "unclassified", "living_street", "service"):
        return "street"
    return None


def overpass_ways(lat: float, lon: float, radius_m: int = 5000, limit: int = 250):
    q = (f"[out:json][timeout:60];"
         f'way(around:{radius_m},{lat:.6f},{lon:.6f})["highway"];'
         f"out center tags {limit};")
    try:
        data = overpass_mod.fetch(q, OVERPASS, attempts=3, timeout=100)
        return data if isinstance(data, list) else (data.get("elements") or [])
    except Exception as e:  # noqa: BLE001
        print("overpass error", str(e)[:160])
        return []


def mapillary_images(token: str, lat: float, lon: float, delta: float = 0.0008, limit: int = 2):
    for d, lim in ((delta, limit), (0.0004, 1), (0.0002, 1)):
        bbox = f"{lon - d:.6f},{lat - d:.6f},{lon + d:.6f},{lat + d:.6f}"
        try:
            r = requests.get(GRAPH, params={
                "access_token": token,
                "fields": "id,thumb_256_url,computed_geometry,captured_at",
                "bbox": bbox,
                "limit": lim,
            }, headers=UA, timeout=30, proxies=PROXIES)
            if r.status_code == 200:
                return (r.json().get("data") or [])
            if "reduce the amount" in r.text.lower():
                continue
            print("mapillary", r.status_code, r.text[:120])
            return []
        except requests.RequestException as e:
            print("mapillary error", str(e)[:120])
            time.sleep(1)
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-images", type=int, default=3000)
    ap.add_argument("--per-way", type=int, default=4)
    ap.add_argument("--radius-m", type=int, default=5000)
    ap.add_argument("--center", help="одна точка: lat,lon")
    args = ap.parse_args()

    try:
        token = json.loads(CFG.read_text(encoding="utf-8")).get("mapillary_token", "")
    except Exception:
        token = ""
    if not token:
        raise SystemExit("нет mapillary_token в ~/.config/GRASINT/config.json")

    centers = DEFAULT_CENTERS
    if args.center:
        a, b = args.center.split(",")
        centers = [(float(a), float(b))]

    DATA.mkdir(parents=True, exist_ok=True)
    manifest_path = DATA / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        manifest = {}

    counts = {c: 0 for c in ("highway", "street", "unpaved", "bridge", "roundabout")}
    for split in ("train", "val"):
        for c in counts:
            (DATA / split / c).mkdir(parents=True, exist_ok=True)

    downloaded = 0
    for clat, clon in centers:
        if downloaded >= args.max_images:
            break
        print(f"== {clat:.4f},{clon:.4f}")
        ways = overpass_ways(clat, clon, args.radius_m)
        random.shuffle(ways)
        for el in ways:
            if downloaded >= args.max_images:
                break
            tags = el.get("tags") or {}
            cls = road_class(tags)
            if not cls:
                continue
            c = el.get("center") or {}
            lat, lon = c.get("lat"), c.get("lon")
            if lat is None or lon is None:
                continue
            imgs = mapillary_images(token, lat, lon, limit=args.per_way * 2)
            for im in imgs[:args.per_way]:
                iid = str(im.get("id") or "")
                url = im.get("thumb_1024_url") or ""
                if not iid or not url or iid in manifest:
                    continue
                split = "val" if random.random() < 0.15 else "train"
                dst = DATA / split / cls / f"{iid}.jpg"
                try:
                    r = requests.get(url, headers=UA, timeout=30, proxies=PROXIES)
                    if r.status_code != 200 or not r.content:
                        continue
                    dst.write_bytes(r.content)
                except OSError:
                    continue
                manifest[iid] = {"class": cls, "split": split, "road": el.get("id")}
                counts[cls] += 1
                downloaded += 1
                if downloaded % 50 == 0:
                    print("downloaded", downloaded, counts)
                    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                                             encoding="utf-8")
                time.sleep(0.15)
            time.sleep(0.4)

    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print("done", downloaded, counts)
    print("dataset:", DATA)


if __name__ == "__main__":
    main()
