"""Что уже скачано для работы, а чего не хватает.

Проверяются нейросети в кэше Hugging Face (включая models/StreetCLIP),
EasyOCR и API-токены из конфига. Используется в левом нижнем углу и в
Настройках → «Скачать для работы».
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

from . import netcfg

# key, название, репозитории HF, обязательные файлы внутри репозитория
COMPONENTS = [
    ("geoclip", "GeoCLIP", [], {}),
    ("megaloc", "MegaLoc", ["gberton/MegaLoc"], {"gberton/MegaLoc": "model.safetensors"}),
    ("georsclip", "GeoRSCLIP", ["Zilun/GeoRSCLIP"], {"Zilun/GeoRSCLIP": "RS5M_ViT-B-32.pt"}),
    ("easyocr", "EasyOCR", [], {}),
    ("plants", "Grounding DINO + SAM 2", ["IDEA-Research/grounding-dino-tiny",
                                          "facebook/sam2.1-hiera-tiny"], {}),
    ("seg", "SegFormer", ["nvidia/segformer-b2-finetuned-ade-512-512"], {}),
    ("owl", "OWL-ViT", ["google/owlvit-base-patch32"], {}),
    ("weather", "CLIP + SigLIP2 (погода)", ["openai/clip-vit-base-patch32",
                                            "prithivMLmods/Weather-Image-Classification"], {}),
    ("peaks", "CLIP (вершины)", ["openai/clip-vit-base-patch32"], {}),
]

TOKENS = [
    ("mapillary_token", "Mapillary"),
    ("windy_key", "Windy"),
    ("plantnet_key", "PlantNet"),
    ("ocr_space_key", "OCR.space"),
    ("opensky_user", "OpenSky"),
    ("aisstream_key", "AISStream"),
]

_EASYOCR_DIR = Path.home() / ".EasyOCR" / "model"


def _module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _snapshots(root: Path, repo: str):
    d = root / ("models--" + repo.replace("/", "--")) / "snapshots"
    if not d.is_dir():
        return []
    return [p for p in d.iterdir() if p.is_dir()]


def _repo_ready(root: Path, repo: str, required: str = "") -> bool:
    for snap in _snapshots(root, repo):
        if required:
            for p in snap.rglob(Path(required).name):
                try:
                    if p.is_file() and p.stat().st_size > 1024:
                        return True
                except OSError:
                    continue
        else:
            for p in snap.rglob("*"):
                try:
                    if p.is_file() and p.stat().st_size > 1024:
                        return True
                except OSError:
                    continue
    return False


def _easyocr_ready() -> bool:
    if not _module("easyocr"):
        return False
    if not _EASYOCR_DIR.is_dir():
        return False
    craft = _EASYOCR_DIR / "craft_mlt_25k.pth"
    langs = [p for p in _EASYOCR_DIR.glob("*.pth") if p.name != craft.name]
    return craft.is_file() and bool(langs)


def _roots(cfg: dict) -> list[Path]:
    """Модели могли скачаться в папку GRASINT или в общий кэш Hugging Face."""
    roots = [netcfg.model_dir(cfg)]
    env = os.environ.get("HF_HUB_CACHE")
    if env:
        roots.append(Path(env))
    roots.append(Path.home() / ".cache" / "huggingface" / "hub")
    out, seen = [], set()
    for p in roots:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def status(cfg: dict) -> list[dict]:
    roots = _roots(cfg)
    out = []
    for key, name, repos, required in COMPONENTS:
        if key == "geoclip":
            if not _module("geoclip"):
                ready, detail = False, "пакет geoclip"
            else:
                clip_ok = any(_repo_ready(root, "openai/clip-vit-large-patch14", "config.json")
                              for root in roots)
                ready = clip_ok
                detail = "готово" if clip_ok else "пакет есть, нет CLIP ViT-L/14"
        elif key == "easyocr":
            ready = _easyocr_ready()
            detail = "модели EasyOCR" if not ready else "готово"
        else:
            missing = [r for r in repos
                       if not any(_repo_ready(root, r, required.get(r, "")) for root in roots)]
            ready = not missing
            detail = "готово" if ready else "нет: " + ", ".join(m.split("/")[-1] for m in missing)
        out.append({"key": key, "name": name, "ready": ready, "detail": detail})
    return out


def missing(cfg: dict) -> list[dict]:
    return [item for item in status(cfg) if not item["ready"]]


def missing_names(cfg: dict) -> list[str]:
    return [item["name"] for item in missing(cfg)]


def missing_tokens(cfg: dict) -> list[str]:
    out = []
    for key, name in TOKENS:
        if key == "opensky_user":
            if not (str(cfg.get("opensky_user") or "").strip()
                    and str(cfg.get("opensky_pass") or "").strip()):
                out.append(name)
        elif not str(cfg.get(key) or "").strip():
            out.append(name)
    return out


