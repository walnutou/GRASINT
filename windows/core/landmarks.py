"""Ориентиры: театры, музеи, памятники, вокзалы… StreetCLIP знает города, но не отдельные здания,
поэтому узнаваемое здание он принимает за «просто российский город» (оперный театр Новосибирска → Москва 8 %).

Здесь три источника «эталонов»:
  1. assets/landmarks_ru.json — стартовая база (название, город, координаты);
  2. ваша папка landmarks/ — фото-эталоны: «Город — Название.jpg» или landmarks/Город/Название.jpg
     (координаты: файл places.csv, соседний .json или GPS в EXIF самого фото);
  3. landmarks/auto/ — каталог, собранный кнопкой «Пополнить каталог» из OSM (объекты с тегом wikimedia_commons)
     и Wikimedia Commons (фото + координаты).
Сравнение: (а) вектор снимка ↔ векторы эталонных фото, (б) вектор снимка ↔ подпись «A photo of <название>, <город>»,
(в) для лучших — совпадение ключевых точек SIFT с эталоном. Чем больше эталонных фото, тем надёжнее: одна подпись без фото —
это подсказка нейросети, а совпавшие SIFT-точки — почти доказательство.
"""
import csv
import hashlib
import io
import json
import re
import time
from pathlib import Path
from urllib.parse import quote

import numpy as np
import requests

from . import logbus, mapillary, overpass, safety, thermal
from .paths import BASE_DIR, CACHE_DIR, HEADS_ASSETS

log = logbus.get("landmarks")
LM_DIR = BASE_DIR / "landmarks"
AUTO_DIR = LM_DIR / "auto"
SEED = HEADS_ASSETS / "landmarks_ru.json"
EMB_DIR = CACHE_DIR / "landmarks"
EMB_DIR.mkdir(exist_ok=True)
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
STRONG_CONF = 0.8
COMMONS = "https://commons.wikimedia.org/wiki/Special:FilePath/"
UA = {"User-Agent": "GRASINT/1.0 (personal research tool)"}

# Гербы, флаги, карты, эмблемы, логотипы и т. п. — это «главное фото» статьи Википедии, но это не фото места.
# Фильтруем по имени статьи И по URL картинки: имя может быть «Зея», а файл — Coat_of_Arms_of_Zeya.png.
JUNK_RX = re.compile(
    r"герб|флаг|coat[_ ]?of[_ ]?arms|flag[_ ]?of|эмблем|emblem|логотип|logo|"
    r"монет|banknote|марка|postage|stamp|"
    r"\bкарта\b|\bmap\b|\bmaps\b|\bplan\b|district\b|район\b|"
    r"административ|administrative|"
    r"\bflag\b|\bcrest\b|seal[_ ]?of|\bseal\b",
    re.I,
)

# Ограничения нагрузки (меняются в Настройках): фото в секунду на скачивание и на обработку нейросетью,
# и сколько НОВЫХ эталонов можно посчитать прямо во время одного анализа (остальные досчитываются в фоне).
LIMITS = {"dl_rate": 1.0, "emb_rate": 0.5, "emb_cap": 40}
PENDING = {"n": 0}  # сколько эталонов осталось без вектора после последнего анализа



def _pace(t_start, rate, cancel=None):
    """Пауза до нужного темпа: не чаще `rate` операций в секунду. Прерывается по cancel."""
    end = t_start + 1.0 / max(rate, 0.05)
    while time.time() < end:
        if cancel is not None and cancel.is_set():
            return
        time.sleep(min(0.2, max(0.0, end - time.time())))


def norm(s: str) -> str:
    s = (s or "").lower().replace("ё", "е")
    return " ".join(re.sub(r"[^\w\s]", " ", s).split())


def _is_junk(name: str, url: str = "") -> bool:
    """Похоже на герб / флаг / карту / эмблему, а не на фото места. Смотрим и имя статьи, и URL файла."""
    return bool(JUNK_RX.search(name or "") or JUNK_RX.search(url or ""))


