"""Шаг 3: проверка гипотезы физикой — положение солнца (порт формул SunCalc.js) и сверка с тенью.

Азимут здесь считается по компасу: 0° = север, 90° = восток, 180° = юг.
Тень падает в противоположную от солнца сторону: азимут тени = азимут солнца + 180°.
"""
import math
import re
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import logbus

log = logbus.get("sun")

RAD = math.pi / 180
J1970, J2000 = 2440588, 2451545
OBLIQUITY = RAD * 23.4397


def _julian(dt: datetime) -> float:
    return dt.timestamp() / 86400 - 0.5 + J1970


def norm(deg: float) -> float:
    """Угол в градусах -> диапазон [0, 360). Нужен sun_page и sun_regions для азимута тени."""
    return deg % 360.0


def position(dt: datetime, lat: float, lon: float):
    """Возвращает (азимут по компасу °, высота над горизонтом °) для aware-datetime."""
    lw, phi = RAD * -lon, RAD * lat
    d = _julian(dt) - J2000
    M = RAD * (357.5291 + 0.98560028 * d)
    C = RAD * (1.9148 * math.sin(M) + 0.02 * math.sin(2 * M) + 0.0003 * math.sin(3 * M))
    L = M + C + RAD * 102.9372 + math.pi
    dec = math.asin(math.sin(OBLIQUITY) * math.sin(L))
    ra = math.atan2(math.sin(L) * math.cos(OBLIQUITY), math.cos(L))
    H = RAD * (280.16 + 360.9856235 * d) - lw - ra
    az = math.atan2(math.sin(H), math.cos(H) * math.sin(phi) - math.tan(dec) * math.cos(phi))
    alt = math.asin(math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(H))
    return (math.degrees(az) + 180) % 360, math.degrees(alt)


# ---------- время и часовые пояса ----------
def parse_tz(s: str) -> tzinfo:
    s = (s or "").strip()
    if not s or s.upper() in ("UTC", "Z", "GMT"):
        return timezone.utc
    m = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?", s, re.I)
    if m:
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0))
        return timezone(-delta if m.group(1) == "-" else delta)
    try:
        return ZoneInfo(s)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"Неизвестный часовой пояс «{s}». Пример: Europe/Madrid или +02:00") from e


def parse_date(s: str) -> date:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y.%m.%d", "%Y:%m:%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError("Дата должна быть в формате ГГГГ-ММ-ДД, например 2024-06-21")


def parse_time(s: str) -> time:
    s = (s or "").strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            pass
    raise ValueError("Время должно быть в формате ЧЧ:ММ, например 14:30")


def make_local(date_s: str, time_s: str, tz_s: str) -> datetime:
    return datetime.combine(parse_date(date_s), parse_time(time_s), tzinfo=parse_tz(tz_s))


def fmt_min(m: int) -> str:
    m = max(0, min(24 * 60, int(m)))
    return f"{m // 60:02d}:{m % 60:02d}"


# ---------- кривая за сутки и подходящее время ----------
def day_curve(lat: float, lon: float, day: date, tz: tzinfo, step: int = 10):
    base = datetime.combine(day, time(0, 0), tzinfo=tz)
    out = []
    for m in range(0, 24 * 60 + 1, step):
        az, alt = position(base + timedelta(minutes=m), lat, lon)
        out.append((m, alt, az))
    return out


def matching_windows(curve, el_obs: float, tol: float):
    """Интервалы суток (в минутах от полуночи), когда высота солнца ≈ el_obs (± tol)."""
    wins, start, prev = [], None, None
    for m, alt, _ in curve:
        ok = alt > 0 and abs(alt - el_obs) <= tol
        if ok and start is None:
            start = m
        if not ok and start is not None:
            wins.append((start, prev))
            start = None
        prev = m
    if start is not None:
        wins.append((start, prev))
    return wins


# ---------- вердикт ----------
_RANK = {"ok": 0, "warn": 1, "fail": 2}


def check(lat: float, lon: float, when: datetime, shadow_ratio=None, shadow_bearing=None,
          tol_el: float = 6.0, tol_az: float = 25.0) -> dict:
    """shadow_ratio = длина тени / высота предмета; shadow_bearing — азимут тени по компасу."""
    az, alt = position(when, lat, lon)
    res = {
        "status": "none", "headline": "", "lines": [],
        "sun_bearing": round(az, 1), "sun_altitude": round(alt, 1),
        "expected_ratio": None, "expected_shadow_bearing": round((az + 180) % 360, 1),
        "when": when.isoformat(timespec="minutes"), "lat": lat, "lon": lon,
    }
    log.info("SunCalc: %.5f, %.5f, %s → азимут солнца %.1f°, высота %.1f°", lat, lon, res["when"], az, alt)
    verdicts = []

    if alt > 0:
        res["expected_ratio"] = round(1 / math.tan(math.radians(max(alt, 0.5))), 2)
        res["lines"].append(f"Солнце: азимут {az:.0f}°, высота {alt:.1f}°. Тень предмета должна быть "
                            f"≈{res['expected_ratio']}× его высоты и падать в сторону {res['expected_shadow_bearing']:.0f}°.")
    else:
        res["lines"].append(f"Солнце за горизонтом (высота {alt:.1f}°).")

    have_obs = shadow_ratio is not None or shadow_bearing is not None
    if alt <= 0 and have_obs:
        verdicts.append(("fail", "В это время и в этом месте солнце за горизонтом — чёткой тени быть не может."))
    elif alt > 0:
        if shadow_ratio is not None:
            if shadow_ratio <= 0:
                raise ValueError("Длина тени должна быть больше нуля")
            el_obs = math.degrees(math.atan(1 / shadow_ratio))
            d = abs(el_obs - alt)
            st = "ok" if d <= tol_el else "warn" if d <= 2 * tol_el else "fail"
            verdicts.append((st, f"Высота солнца по вашей тени ≈ {el_obs:.1f}°, по расчёту {alt:.1f}° (расхождение {d:.1f}°)."))
            res["observed_elevation"] = round(el_obs, 1)
        if shadow_bearing is not None:
            exp = (az + 180) % 360
            d = abs((shadow_bearing - exp + 180) % 360 - 180)
            st = "ok" if d <= tol_az else "warn" if d <= 2 * tol_az else "fail"
            verdicts.append((st, f"Направление тени {shadow_bearing:.0f}°, ожидается {exp:.0f}° (расхождение {d:.0f}°)."))

    for st, text in verdicts:
        res["lines"].append({"ok": "✓ ", "warn": "≈ ", "fail": "✗ "}[st] + text)
    if verdicts:
        res["status"] = max((v[0] for v in verdicts), key=_RANK.get)
        res["headline"] = {"ok": "Физика сходится", "warn": "Сомнительно",
                           "fail": "Не сходится — гипотеза, скорее всего, неверна"}[res["status"]]
    else:
        res["headline"] = "Недостаточно данных для вердикта"
        res["lines"].append("Введите длину тени и высоту предмета (и, если можете, направление тени с карты).")
    log.info("SunCalc вердикт: %s", res["status"])
    return res
