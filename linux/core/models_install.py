"""Скачивание всех весов без интерфейса (для установщика)."""
from __future__ import annotations

from . import ai_status, netcfg


def _preload(key: str, cfg: dict, say) -> tuple[bool, str]:
    if key == "geoclip":
        from .geoclip import GeoCLIPLocator
        loc = GeoCLIPLocator(None, device=cfg.get("device", "cpu"),
                             threads=cfg.get("threads", 0),
                             model_dir=netcfg.model_dir(cfg))
        loc.load()
        return True, f"GeoCLIP готов ({loc.actual_device})"
    if key == "megaloc":
        from . import matcher
        ok = bool(matcher.load(cfg.get("device", "cpu"), cfg.get("threads", 0),
                               netcfg.model_dir(cfg), say))
        return ok, "MegaLoc готов" if ok else (matcher.last_error() or "MegaLoc не загрузился")
    if key == "georsclip":
        from . import satscan
        ok = bool(satscan.load(cfg.get("device", "cpu"), cfg.get("threads", 0),
                               netcfg.model_dir(cfg), say))
        return ok, "GeoRSCLIP готов" if ok else (satscan.last_error() or "GeoRSCLIP не загрузился")
    if key in ("plants", "plants_ai"):
        from . import plant_auto
        return plant_auto.preload(cfg.get("device", "cpu"), netcfg.model_dir(cfg), say)
    if key == "peaks":
        from . import peaks
        return peaks.preload(cfg.get("device", "cpu"), netcfg.model_dir(cfg), say)
    if key == "seg":
        from . import mount_seg
        return mount_seg.preload(cfg.get("device", "cpu"), netcfg.model_dir(cfg), say)
    if key == "owl":
        from . import struct_detect
        return struct_detect.preload(cfg.get("device", "cpu"), netcfg.model_dir(cfg), say)
    if key == "weather":
        from . import weather_photo
        return weather_photo.preload(say, cfg)
    if key == "easyocr":
        from . import ocr
        n, bad = ocr.download_models(say)
        return n > 0, f"EasyOCR: групп языков {n}" + (f", ошибки: {'; '.join(bad)}" if bad else "")
    return False, f"неизвестная модель: {key}"


def download_all(cfg: dict | None = None, log=print) -> dict:
    """Докачивает отсутствующие веса. Возвращает {'done': [...], 'failed': [...]}."""
    cfg = dict(cfg or {})
    todo = ai_status.missing(cfg)
    done, failed = [], []
    if not todo:
        log("Все модели уже скачаны.")
        return {"done": [], "failed": []}
    for i, item in enumerate(todo, 1):
        name = item["name"]
        log(f"[{i}/{len(todo)}] {name} — скачиваю…")
        try:
            ok, msg = _preload(item["key"], cfg,
                               lambda m, f=None: log(f"    {m}"))
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"{name}: {type(e).__name__}: {e}"
        log(("  ✓ " if ok else "  ✗ ") + str(msg))
        (done if ok else failed).append(msg)
        try:
            from . import logbus
            logbus.get("install").info("модель %s: %s", name, msg)
        except Exception:  # noqa: BLE001
            pass
    return {"done": done, "failed": failed}


if __name__ == "__main__":
    r = download_all()
    raise SystemExit(0 if not r["failed"] else 1)
