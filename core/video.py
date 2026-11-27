"""Видео: метаданные, GPS, ключевые кадры и контактный лист.

Видео не анализируется как видео целиком: из него берутся ключевые кадры,
и дальше работает тот же конвейер, что и для фото (EXIF → GeoCLIP → OCR →
солнце/тень). Метаданные контейнера при этом важнее кадров: там бывает
GPS и точное время съёмки.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import logbus

log = logbus.get("video")

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".mpg", ".mpeg",
             ".wmv", ".3gp", ".mts", ".m2ts", ".ogv"}
CACHE_ROOT = Path.home() / ".cache" / "GRASINT" / "video"
MAX_FRAMES = 8


def is_video(path) -> bool:
    return Path(str(path)).suffix.lower() in VIDEO_EXT


def have_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def parse_gps(text: str):
    """ISO6709: +55.1500+124.7200/ или +55.15+124.72+120/."""
    if not text:
        return None
    m = re.search(r"([+-]\d{1,3}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)", str(text))
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return {"lat": lat, "lon": lon}


def _ratio(text: str) -> float:
    try:
        a, b = str(text).split("/")
        b = float(b)
        return float(a) / b if b else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(path) -> dict:
    """Метаданные контейнера через ffprobe. Без ffprobe возвращает минимум."""
    path = Path(path)
    info = {"path": str(path), "name": path.name, "size": path.stat().st_size,
            "duration": 0.0, "width": 0, "height": 0, "fps": 0.0, "codec": "",
            "rotation": 0, "created": "", "gps": None, "make": "", "model": "",
            "has_audio": False, "audio_codec": "", "tags": {}}
    if not shutil.which("ffprobe"):
        return info
    cmd = ["ffprobe", "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", "-show_entries",
           "format_tags:stream_tags:stream=width,height,codec_name,avg_frame_rate,"
           "r_frame_rate,nb_frames,codec_type,channels,sample_rate", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        data = json.loads(r.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.warning("ffprobe не смог прочитать %s: %s", path.name, e)
        return info
    fmt = data.get("format") or {}
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    info["duration"] = _num(fmt.get("duration"))
    info["tags"] = tags
    info["created"] = tags.get("creation_time") or tags.get("date") or ""
    info["make"] = tags.get("com.apple.quicktime.make") or tags.get("make") or ""
    info["model"] = tags.get("com.apple.quicktime.model") or tags.get("model") or ""
    info["gps"] = parse_gps(tags.get("location") or
                            tags.get("com.apple.quicktime.location.iso6709") or
                            tags.get("com.apple.quicktime.location.ISO6709") or "")
    for st in data.get("streams") or []:
        kind = st.get("codec_type")
        st_tags = {k.lower(): v for k, v in (st.get("tags") or {}).items()}
        if kind == "video" and not info["width"]:
            info["width"] = int(st.get("width") or 0)
            info["height"] = int(st.get("height") or 0)
            info["codec"] = st.get("codec_name") or ""
            info["fps"] = round(_ratio(st.get("avg_frame_rate") or st.get("r_frame_rate")), 3)
            rot = st.get("rotate") or st_tags.get("rotate") or 0
            try:
                info["rotation"] = int(float(rot)) % 360
            except (TypeError, ValueError):
                info["rotation"] = 0
            if not info["duration"]:
                info["duration"] = _num(st.get("duration"))
            info["gps"] = info["gps"] or parse_gps(
                st_tags.get("location") or st_tags.get("com.apple.quicktime.location.iso6709") or "")
        elif kind == "audio":
            info["has_audio"] = True
            info["audio_codec"] = st.get("codec_name") or ""
    return info


def _keyframe_times(path, cancel=None) -> list[float]:
    if not shutil.which("ffprobe"):
        return []
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
           "-show_entries", "frame=pts_time", "-of", "csv=p=0", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.SubprocessError):
        return []
    if cancel is not None and cancel.is_set():
        return []
    out = []
    for line in (r.stdout or "").splitlines():
        t = _num(line.strip().rstrip(","))
        if t >= 0:
            out.append(round(t, 3))
    return out


def _pick_times(times: list[float], duration: float, n: int) -> list[float]:
    """Ключевые кадры + равномерная сетка: даже если в видео один I-кадр,
    кадры всё равно покроют весь ролик."""
    cand = {round(t, 3) for t in times if t >= 0}
    if duration > 0 and n > 0:
        step = duration / (n + 1)
        cand |= {round(step * (i + 1), 3) for i in range(n)}
    cand = sorted(cand)
    if not cand:
        return [0.0]
    if len(cand) <= n:
        return cand
    idx = sorted({round(i * (len(cand) - 1) / (n - 1)) for i in range(n)})
    return [cand[i] for i in idx]


def _cache_dir(path: Path) -> Path:
    try:
        st = path.stat()
        key = f"{path.resolve()}|{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        key = str(path)
    return CACHE_ROOT / hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:16]


def _grab(path: Path, t: float, out: Path, timeout: int = 60) -> bool:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, t):.3f}",
           "-i", str(path), "-frames:v", "1", "-q:v", "3",
           "-vf", "scale=1280:-2:force_original_aspect_ratio=decrease",
           "-y", str(out)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("кадр %s на %s: %s", path.name, t, e)
        return False
    return out.exists() and out.stat().st_size > 0


def frames(path, max_n: int = MAX_FRAMES, cancel=None, refresh: bool = False) -> list[dict]:
    """Ключевые кадры видео → [{'t': сек, 'path': jpg, 'time': 'м:сс'}]."""
    path = Path(path)
    if not have_ffmpeg():
        return []
    dest = _cache_dir(path)
    meta = dest / "frames.json"
    if meta.exists() and not refresh:
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            if all(Path(f["path"]).exists() for f in data):
                return data
        except (ValueError, OSError):
            pass
    dest.mkdir(parents=True, exist_ok=True)
    duration = probe(path).get("duration") or 0.0
    times = _pick_times(_keyframe_times(path, cancel), duration, max_n)
    out = []
    for i, t in enumerate(times):
        if cancel is not None and cancel.is_set():
            break
        jpg = dest / f"f{i:02d}_{int(t * 1000):09d}.jpg"
        if not jpg.exists() and not _grab(path, t, jpg):
            continue
        out.append({"t": float(t), "path": str(jpg), "time": _mmss(t)})
    try:
        meta.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return out


def _mmss(t: float) -> str:
    t = max(0, int(round(t)))
    return f"{t // 60}:{t % 60:02d}"


def contact_sheet(items: list[dict], out: Path, cols: int = 4, thumb: int = 320) -> str:
    """Сетка кадров с временем — один файл, удобно смотреть и печатать."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return ""
    if not items:
        return ""
    rows = (len(items) + cols - 1) // cols
    label_h = 22
    sheet = Image.new("RGB", (cols * thumb, rows * (thumb + label_h)), (18, 18, 18))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 14)
    except OSError:
        font = ImageFont.load_default()
    for i, f in enumerate(items):
        try:
            with Image.open(f["path"]) as im:
                im = im.convert("RGB")
                im.thumbnail((thumb, thumb))
        except (OSError, ValueError):
            continue
        x, y = (i % cols) * thumb, (i // cols) * (thumb + label_h)
        sheet.paste(im, (x + (thumb - im.width) // 2, y + (thumb - im.height) // 2))
        draw.text((x + 6, y + thumb + 2), str(f.get("time") or ""), fill=(220, 220, 220), font=font)
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=88)
    return str(out)


def analyze(path, max_n: int = MAX_FRAMES, cancel=None, progress=None,
            refresh: bool = False) -> dict:
    """Полный разбор видео: метаданные + кадры + контактный лист."""
    path = Path(path)
    info = probe(path)
    if progress:
        try:
            progress(f"видео {path.name}: метаданные", None)
        except Exception:  # noqa: BLE001
            pass
    items = frames(path, max_n=max_n, cancel=cancel, refresh=refresh)
    info["frames"] = items
    if items:
        info["contact_sheet"] = contact_sheet(
            items, _cache_dir(path) / "contact.jpg", cols=min(4, len(items)))
        info["frame_times"] = [f["t"] for f in items]
    else:
        info["contact_sheet"] = ""
        info["frame_times"] = []
    info["ok"] = bool(items) or bool(info["gps"])
    log.info("видео %s: %.1f с, %s×%s, кадров %d, GPS %s",
             path.name, info["duration"], info["width"], info["height"], len(items),
             "есть" if info["gps"] else "нет")
    return info


def parse_created(created: str, tz_off: float | None = None) -> tuple[str, str]:
    """creation_time (обычно UTC) → (дата, местное время) с учётом пояса."""
    s = str(created or "").strip()
    if not s:
        return "", ""
    s = s.replace("Z", "+00:00")
    try:
        from datetime import datetime, timedelta
        dt = datetime.fromisoformat(s)
    except ValueError:
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})", s)
        if not m:
            return "", ""
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}", f"{m.group(4)}:{m.group(5)}"
    if dt.tzinfo is None:
        return dt.date().isoformat(), dt.strftime("%H:%M")
    local = dt + timedelta(hours=float(tz_off or 0.0))
    return local.date().isoformat(), local.strftime("%H:%M")


def wait_ready(path, seconds: float = 2.0) -> bool:
    """Файл мог ещё дописываться (запись с телефона). Ждём, пока размер перестанет меняться."""
    p = Path(path)
    last = -1
    end = time.time() + seconds
    while time.time() < end:
        try:
            size = p.stat().st_size
        except OSError:
            return False
        if size == last and size > 0:
            return True
        last = size
        time.sleep(0.25)
    return p.exists()