def _phash(data: bytes, side: int = 16) -> str:
    """Perceptual hash: уменьшаем до 16×16 в оттенках серого и берём sha1 пикселей.
    Ловит одну и ту же картинку в разном размере и качестве — в отличие от sha1 сырых байтов."""
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(data)).convert("L").resize((side, side))
        return hashlib.sha1(bytes(im.getdata()), usedforsecurity=False).hexdigest()
    except Exception:  # noqa: BLE001
        return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def _phash_file(path) -> str:
    try:
        return _phash(Path(path).read_bytes())
    except OSError:
        return ""


# ---------- база ----------
def _gps(path):
    """GPS из EXIF самого фото-эталона (если снято на телефон)."""
    try:
        from PIL import Image

        g = Image.open(path).getexif().get_ifd(0x8825)
        if not g or 2 not in g or 4 not in g:
            return None

        def dms(v, ref):
            d = float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
            return -d if ref in ("S", "W") else d

        return dms(g[2], g.get(1, "N")), dms(g[4], g.get(3, "E"))
    except Exception:  # noqa: BLE001
        return None


def _split_name(path: Path):
    """«Новосибирск — Театр оперы и балета 2.jpg» → ('Новосибирск', 'Театр оперы и балета').
    Если разделителя нет, город берётся из имени подпапки (landmarks/Город/Название.jpg)."""
    stem = re.sub(r"\s*[\(_]?\d{1,2}[\)]?$", "", path.stem).strip()
    parts = re.split(r"\s+[—–-]\s+|__", stem, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    parent = path.parent
    if parent != LM_DIR and parent.name != "auto":
        return parent.name, stem
    return "", stem


def _read_places_csv():
    out = {}
    f = LM_DIR / "places.csv"
    if f.exists():
        try:
            for row in csv.reader(f.read_text(encoding="utf-8-sig").splitlines(), delimiter=";"):
                if len(row) >= 3:
                    out[norm(row[0])] = (float(row[1].replace(",", ".")), float(row[2].replace(",", ".")))
        except (ValueError, OSError) as e:
            log.warning("places.csv не прочитан: %s", e)
    return out


def load_db(gaz=None) -> list:
    """Список ориентиров: {'city','name','name_en','lat','lon','images':[пути],'approx':bool,'source'}."""
    db, index = [], {}

    def add(city, name, lat, lon, source, **extra):
        k = (norm(city), norm(name))
        if k in index:
            return index[k]
        d = {"city": city, "name": name, "name_en": extra.get("name_en", ""), "city_en": extra.get("city_en", ""),
             "country": extra.get("country", ""), "lat": lat, "lon": lon, "images": [], "approx": lat is None,
             "source": source, "kind": extra.get("kind", "")}
        index[k] = d
        db.append(d)
        return d

    try:
        for it in json.loads(SEED.read_text(encoding="utf-8"))["landmarks"]:
            add(it["city"], it["name"], it["lat"], it["lon"], "база", name_en=it.get("name_en", ""),
                city_en=it.get("city_en", ""), country=it.get("country", ""), kind=it.get("kind", ""))
    except (OSError, ValueError, KeyError) as e:
        log.warning("стартовая база ориентиров не прочитана: %s", e)

    csv_places = _read_places_csv()
    if LM_DIR.exists():
        for f in sorted(LM_DIR.rglob("*")):
            if f.suffix.lower() not in IMG_EXT or not f.is_file():
                continue
            if _is_junk(f.stem):
                continue  # в вашей папке герб / карта — тоже пропускаем
            side = f.with_suffix(".json")
            meta = {}
            if side.exists():
                try:
                    meta = json.loads(side.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    meta = {}
            city, name = meta.get("city") or _split_name(f)[0], meta.get("name") or _split_name(f)[1]
            lat, lon = meta.get("lat"), meta.get("lon")
            if lat is None:
                lat, lon = csv_places.get(norm(name), (None, None))
            if lat is None:
                lat, lon = (_gps(f) or (None, None))
            d = add(city, name, lat, lon, meta.get("source") or "ваша папка")
            if d["lat"] is None and lat is not None:
                d["lat"], d["lon"], d["approx"] = lat, lon, False
            d["images"].append(str(f))
    # у ориентира без координат точка — центр города (честно помечено «approx»)
    for d in db:
        if d["lat"] is None and gaz is not None and d["city"]:
            try:
                from . import geocode

                c = geocode._offline(d["city"], gaz)
                if c:
                    d["lat"], d["lon"], d["approx"] = c["lat"], c["lon"], True
            except Exception:  # noqa: BLE001
                pass
    db = [d for d in db if d["lat"] is not None]
    log.info("каталог ориентиров: %d, из них с эталонными фото: %d", len(db), sum(1 for d in db if d["images"]))
    return db



def stats(db) -> dict:
    return {"landmarks": len(db), "with_photos": sum(1 for d in db if d["images"]),
            "photos": sum(len(d["images"]) for d in db), "cities": len({norm(d["city"]) for d in db})}


_SEED_CITIES = {}


def canon_city(name: str) -> str:
    """«Moscow» → «Москва», если город есть в стартовой базе (чтобы каталоги не двоились по языкам названия)."""
    if not _SEED_CITIES:
        try:
            for it in json.loads(SEED.read_text(encoding="utf-8"))["landmarks"]:
                _SEED_CITIES[norm(it["city"])] = it["city"]
                if it.get("city_en"):
                    _SEED_CITIES[norm(it["city_en"])] = it["city"]
        except (OSError, ValueError, KeyError):
            _SEED_CITIES["_"] = "_"
    return _SEED_CITIES.get(norm(name), name)


# ---------- вектора эталонов ----------
def _has_emb(locator, path) -> bool:
    p = Path(path)
    key = hashlib.sha1(f"{p}|{p.stat().st_mtime_ns}|{locator.model_id}".encode(), usedforsecurity=False).hexdigest()[:20]
    return (EMB_DIR / f"{key}.npy").exists()


def _img_emb(locator, path):
    p = Path(path)
    key = hashlib.sha1(f"{p}|{p.stat().st_mtime_ns}|{locator.model_id}".encode(), usedforsecurity=False).hexdigest()[:20]
    f = EMB_DIR / f"{key}.npy"
    if f.exists():
        try:
            return np.load(f)
        except Exception:  # noqa: BLE001
            pass
    emb = locator._encode_image(path)
    np.save(f, emb)
    return emb


def _prompt(d) -> str:
    name = d.get("name_en") or d["name"]
    city = d.get("city_en") or d["city"]
    return f"A photo of {name}, {city}" + (f", {d['country']}." if d.get("country") else ".")


def identify(locator, photo, db, say=None, top=3, img_filter=None) -> list:
    """Лучшие ориентиры для снимка: список словарей по убыванию уверенности (conf 0..1)."""
    if not db:
        return []
    say = say or (lambda m: None)
    img = locator.image_embedding(photo)
    say("Сверяю с каталогом ориентиров…")
    if getattr(locator, "has_text", True):
        temb = locator._cached("landmarks_txt", [_prompt(d) for d in db])
        from .geoclip import softmax

        raw = temb @ img
        p_text = softmax(locator.scale * raw)
    else:  # GeoCLIP без текстового энкодера: опираемся только на сходство с эталонными фото
        raw = np.zeros(len(db), dtype=np.float32)
        p_text = raw
    # softmax относителен: у любого фото найдётся «лучшее» здание. Поэтому ещё считаем, насколько лучший по названию
    # выделяется на фоне остальных (z-оценка): у случайного фото лучший из десятков подписей обычно z≈2–2.5.
    z = (raw - raw.mean()) / (raw.std() + 1e-6)
    rows = {}
    budget, pending, t_e = LIMITS["emb_cap"], 0, 0.0
    for i in sorted(range(len(db)), key=lambda k: -raw[k]):  # сначала эталоны, чьё название больше всего похоже на снимок
        d = db[i]
        sim, best = -1.0, None
        allowed = img_filter is None or img_filter(d)
        for pth in d["images"]:  # уже посчитанные вектора берём у всех городов (это бесплатно), новые — только у разрешённых
            try:
                if not _has_emb(locator, pth):
                    if not allowed:  # город не среди гипотез: нейросеть над его фото не греем
                        continue
                    if budget <= 0:
                        pending += 1
                        continue
                    budget -= 1
                    thermal.wait_if_hot(None, say)  # перегрев — ждём, пока процессор остынет
                    _pace(t_e, LIMITS["emb_rate"])  # не чаще emb_rate новых фото в секунду
                    t_e = time.time()
                s = float(np.dot(img, _img_emb(locator, pth)))
            except Exception as e:  # noqa: BLE001
                log.debug("эталон %s пропущен: %s", pth, e)
                continue
            if s > sim:
                sim, best = s, pth
        s_img = max(0.0, min(1.0, (sim - 0.6) / 0.4)) ** 2 if best else 0.0
        rows[i] = {"i": i, "p_text": float(p_text[i]), "z": float(z[i]), "sim": sim if best else None, "ref": best,
                   "rank": max(float(p_text[i]) if z[i] >= 3.0 else 0.0, s_img)}
    PENDING["n"] = pending
    if pending:
        log.info("эталонов без вектора осталось: %d (кнопка «Досчитать эталоны» или фоновая загрузка)", pending)
    rows = list(rows.values())
    rows.sort(key=lambda r: -r["rank"])
    out = []
    for r in rows[:6]:
        d = db[r["i"]]
        inl = mapillary.sift_inliers(photo, r["ref"]) if r["ref"] else None
        conf, tier = _confidence(r["sim"], inl, r["z"])
        out.append({"name": d["name"], "city": d["city"], "country": d.get("country", ""), "lat": d["lat"], "lon": d["lon"],
                    "approx": d["approx"], "source": d["source"], "p_text": r["p_text"], "z": round(r["z"], 1),
                    "sim": r["sim"], "inliers": inl, "ref": r["ref"], "conf": conf, "tier": tier, "kind": d.get("kind", "")})
    out.sort(key=lambda x: -x["conf"])
    log.info("ориентиры: %s", "; ".join(f"{o['city']} — {o['name']} {o['conf'] * 100:.0f}% ({o['tier']})" for o in out[:3]))
    return [o for o in out if o["conf"] >= 0.3][:top]


def _confidence(sim, inl, z=0.0):
    """Уверенность строится на эталонных фото. Название само по себе — только подсказка (не выше 50 %)."""
    if inl is not None and inl >= mapillary.MIN_SAME:
        return 0.97, f"то же здание, что на эталонном фото (общих точек {inl})"
    if inl is not None and inl >= mapillary.MIN_LIKELY:
        return 0.90, f"вероятно то же здание (общих точек {inl})"
    if sim is not None and sim >= 0.92:
        return 0.85, f"очень похоже на эталонное фото ({sim * 100:.0f}%)"
    if sim is not None and sim >= 0.8:
        return 0.45, f"похоже на эталонное фото ({sim * 100:.0f}%), но ключевые точки не подтвердили"
    if z >= 3.0:
        return 0.5, "подсказка по названию: нужны эталонные фото для подтверждения"
    return 0.1, "слабое совпадение по названию"


# ---------- что человек отметил до анализа ----------
KIND_WORDS = {
    "Храм / церковь": r"церк|собор|храм|монастыр|мечет|синагог|церковь|church|cathedral|mosque|monastery|temple",
    "Театр / музей": r"театр|музе|филармон|галере|цирк|theat|museum|gallery|opera",
    "Вокзал / станция": r"вокзал|станци|аэропорт|station|airport|terminal",
    "Больница": r"больниц|госпитал|клиник|hospital|clinic",
    "Памятник / мемориал": r"памятник|монумент|мемориал|статуя|обелиск|monument|memorial|statue",
    "Университет / школа": r"университет|академи|институт|школ|гимнази|university|academy|school|college",
    "Мост": r"мост|bridge",
    "Администрация / суд": r"администрац|мэри|суд|дума|правительств|townhall|court|parliament|palace",
}


def filter_kind(db: list, sub: str) -> list:
    """Оставляет ориентиры нужного типа (по названию и полю kind). Пусто/«Любой» — без фильтра."""
    rx = KIND_WORDS.get(sub)
    if not rx:
        return db
    rg = re.compile(rx, re.I)
    return [d for d in db if rg.search(" ".join((d.get("name", ""), d.get("name_en", ""), d.get("kind", ""))))]


def _city_filter(out: dict, extra=()):
    """Функция «этот ориентир из города-гипотезы?»: фото сверяем только у городов, которые назвала нейросеть.

    НО: если нейросеть не уверена в топ-гипотезе (p < 0.25), фильтр отключается. Иначе узнаваемое здание
    из «непопулярного» города (ГЭС, Москва) вообще не дойдёт до сверки с эталоном — нейросеть назовёт
    областной центр, а эталоны реального места будут отброшены.
    """
    places = (out.get("places") or [])[:5]
    if not places or float(places[0].get("p") or 0) < 0.25:
        return None
    names = set()
    for p in places:
        for n in (p.get("city", ""), canon_city(p.get("city", ""))):
            names.add(norm(n))
    names |= {norm(x) for x in extra if x}
    names.discard("")

    def ok(d):
        return norm(d.get("city", "")) in names or norm(d.get("city_en", "")) in names

    return ok


# ---------- встраивание в результат StreetCLIP ----------
def apply(locator, photo, out: dict, cfg: dict, gaz=None, say=None, cancel=None, pre=None) -> dict:
    """Дописывает out['landmarks'] и, если ориентир опознан уверенно (совпало с эталонным фото), ставит его первой гипотезой.
    Если нейросеть лишь подсказала название, а эталонных фото нет, докачивает их для этого города (OSM + Commons) и проверяет."""
    for k in ("places", "candidates"):
        out[k] = [p for p in out.get(k, []) if not p.get("landmark")]
    out["landmark_hit"] = None
    if not cfg.get("landmarks_on", True):
        out["landmarks"] = []
        return out
    pre = pre or {}
    shot = pre.get("shot", "auto")
    if shot in ("terrain", "window"):  # на фото не здание: сверку с каталогом зданий не запускаем (экономит процессор)
        out["landmarks"], out["landmarks_skip"] = [], {"terrain": "Вы отметили «Местность»", "window": "Вы отметили «Из окна»"}[shot]
        return out
    db = load_db(gaz)
    out["landmark_stats"] = stats(db)
    if shot == "building":  # здание: сверяем со всеми зданиями каталога (по типу, если он выбран)
        db = filter_kind(db, pre.get("sub", ""))
        img_filter = None
    else:  # авто: фото-эталоны только у городов-гипотез, остальные — по названию
        img_filter = _city_filter(out)
    items = identify(locator, photo, db, img_filter=img_filter)
    out["landmark_stats"]["pending"] = PENDING["n"]
    hint = [it for it in items if not it["ref"] and it["z"] >= 3.0]
    if hint and cfg.get("landmarks_auto_catalog", True):
        cities = []
        for it in hint:
            if it["city"] not in [c["city"] for c in cities]:
                cities.append({"city": it["city"], "lat": it["lat"], "lon": it["lon"]})
        try:
            got = build_catalog(cities[:2], cfg.get("overpass_url", "https://overpass-api.de/api/interpreter"), limit=25,
                                radius_km=10, on_progress=say, cancel=cancel)
        except Exception as e:  # noqa: BLE001  — нет сети и т. п.: остаёмся с подсказкой
            log.warning("эталоны не докачаны: %s", e)
            got = {"new": 0}
        if got.get("new"):
            db = load_db(gaz)
            out["landmark_stats"] = stats(db)
            if shot == "building":
                db = filter_kind(db, pre.get("sub", ""))
            items = identify(locator, photo, db, img_filter=img_filter)
            out["landmark_stats"]["pending"] = PENDING["n"]
    out["landmarks"] = items
    # Промоушен в первую гипотезу: уверенно по conf ИЛИ подтверждено ключевыми точками SIFT
    # (совпадение SIFT-точек — почти доказательство, оно важнее процента схожести эмбеддингов).
    top = items[0] if items else None
    if top and (top["conf"] >= STRONG_CONF or (top.get("inliers") and top["inliers"] >= mapillary.MIN_SAME)):
        out["landmark_hit"] = promote(out, top, gaz)
    return out


def as_place(b: dict, gaz=None) -> dict:
    """Ориентир → запись в списке гипотез (рядом с городами StreetCLIP)."""
    tz = gaz.timezone_at(b["lat"], b["lon"]) if gaz is not None else ""
    country = b.get("country") or "Russia"
    return {"city": b["city"], "country": country, "iso": "RU" if country == "Russia" else "", "lat": b["lat"], "lon": b["lon"],
            "tz": tz, "p": b["conf"], "p_country": 1.0, "p_city": b["conf"], "admin1": "", "landmark": b["name"],
            "landmark_tier": b["tier"]}


def promote(out: dict, b: dict, gaz=None) -> dict:
    """Ставит ориентир первой гипотезой (старый ориентир из этого списка убирается)."""
    for k in ("places", "candidates"):
        out[k] = [p for p in out.get(k, []) if not p.get("landmark")]
    place = as_place(b, gaz)
    out["places"].insert(0, place)
    out["candidates"].insert(0, place)
    return place



# ---------- пополнение каталога из OSM + Wikimedia Commons ----------
def _safe(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', " ", s).strip()[:80]


WIKI = ["https://ru.wikipedia.org/w/api.php", "https://en.wikipedia.org/w/api.php"]


def _wiki_places(lat, lon, radius_m, cancel=None, limit=50, thumb=800):
    """Статьи Википедии рядом с точкой, у которых есть главное фото: [{'name','lat','lon','thumb'}].
    Это один лёгкий запрос (секунды), в отличие от Overpass. Гербы, флаги, карты и эмблемы отсеиваются сразу —
    у статьи «Зея» главное фото может быть гербом города, а не фотографией места."""
    out, seen = [], set()
    for api in WIKI:
        if cancel is not None and cancel.is_set():
            break
        try:
            r = requests.get(api, params={
                "action": "query", "format": "json", "generator": "geosearch", "ggscoord": f"{lat}|{lon}",
                "ggsradius": int(min(radius_m, 10000)), "ggslimit": limit, "prop": "pageimages|coordinates",
                "piprop": "thumbnail", "pithumbsize": thumb, "colimit": limit}, headers=UA, timeout=15)
            r.raise_for_status()
            pages = (r.json().get("query") or {}).get("pages") or {}
        except (requests.RequestException, ValueError) as e:
            log.warning("Википедия %s: %s", api.split("/")[2], e)
            continue
        for p in sorted(pages.values(), key=lambda p: p.get("index", 0)):
            th, co = (p.get("thumbnail") or {}).get("source"), (p.get("coordinates") or [None])[0]
            name = re.sub(r"\s*\(.*?\)\s*$", "", p.get("title", "")).strip()
            if not th or not co or not name:
                continue
            if _is_junk(name, th):
                log.debug("Википедия: пропускаю «%s» (герб/флаг/карта)", name)
                continue
            if norm(name) not in seen:
                seen.add(norm(name))
                out.append({"name": name, "lat": co["lat"], "lon": co["lon"], "thumb": th})
    return out


def _osm_places(lat, lon, url, radius_km, cancel=None):
    """Запасной источник: лёгкий запрос к одному серверу Overpass (без повторов, малый радиус, 35 с)."""
    a = f"(around:{int(min(radius_km, 6) * 1000)},{lat:.6f},{lon:.6f})"
    q = ("[out:json][timeout:25];(" + "".join(f'nwr["wikimedia_commons"]["name"]{sel}{a};' for sel in (
        '["tourism"~"attraction|museum"]', '["historic"]', '["amenity"~"theatre|place_of_worship"]')) + ");out center tags 120;")
    try:
        els = overpass.fetch(q, url, attempts=1, timeout=35, use_mirrors=False, cancel=cancel)
    except overpass.Cancelled:
        raise
    except overpass.OverpassError as e:
        log.warning("каталог (OSM): %s", e)
        return []
    out = []
    for el in els:
        t, ctr = el.get("tags", {}), overpass._center(el)
        c = t.get("wikimedia_commons", "")
        name = t.get("name", "")
        if c.startswith("File:") and ctr and name and not _is_junk(name, c):
            out.append({"name": name, "lat": ctr[0], "lon": ctr[1], "thumb": COMMONS + quote(c[5:]) + "?width=800",
                        "commons": c})
    return out


def build_catalog(cities, url, limit=40, radius_km=12, on_progress=None, cancel=None, budget_s=240, use_osm=True,
                  thumb=800) -> dict:
    """cities: [{'city','lat','lon'}]. Для каждого города берёт достопримечательности с фото из Википедии (быстро), а если
    их мало — из OSM (тег wikimedia_commons), скачивает фото в landmarks/auto/<Город>/ и пишет рядом .json с названием и
    координатами. on_progress(текст, доля 0..1). Всего не дольше budget_s секунд; прерывается по cancel.

    Дедуп по perceptual hash: одна и та же картинка из ru- и en-Википедии не сохраняется дважды.
    Мусор (гербы/флаги/карты) не скачивается вообще."""
    say = on_progress or (lambda m, f=None: None)
    t0 = time.time()
    total = {"cities": 0, "new": 0, "skipped": 0, "errors": 0, "stopped": ""}

    def stop():
        if cancel is not None and cancel.is_set():
            total["stopped"] = "остановлено"
        elif time.time() - t0 > budget_s:
            total["stopped"] = "вышло время"
        return bool(total["stopped"])

    n = max(len(cities), 1)
    for ci, c in enumerate(cities):
        c = {**c, "city": canon_city(c["city"])}
        if stop():
            break
        base = ci / n
        folder = AUTO_DIR / _safe(c["city"])
        marker = folder / ".done"
        if marker.exists() and time.time() - marker.stat().st_mtime < 30 * 86400:
            total["skipped"] += 1  # этот город пополнялся недавно — сеть повторно не спрашиваем
            continue
        say(f"{c['city']}: ищу достопримечательности с фото (Википедия)…", base)
        rad = c.get("radius_km", radius_km)  # у отдельных точек (круг на карте без городов) свой радиус
        items = _wiki_places(c["lat"], c["lon"], rad * 1000, cancel, thumb=thumb)
        if use_osm and len(items) < 5 and not stop():
            say(f"{c['city']}: в Википедии мало, пробую OSM (до 35 с)…", base)
            try:
                items += _osm_places(c["lat"], c["lon"], url, rad, cancel)
            except overpass.Cancelled:
                stop()
        if not items:
            log.warning("каталог %s: источники ничего не дали", c["city"])
            total["errors"] += 1
            continue
        total["cities"] += 1
        folder.mkdir(parents=True, exist_ok=True)
        got = 0
        # perceptual hash уже сохранённых фото: ловит одну и ту же картинку в разном размере/качестве.
        # sha1 сырых байтов не ловил (ru- и en-Википедия отдают разные размеры при ?width=).
        seen_ph = set()
        for old_f in folder.glob("*.jpg"):
            h = _phash_file(old_f)
            if h:
                seen_ph.add(h)
        for it in items:
            if got >= limit or stop():
                break
            img = folder / f"{_safe(it['name'])}.jpg"
            if img.exists():
                total["skipped"] += 1
                continue
            t_dl = time.time()
            say(f"{c['city']}: фото «{it['name']}» ({got + 1}/{min(limit, len(items))}); город {ci + 1} из {n}",
                base + got / max(limit, 1) / n)
            try:
                r = requests.get(it["thumb"], headers=UA, timeout=20)
                r.raise_for_status()
                if "image" not in r.headers.get("Content-Type", "image") or not safety.small_enough(r):
                    continue
                ph = _phash(r.content)
                if ph in seen_ph:
                    total["skipped"] += 1
                    _pace(t_dl, LIMITS["dl_rate"], cancel)
                    continue
                seen_ph.add(ph)
                img.write_bytes(r.content)
                img.with_suffix(".json").write_text(json.dumps(
                    {"city": c["city"], "name": it["name"], "lat": it["lat"], "lon": it["lon"],
                     "source": "Wikipedia/OSM + Wikimedia Commons", "commons": it.get("commons", "")}, ensure_ascii=False),
                    encoding="utf-8")
                got += 1
                total["new"] += 1
                _pace(t_dl, LIMITS["dl_rate"], cancel)  # темп из настроек (Wikimedia просит не частить)
            except (requests.RequestException, OSError) as e:
                log.debug("фото %s не скачалось: %s", it["thumb"], e)
                total["errors"] += 1
        if got or any(folder.glob("*.jpg")):
            marker.write_text(time.strftime("%Y-%m-%d"), encoding="utf-8")
    log.info("каталог пополнен: %s (%.0f с)", total, time.time() - t0)
    return total





