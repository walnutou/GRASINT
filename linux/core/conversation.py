"""Разбор HTML-переписки: факты, фото, время и кафе.

Это эвристика, не LLM: достаём текст, картинки, время, фразы о себе,
оценку часового пояса и кандидатов-кафе по расстоянию.
"""
from __future__ import annotations

import math
import re
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

from . import geocode, overpass

TAG_RE = re.compile(r"<[^>]+>")
IMG_RE = re.compile(r"""(?:src|href)=["']([^"']+\.(?:jpe?g|png|webp|gif)(?:\?[^"']*)?)["']""", re.I)
TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
DATE_RE = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{2,4})\b")
HOURS_RE = re.compile(r"через\s+(\d+)\s*(?:час|ч\.?)", re.I)
WAKE_RE = re.compile(r"(вставать|встать|на работу|в универ|в школу|на учёбу|университет|школ)", re.I)
CAFE_RE = re.compile(r"(кафе|кофейн|ресторан|столов)", re.I)
WALK_RE = re.compile(r"(пешком|идти|дойти|ходьб|минут|час)", re.I)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data.strip())

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")


def html_text(html: str) -> str:
    p = _Text()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: BLE001
        return unescape(TAG_RE.sub(" ", html))
    text = "\n".join(p.parts)
    return re.sub(r"[ \t]+", " ", text)


MEDIA_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".mp4", ".mov"}


def _resolve_media(ref: str, media_dir: Path | None) -> str | None:
    if not media_dir:
        return None
    ref = unescape(ref).split("?", 1)[0].strip()
    if ref.startswith(("http://", "https://", "data:")):
        return None
    p = media_dir / ref
    if p.is_file():
        return str(p)
    name = Path(ref).name
    for cand in media_dir.rglob(name):
        if cand.is_file():
            return str(cand)
    return None


def _folder_media(media_dir: Path | None) -> list[str]:
    if not media_dir or not media_dir.is_dir():
        return []
    out = []
    for sub in ("photos", "photo", "files", "images", "media"):
        base = media_dir / sub
        if base.is_dir():
            for p in sorted(base.rglob("*")):
                if p.is_file() and p.suffix.lower() in MEDIA_EXT:
                    out.append(str(p))
    if not out:
        for p in sorted(media_dir.rglob("*")):
            if p.is_file() and p.suffix.lower() in MEDIA_EXT:
                out.append(str(p))
    return out


def parse(path, media_dir=None) -> dict:
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    text = html_text(raw)
    media_root = Path(media_dir) if media_dir else None
    photos = []
    media = []
    for u in IMG_RE.findall(raw):
        if u.startswith(("http://", "https://", "data:")):
            if u not in photos:
                photos.append(u)
        else:
            local = _resolve_media(u, media_root)
            if local and local not in media:
                media.append(local)
    if media_root and not media:
        media = _folder_media(media_root)[:500]
    times = []
    for h, m in TIME_RE.findall(text):
        try:
            hh, mm = int(h), int(m)
            if 0 <= hh < 24 and 0 <= mm < 60:
                times.append(f"{hh:02d}:{mm:02d}")
        except ValueError:
            pass
    facts = []
    for line in text.splitlines():
        s = line.strip()
        if len(s) < 8:
            continue
        low = s.lower()
        if any(x in low for x in (" я ", "мне ", "меня ", "мой ", "моя ", "у меня", "живу", "работаю",
                                  "учусь", "универ", "школ", "кафе", "дом", "город", "район", "улиц")):
            if s not in facts:
                facts.append(s[:500])
    return {"path": str(path), "text": text, "photos": photos, "media": media,
            "times": times, "facts": facts[:200], "chars": len(text)}


def infer_timezone(text: str, user_offset: float, default_wake: int = 7) -> dict:
    """Очень грубая оценка пояса собеседника по «через N часов вставать»."""
    hits = []
    for m in HOURS_RE.finditer(text):
        tail = text[m.end():m.end() + 80]
        if not WAKE_RE.search(tail):
            continue
        n = int(m.group(1))
        # если в тексте рядом есть время — берём его, иначе первое время в переписке
        tm = TIME_RE.search(text[max(0, m.start() - 80):m.end() + 120])
        base = None
        if tm:
            # 00:58 округляем до 01:00: так «через 8 часов» не даёт ложную минуту
            base = int(round(int(tm.group(1)) + int(tm.group(2)) / 60)) % 24
        if base is None:
            continue
        wake = (base + n) % 24
        # нормальный подъём 6–9; разница между его временем и типичным
        guess = user_offset + (wake - default_wake)
        hits.append({"hours": n, "message_time": f"{int(base):02d}:{int((base % 1) * 60):02d}",
                     "wake": f"{int(wake):02d}:{int((wake % 1) * 60):02d}",
                     "offset": round(guess, 1)})
    return {"hits": hits, "guess": hits[0]["offset"] if hits else None}


def walk_range(text: str) -> tuple[int, int] | None:
    """Из «до кафе час» → 3.1–7 км при 4–5 км/ч."""
    low = text.lower()
    if not CAFE_RE.search(low) or not WALK_RE.search(low):
        return None
    m0 = CAFE_RE.search(low)
    tail = low[m0.end():m0.end() + 120] if m0 else low
    h = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:час|ч\.?)", tail)
    if h:
        hours = float(h.group(1).replace(",", "."))
        return int(hours * 4000 * 0.78), int(hours * 5000 * 1.22)
    if re.search(r"\bчас", tail):
        return 3100, 7000
    mm = re.search(r"(\d+)\s*(?:минут|мин)", tail)
    if mm:
        mins = int(mm.group(1))
        km = mins / 60 * 4.5
        return int(km * 800), int(km * 1200)
    return 3100, 7000


def cafes_near(city: str, min_m: int, max_m: int, gaz=None) -> list:
    c = geocode.find_city(city, gaz)
    if not c:
        return []
    lat, lon = float(c["lat"]), float(c["lon"])
    r = int(max_m * 1.4)
    q = (f"[out:json][timeout:60];("
         f'node(around:{r},{lat:.6f},{lon:.6f})["amenity"="cafe"];'
         f'way(around:{r},{lat:.6f},{lon:.6f})["amenity"="cafe"];'
         f");out center tags 200;")
    try:
        els = overpass.fetch(q, "https://overpass-api.de/api/interpreter", timeout=75)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for el in els:
        tags = el.get("tags") or {}
        cc = el.get("center") or {}
        la, lo = el.get("lat", cc.get("lat")), el.get("lon", cc.get("lon"))
        if la is None or lo is None:
            continue
        d = 6371000 * 2 * math.asin(math.sqrt(
            math.sin(math.radians(la - lat) / 2) ** 2 +
            math.cos(math.radians(lat)) * math.cos(math.radians(la)) *
            math.sin(math.radians(lo - lon) / 2) ** 2))
        if min_m <= d <= max_m:
            out.append({"name": tags.get("name") or "кафе", "lat": float(la), "lon": float(lo),
                        "dist_m": int(d), "tags": tags})
    out.sort(key=lambda x: x["dist_m"])
    return out


def analyze(path, user_offset: float, city: str = "", gaz=None, media_dir=None) -> dict:
    data = parse(path, media_dir=media_dir)
    tz = infer_timezone(data["text"], user_offset)
    wr = walk_range(data["text"])
    cafes = cafes_near(city, *wr, gaz=gaz) if (city and wr) else []
    return {**data, "tz": tz, "walk": wr, "cafes": cafes}
