"""Растительность: определитель видов и сужение региона по ареалу.

База видов — assets/plants_ru.json: название, как выглядит, как опознать, ареал (коды регионов РФ),
ссылка на фото в Wikimedia Commons.

Два способа:
  1. Человек выбирает вид вручную на странице «Растения» — он уходит в pipeline как фильтр по региону.
  2. Опционально: PlantNet API определяет вид по фото. Нужен бесплатный ключ (my.plantnet.org).

Использование в pipeline: если в pre["plant"] указан id вида — region_codes сужают пул городов до ареала.
"""
import io
import json
from pathlib import Path

from . import logbus
from .paths import BASE_DIR

log = logbus.get("plants")
SEED = BASE_DIR / "assets" / "plants_ru.json"

_cache = {"data": None}
KIND_RU = {"conifer": "Хвойные", "broadleaf": "Лиственные", "shrub": "Кустарники и кусты", "grass": "Травы и злаки"}


def load() -> list:
    """Список всех видов. Кэшируется в памяти."""
    if _cache["data"] is None:
        try:
            raw = json.loads(SEED.read_text(encoding="utf-8"))
            _cache["data"] = raw.get("plants") or []
            log.info("база растений: %d видов", len(_cache["data"]))
        except (OSError, ValueError) as e:
            log.warning("база растений не прочитана: %s", e)
            _cache["data"] = []
    return _cache["data"]


def by_id(pid: str) -> dict:
    for p in load():
        if p["id"] == pid:
            return p
    return None


def by_kind() -> dict:
    """{kind_ru: [виды]} — для отображения на странице."""
    out = {}
    for p in load():
        out.setdefault(KIND_RU.get(p.get("kind", ""), "Другое"), []).append(p)
    return out


def _norm(text: str) -> str:
    """Поиск без учёта ё/е: «береза» находит «берёза»."""
    return (text or "").lower().replace("ё", "е").strip()


def search(text: str) -> list:
    """Простой поиск по названию или латинскому имени."""
    t = _norm(text)
    if not t:
        return load()
    return [p for p in load()
            if t in _norm(p["name"]) or t in _norm(p.get("latin", "")) or t in _norm(p["id"])]


def region_codes(pid: str) -> set:
    """Коды регионов РФ, где этот вид растёт. Пустое множество — вид не найден."""
    p = by_id(pid)
    return set(p.get("regions") or []) if p else set()


def region_names(pid: str) -> list:
    """Человеческие названия регионов (для отображения)."""
    from .regions import RU_REGIONS
    codes = region_codes(pid)
    return sorted({RU_REGIONS.get(c, c) for c in codes})


# ---------- PlantNet API ----------
PLANTNET = "https://my-api.plantnet.org/v2/identify/all"


def identify_by_photo(photo_path, api_key: str, timeout: int = 30):
    """Отправляет фото в PlantNet, возвращает список {'scientificName', 'score', 'family'}.
    None — если ключа нет или API не ответил."""
    if not api_key:
        return None
    try:
        import requests
        from PIL import Image, ImageOps

        # Re-encode before upload: PlantNet must not receive EXIF/GPS or other metadata.
        with Image.open(photo_path) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.thumbnail((1600, 1600))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=92)
        buf.seek(0)
        files = [("images", ("photo.jpg", buf, "image/jpeg"))]
        r = requests.post(PLANTNET, params={"api-key": api_key, "include-related-images": "false"},
                          files=files, timeout=timeout)
        buf.close()
        if r.status_code == 401:
            log.warning("PlantNet: неверный ключ")
            return None
        if r.status_code == 404:
            return []
        r.raise_for_status()
        data = r.json()
        return [{"scientificName": x.get("species", {}).get("scientificNameWithoutAuthor", ""),
                 "score": x.get("score", 0.0),
                 "family": x.get("species", {}).get("family", {}).get("scientificNameWithoutAuthor", "")}
                for x in (data.get("results") or [])][:5]
    except Exception as e:  # noqa: BLE001
        log.warning("PlantNet: %s", e)
        return None


def match_local(scientific_name: str) -> dict:
    """Ищет вид в локальной базе по латинскому имени. Возвращает {'id','name','regions'} или None."""
    s = (scientific_name or "").lower()
    if not s:
        return None
    for p in load():
        latin = (p.get("latin") or "").lower()
        if latin and (latin in s or s.startswith(latin.split()[0])):
            return {"id": p["id"], "name": p["name"], "regions": list(p.get("regions") or [])}
    return None
