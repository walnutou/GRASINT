"""Проверка GPS из метаданных: координаты в EXIF легко подделать, поэтому их сверяют с тем, что подделать труднее.

Что проверяется (каждая проверка независима, итог — худшая из них):
  1. Часовой пояс: пояс камеры (OffsetTime) должен совпадать с поясом в точке GPS на эту дату.
  2. Время GPS: время спутников (UTC) должно сходиться с временем съёмки и поясом камеры.
  3. Солнце: где оно стояло в этой точке в это время; для ночи — светлый ли кадр.
  4. Следы правки: ExifTool/редактор в метаданных, дата изменения сильно позже съёмки, координаты 0,0.
  5. Нейросеть: входит ли страна из GPS в первые места у StreetCLIP (только предупреждение, она ошибается).

Честно о пределах: проверка находит несогласованность, а не доказывает подлинность. Хорошо сделанная подделка
(правдоподобные время и пояс) её пройдёт.
"""
import re
from datetime import datetime, timedelta, timezone

from . import logbus, sun

log = logbus.get("gpscheck")

RANK = {"ok": 0, "info": 0, "warn": 1, "fail": 2}
EDITORS = re.compile(r"photoshop|lightroom|gimp|snapseed|picsart|paint|canva|affinity|capture one|"
                     r"exiftool|exif editor|geotagg|photo exif|metadata|pixlr|darktable|luminar", re.I)


def _off(s: str):
    m = re.fullmatch(r"([+-])(\d{2}):(\d{2})", (s or "").strip())
    if not m:
        return None
    d = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
    return -d if m.group(1) == "-" else d


