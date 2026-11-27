"""Шаг 0: метаданные файла через ExifTool (запасной вариант — Pillow).

Если в файле есть GPS, дальнейший анализ не нужен. Результат сохраняется в историю целиком,
чтобы его можно было посмотреть после завершения работы.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import logbus
from .paths import CACHE_DIR, TOOLS_DIR

log = logbus.get("exif")

PLACE_TAG_NAMES = {
    "City", "State", "Province-State", "Country", "Country-PrimaryLocationName", "Sub-location",
    "Location", "LocationName", "CountryCode", "Region", "SubLocation", "LocationShown",
}
SKIP_GROUPS_FOR_CAMERA = {"File", "System", "ExifTool", "Composite", "JFIF", "PNG", "RIFF", "ICC_Profile"}


@dataclass
class ExifResult:
    tool: str = "none"             # exiftool | pillow | none
    version: str = ""
    ok: bool = False
    error: str = ""
    gps: Optional[dict] = None     # lat, lon, alt, direction, timestamp_utc, hpe
    taken: Optional[dict] = None   # local (ISO без пояса), offset, source
    summary: list = field(default_factory=list)     # [[подпись, значение], ...]
    place_tags: list = field(default_factory=list)  # [[тег, значение], ...] — текстовые подсказки о месте
    notes: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)         # все теги: "Группа:Тег" -> значение


# ---------- поиск и запуск ExifTool ----------
def find_exiftool(custom: str = "") -> Optional[str]:
    cands = []
    if custom:
        cands.append(custom)
    names = ["exiftool.exe", "exiftool(-k).exe"] if os.name == "nt" else ["exiftool"]
    cands += [str(TOOLS_DIR / n) for n in names]
    w = shutil.which("exiftool")
    if w:
        cands.append(w)
    for c in cands:
        if c and Path(c).is_file():
            return c
    return None


def exiftool_version(exe: str) -> str:
    try:
        rc, out, _ = _run(exe, ["-ver"], timeout=15)
        return out.strip() if rc == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def _run(exe: str, args: list, timeout: int = 40):
    cmd = [exe] + args
    log.debug("команда: %s", " ".join(f'"{a}"' if " " in a else a for a in cmd))
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=flags)
    out = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace")
    log.debug("код возврата %s, stdout %d байт, stderr: %s", p.returncode, len(out), err.strip()[:300] or "—")
    return p.returncode, out, err


def _run_on_file(exe: str, path: Path, opts: list) -> dict:
    # путь передаём через args-файл в UTF-8: так не ломаются кириллица и пробелы в путях на Windows
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".args", encoding="utf-8", dir=CACHE_DIR) as f:
        f.write(str(path) + "\n")
        argfile = f.name
    try:
        rc, out, err = _run(exe, ["-charset", "filename=utf8", "-@", argfile] + opts)
    finally:
        try:
            os.unlink(argfile)
        except OSError:
            pass
    if not out.strip():
        raise RuntimeError(f"ExifTool ничего не вернул (код {rc}): {err.strip()[:200]}")
    return json.loads(out)[0]


NUMERIC_TAGS = [
    "GPSLatitude", "GPSLongitude", "GPSLatitudeRef", "GPSLongitudeRef", "GPSAltitude", "GPSAltitudeRef",
    "GPSImgDirection", "GPSDateStamp", "GPSTimeStamp", "GPSDateTime", "GPSHPositioningError",
    "DateTimeOriginal", "OffsetTimeOriginal", "CreateDate", "OffsetTime",
]


def _read_with_exiftool(exe: str, path: Path):
    readable = _run_on_file(exe, path, ["-j", "-G1", "-a", "-u", "-struct"])
    numeric = _run_on_file(exe, path, ["-j", "-n"] + [f"-{t}" for t in NUMERIC_TAGS])
    raw = {k: _to_str(v) for k, v in readable.items() if k != "SourceFile"}
    return raw, numeric


def _to_str(v) -> str:
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


# ---------- запасной вариант: Pillow ----------
def _rat(v) -> float:
    return float(v[0]) / float(v[1]) if isinstance(v, tuple) and len(v) == 2 else float(v)


def _dms(v) -> float:
    d, m, s = (_rat(x) for x in v)
    return d + m / 60 + s / 3600


def _read_with_pillow(path: Path):
    from PIL import ExifTags, Image

    im = Image.open(path)
    ex = im.getexif()
    raw, numeric = {}, {}
    for k, v in ex.items():
        raw[f"IFD0:{ExifTags.TAGS.get(k, k)}"] = _to_str(v)
    exif_ifd = ex.get_ifd(0x8769)
    for k, v in exif_ifd.items():
        raw[f"ExifIFD:{ExifTags.TAGS.get(k, k)}"] = _to_str(v)
    gps_ifd = ex.get_ifd(0x8825)
    for k, v in gps_ifd.items():
        raw[f"GPS:{ExifTags.GPSTAGS.get(k, k)}"] = _to_str(v)
    raw["File:ImageWidth"], raw["File:ImageHeight"] = str(im.width), str(im.height)
    try:
        if 2 in gps_ifd and 4 in gps_ifd:
            numeric["GPSLatitude"] = _dms(gps_ifd[2])
            numeric["GPSLongitude"] = _dms(gps_ifd[4])
            numeric["GPSLatitudeRef"] = gps_ifd.get(1, "N")
            numeric["GPSLongitudeRef"] = gps_ifd.get(3, "E")
        if 6 in gps_ifd:
            numeric["GPSAltitude"] = _rat(gps_ifd[6])
            numeric["GPSAltitudeRef"] = int(gps_ifd.get(5, 0) if not isinstance(gps_ifd.get(5), bytes) else gps_ifd[5][0])
        if 17 in gps_ifd:
            numeric["GPSImgDirection"] = _rat(gps_ifd[17])
    except Exception:  # noqa: BLE001
        log.exception("не удалось разобрать GPS через Pillow")
    numeric["DateTimeOriginal"] = exif_ifd.get(36867) or ex.get(306) or ""
    numeric["OffsetTime"] = exif_ifd.get(36880, "")           # 0x9010 OffsetTime
    numeric["OffsetTimeOriginal"] = exif_ifd.get(36881, "")   # 0x9011 OffsetTimeOriginal
    return raw, numeric


# ---------- разбор ----------
def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _parse_gps(n: dict) -> Optional[dict]:
    lat, lon = _num(n.get("GPSLatitude")), _num(n.get("GPSLongitude"))
    if lat is None or lon is None:
        return None
    lat_ref, lon_ref = str(n.get("GPSLatitudeRef", "")).upper()[:1], str(n.get("GPSLongitudeRef", "")).upper()[:1]
    if lat_ref in ("S", "N"):
        lat = -abs(lat) if lat_ref == "S" else abs(lat)
    if lon_ref in ("W", "E"):
        lon = -abs(lon) if lon_ref == "W" else abs(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        log.warning("GPS вне допустимого диапазона: %s, %s", lat, lon)
        return None
    alt = _num(n.get("GPSAltitude"))
    if alt is not None and str(n.get("GPSAltitudeRef", "0")).strip() in ("1", "Below Sea Level"):
        alt = -abs(alt)
    ts = str(n.get("GPSDateTime") or "").strip()
    if not ts and n.get("GPSDateStamp"):
        ts = f"{n.get('GPSDateStamp')} {n.get('GPSTimeStamp', '')}".strip()
    return {
        "lat": round(lat, 6), "lon": round(lon, 6), "alt": alt,
        "direction": _num(n.get("GPSImgDirection")), "timestamp_utc": ts,
        "hpe": _num(n.get("GPSHPositioningError")),
    }


def _parse_taken(n: dict) -> Optional[dict]:
    for key, off_key in (("DateTimeOriginal", "OffsetTimeOriginal"), ("CreateDate", "OffsetTime")):
        s = str(n.get(key) or "").strip()
        m = re.match(r"(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", s)
        if not m or s.startswith("0000"):
            continue
        try:
            dt = datetime(*(int(x) for x in m.groups()))
        except ValueError:
            continue
        off = str(n.get(off_key) or n.get("OffsetTimeOriginal") or n.get("OffsetTime") or "").strip()
        return {"local": dt.isoformat(timespec="seconds"), "offset": off if re.match(r"[+-]\d{2}:\d{2}$", off) else "",
                "source": key}
    return None


def _pick(raw: dict, *names) -> str:
    for name in names:
        for k, v in raw.items():
            if k.split(":")[-1] == name and str(v).strip() and not str(v).startswith("(Binary"):
                return str(v)
    return ""


def _build(raw: dict, numeric: dict, tool: str, version: str) -> ExifResult:
    r = ExifResult(tool=tool, version=version, ok=True, raw=raw)
    r.gps = _parse_gps(numeric)
    r.taken = _parse_taken(numeric)

    cam = " ".join(x for x in (_pick(raw, "Make"), _pick(raw, "Model")) if x)
    rows = [
        ("Камера", cam), ("Объектив", _pick(raw, "LensModel", "LensID", "Lens")),
        ("Программа (Software)", _pick(raw, "Software")),
        ("Размер", " × ".join(x for x in (_pick(raw, "ImageWidth"), _pick(raw, "ImageHeight")) if x)),
        ("Тип файла", _pick(raw, "FileType")), ("Размер файла", _pick(raw, "FileSize")),
        ("Дата съёмки", (r.taken or {}).get("local", "").replace("T", " ")
         + (f"  (UTC{r.taken['offset']})" if r.taken and r.taken.get("offset") else "")),
        ("Автор / владелец", _pick(raw, "Artist", "OwnerName", "CameraOwnerName", "Creator")),
        ("Серийный номер", _pick(raw, "SerialNumber", "BodySerialNumber", "InternalSerialNumber")),
        ("Описание", _pick(raw, "ImageDescription", "UserComment", "Caption-Abstract", "Description")),
    ]
    r.summary = [[a, b] for a, b in rows if b]

    for k, v in raw.items():
        if k.split(":")[-1] in PLACE_TAG_NAMES and v.strip():
            r.place_tags.append([k, v])

    groups = {k.split(":")[0] for k in raw}
    if not (groups - SKIP_GROUPS_FOR_CAMERA):
        r.notes.append("В файле нет метаданных камеры — вероятно, их удалили (мессенджер, соцсеть, редактор).")
    if r.gps:
        r.notes.append("GPS найден в метаданных: дальнейшие шаги не требуются.")
        if abs(r.gps["lat"]) < 1e-6 and abs(r.gps["lon"]) < 1e-6:
            r.notes.append("Координаты 0, 0 — типичный мусор, доверять им нельзя.")
            r.gps = None
    else:
        r.notes.append("GPS в метаданных не найден.")
    if r.taken and r.taken.get("offset"):
        r.notes.append(f"Часовой пояс камеры UTC{r.taken['offset']} — косвенная подсказка о регионе.")
    soft = _pick(raw, "Software")
    if soft and re.search(r"photoshop|lightroom|gimp|snapseed|picsart|canva|paint", soft, re.I):
        r.notes.append(f"Файл обрабатывался в «{soft}»: метаданные могли быть изменены.")
    if r.place_tags:
        r.notes.append("Есть текстовые подсказки о месте (город / страна) — смотрите блок подсказок.")
    return r


def read(path, exiftool_path: str = "") -> ExifResult:
    path = Path(path)
    log.info("шаг 0: метаданные файла %s", path.name)
    exe = find_exiftool(exiftool_path)
    if exe:
        version = exiftool_version(exe)
        log.info("ExifTool найден: %s (версия %s)", exe, version or "?")
        try:
            raw, numeric = _read_with_exiftool(exe, path)
            log.debug("получено тегов: %d; числовые поля: %s", len(raw),
                      {k: v for k, v in numeric.items() if k != "SourceFile"})
            res = _build(raw, numeric, "exiftool", version)
            return res
        except Exception:  # noqa: BLE001
            log.exception("ExifTool не сработал, пробую Pillow")
    else:
        log.warning("ExifTool не найден (положите exiftool.exe в папку tools или укажите путь в настройках) — режим Pillow")
    try:
        raw, numeric = _read_with_pillow(path)
        res = _build(raw, numeric, "pillow", "")
        res.notes.insert(0, "Использован запасной режим (Pillow): видны только базовые EXIF. Установите ExifTool для полного анализа.")
        return res
    except Exception as e:  # noqa: BLE001
        log.exception("не удалось прочитать метаданные")
        return ExifResult(tool="none", ok=False, error=str(e), notes=["Не удалось прочитать метаданные файла."])