def _fmt_off(d: timedelta) -> str:
    m = int(d.total_seconds() // 60)
    sign = "+" if m >= 0 else "-"
    m = abs(m)
    return f"UTC{sign}{m // 60}" + (f":{m % 60:02d}" if m % 60 else "")


def _parse_gps_utc(s: str):
    """'2023:05:01 12:00:03Z' / '2023:05:01 12:00:03.5' → aware datetime (UTC) или None."""
    m = re.match(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{1,2}):(\d{2}):(\d{2})", (s or "").strip())
    if not m:
        return None
    try:
        return datetime(*(int(x) for x in m.groups()), tzinfo=timezone.utc)
    except ValueError:
        return None


def _item(status, text):
    return {"status": status, "text": text}


def _brightness(path):
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("L")
            im.thumbnail((64, 64))
            px = list(im.getdata())
        return sum(px) / len(px) if px else None
    except Exception:  # noqa: BLE001
        return None


def _location_offset(gaz, lat, lon, local: datetime):
    """(IANA-пояс, смещение) места GPS на момент съёмки; (None, None) если справочника нет."""
    if gaz is None:
        return None, None
    from zoneinfo import ZoneInfo

    name = gaz.timezone_at(lat, lon)
    try:
        return name, ZoneInfo(name).utcoffset(local)
    except Exception:  # noqa: BLE001
        return name, None


def check(exif: dict, gaz=None, image_path=None, now=None) -> dict:
    """exif — словарь ExifResult. Возвращает {status, headline, items[], sun{alt,az}|None}."""
    gps, taken, raw = exif.get("gps"), exif.get("taken"), exif.get("raw") or {}
    items, sun_info = [], None
    if not gps:
        return {"status": "none", "headline": "GPS нет", "items": [], "sun": None}
    lat, lon = gps["lat"], gps["lon"]

    # --- 4а. заглушки ---
    if abs(lat) < 1e-4 and abs(lon) < 1e-4:
        items.append(_item("fail", "Координаты 0°, 0° — это «пустое» значение, а не место съёмки."))

    local = None
    if taken and taken.get("local"):
        try:
            local = datetime.fromisoformat(taken["local"])
        except ValueError:
            local = None
    cam_off = _off((taken or {}).get("offset", ""))
    gps_utc = _parse_gps_utc(gps.get("timestamp_utc", ""))

    if local is None:
        items.append(_item("info", "Даты съёмки в метаданных нет — часовой пояс и солнце проверить нечем."))
    else:
        # --- 1/2. пояс и время GPS ---
        loc_name, loc_off = _location_offset(gaz, lat, lon, local)
        derived = None  # смещение камеры, выведенное из времени GPS
        if gps_utc is not None:
            delta = local - gps_utc.replace(tzinfo=None)
            q = round(delta.total_seconds() / 900) * 900
            if abs(q) <= 14 * 3600:
                derived = timedelta(seconds=q)
        if cam_off is not None and gps_utc is not None:
            gap = abs((local - cam_off) - gps_utc.replace(tzinfo=None)).total_seconds() / 60
            if gap <= 15:
                items.append(_item("ok", f"Время GPS (UTC) сходится со временем съёмки и поясом камеры ({_fmt_off(cam_off)})."))
            else:
                items.append(_item("warn", f"Время GPS не сходится с временем съёмки: разница {gap:.0f} мин. "
                                           "Часы камеры сбиты или дату/время в метаданных меняли."))
        elif gps_utc is None:
            items.append(_item("info", "В GPS-данных нет времени спутников — сверить время нечем."))

        effective = cam_off if cam_off is not None else derived
        if effective is None:
            items.append(_item("info", "Часовой пояс камеры неизвестен (нет OffsetTime и времени GPS)."))
        elif loc_off is None:
            items.append(_item("info", "Справочник часовых поясов не загружен — пояс точки не сверен."))
        else:
            diff = abs((effective - loc_off).total_seconds()) / 3600
            where = f"{loc_name}, {_fmt_off(loc_off)}"
            if diff < 0.01:
                items.append(_item("ok", f"Пояс камеры ({_fmt_off(effective)}) совпадает с поясом точки GPS ({where})."))
            else:
                consistent = cam_off is not None and gps_utc is not None and \
                    abs((local - cam_off) - gps_utc.replace(tzinfo=None)).total_seconds() < 900
                if consistent:
                    items.append(_item("fail", f"Время и пояс камеры ({_fmt_off(effective)}) согласованы между собой и со "
                                               f"временем GPS, но не с местом: в точке {where}. Координаты, вероятно, "
                                               "подменены (или снимок сделан у границы поясов)."))
                else:
                    items.append(_item("warn", f"Пояс камеры {_fmt_off(effective)}, а в точке GPS {where} "
                                               f"(разница {diff:g} ч). Либо камера не переводила часы, либо место подменено."))

        # --- 3. солнце ---
        try:
            if effective is not None:
                tz = timezone(effective)
            elif loc_off is not None:
                tz = timezone(loc_off)
            else:
                tz = timezone.utc
            when = local.replace(tzinfo=tz)
            az, alt = sun.position(when, lat, lon)
            sun_info = {"alt": round(alt, 1), "az": round(az, 1)}
            state = "день" if alt > 6 else "сумерки/закат" if alt > -6 else "ночь"
            items.append(_item("info", f"Солнце в точке GPS в момент съёмки: высота {alt:.0f}°, азимут {az:.0f}° ({state})."))
            if image_path and alt < -6:
                br = _brightness(image_path)
                if br is not None and br > 110:
                    items.append(_item("warn", f"По времени и месту GPS там ночь (солнце {alt:.0f}°), а кадр светлый "
                                               "(яркость %.0f из 255). Проверьте дату, время и место." % br))
        except (ValueError, OverflowError):
            pass

    # --- 4. следы правки ---
    soft = _pick(raw, "Software", "CreatorTool", "HistorySoftwareAgent")
    toolkit = _pick(raw, "XMPToolkit")
    if "exiftool" in toolkit.lower() or "exiftool" in soft.lower():
        items.append(_item("warn", "В метаданных следы ExifTool (XMP-инструментарий): файл правили этой программой, "
                                   "через неё же обычно и подменяют GPS."))
    elif soft and EDITORS.search(soft):
        items.append(_item("info", f"Файл обработан программой «{soft[:60]}» — метаданные могли быть изменены."))
    mod = _pick(raw, "ModifyDate")
    try:
        md = datetime.strptime(mod[:19], "%Y:%m:%d %H:%M:%S")
        if local and md - local > timedelta(days=2):
            items.append(_item("info", f"Дата изменения файла ({md:%Y-%m-%d}) намного позже съёмки ({local:%Y-%m-%d}) — "
                                       "файл редактировали."))
    except ValueError:
        pass

    st = max((i["status"] for i in items), key=RANK.get, default="ok")
    st = "ok" if st == "info" else st
    n_real = sum(1 for i in items if i["status"] != "info")
    if st == "fail":
        head = "GPS, вероятно, подменён или перенесён"
    elif st == "warn":
        head = "GPS вызывает сомнения"
    elif n_real:
        head = "GPS правдоподобен: проверки сходятся"
    else:
        head = "GPS не удалось проверить: мало данных"
    log.info("проверка GPS: %s — %s", st, "; ".join(i["text"] for i in items))
    return {"status": st, "headline": head, "items": items, "sun": sun_info, "checked": n_real,
            "limit": "Проверка ищет несогласованность и не доказывает подлинность: аккуратная подделка с правдоподобными "
                     "временем и поясом её пройдёт."}


def _pick(raw: dict, *names) -> str:
    for name in names:
        for k, v in raw.items():
            if k.split(":")[-1] == name and str(v).strip() and not str(v).startswith("(Binary"):
                return str(v)
    return ""


def clip_item(gps: dict, clip: dict, gaz) -> dict:
    """Сверка страны из GPS с гипотезами StreetCLIP. Только предупреждение: нейросеть часто ошибается."""
    isos = gaz.nearest_isos(gps["lat"], gps["lon"]) if gaz is not None else []
    top = clip.get("countries") or []
    if not top:
        return _item("info", "Нейросеть не назвала страны — сверка пропущена.")
    rank = next((i for i, c in enumerate(top) if c["iso"] in isos), None)
    seen = ", ".join(f"{c['country']} {c['p'] * 100:.0f}%" for c in top[:3])
    if not isos:
        return _item("info", "Страну GPS определить нечем (справочник не загружен).")
    country = gaz.countries.get(isos[0], isos[0])
    if rank is not None and rank <= 2:
        p = top[rank]["p"] * 100
        return _item("ok", f"Нейросеть тоже считает, что это {top[rank]['country']} (место №{rank + 1}, {p:.0f}%).")
    if rank is not None:
        return _item("warn", f"Страна GPS ({country}) у нейросети лишь на месте №{rank + 1}. Её версии: {seen}.")
    return _item("warn", f"Нейросеть не видит страну GPS ({country}) среди вероятных. Её версии: {seen}.")


def merge(result: dict, item: dict) -> dict:
    """Добавляет проверку нейросетью и пересчитывает итог (нейросеть сама по себе даёт максимум «сомнения»)."""
    result["items"].append(item)
    st = max((i["status"] for i in result["items"]), key=RANK.get)
    st = "ok" if st == "info" else st
    result["status"] = st
    if st == "warn" and result["headline"].startswith("GPS правдоподобен"):
        result["headline"] = "GPS вызывает сомнения"
    result["checked"] = sum(1 for i in result["items"] if i["status"] != "info")
    return result
