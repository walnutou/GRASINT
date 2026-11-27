"""Поиск регионов, где солнце даёт такой же азимут тени (или такую же высоту), как на фото.

find_by_sun_shape() — известна ДАТА и азимут тени / высота солнца, надо найти И регионы, И местное время.
Перебирает все моменты суток.

Работает так:
  * Берём сетку точек (РФ / весь мир / одна страна).
  * Для каждой точки считаем sun.position(): азимут и высоту солнца.
  * Азимут тени в точке = азимут солнца + 180°.
  * Совпало с азимутом тени с фото (±допуск) и/или высотой (±допуск) — точка подходит.
  * Группируем по регионам (для РФ — по RU_REGIONS, для мира — по странам).

Внутри одного региона солнце стоит почти одинаково, поэтому результат — это полосы
на карте, где тень могла бы так падать. Это подсказка, а не доказательство.
"""
from datetime import datetime, time as _time, timedelta, timezone

from . import logbus, sun
from .regions import RU_REGIONS

log = logbus.get("sunregions")


class SunRegionsError(ValueError):
    pass


# =============================================================
#  ОБРАТНЫЙ ПОИСК: дата + (азимут и/или высота) → регионы + МЕСТНОЕ ВРЕМЯ
# =============================================================
def find_by_sun_shape(date_, *,
                      elevation: float = None,
                      elevation_tol: float = 8.0,
                      shadow_az: float = None,
                      tolerance: float = 20.0,
                      min_alt: float = 3.0,
                      gaz=None,
                      step_min: int = 10,
                      grid_deg: float = 6.0,
                      tz_filter: str = None,
                      on_progress=None) -> list:
    """Обратная задача: известна ДАТА и азимут тени / высота солнца с фото.
    Находит регионы мира И местное время, когда солнце стояло так.

    Перебирает все моменты суток UTC (шаг step_min минут) и сетку мира (шаг grid_deg).
    Для каждого найденного (точка, момент) определяет регион и местное время.

    Возвращает список регионов:
      [{"region": "Иркутская область", "iso": "RU", "points": 8,
        "local_time": "10:23", "time_from": "10:10", "time_to": "10:40",
        "sun_alt": 54.0, "shadow_az": 137.0,
        "lat": 56.0, "lon": 105.0}, ...]
    Отсортирован по числу точек, потом по времени.
    """
    from zoneinfo import ZoneInfo

    say = on_progress or (lambda m, f=None: None)

    if elevation is None and shadow_az is None:
        raise SunRegionsError("Нужно указать азимут тени или высоту солнца.")
    if shadow_az is not None and not (0 <= shadow_az < 360):
        raise SunRegionsError("Азимут тени должен быть в диапазоне 0–360°.")
    if gaz is None:
        raise SunRegionsError("Для поиска регионов нужен справочник городов.")

    # необязательный фильтр по часовому поясу: сравниваем смещение UTC на дату
    want_off_min = None
    if tz_filter:
        try:
            tz_obj = sun.parse_tz(tz_filter)
            off = tz_obj.utcoffset(datetime.combine(date_, _time(12)))
            want_off_min = int(off.total_seconds() // 60) if off else 0
            log.info("фильтр по часовому поясу: %s → UTC%+03d:%02d",
                     tz_filter, want_off_min // 60, abs(want_off_min) % 60)
        except Exception as e:  # noqa: BLE001
            raise SunRegionsError(f"Не удалось разобрать часовой пояс «{tz_filter}»: {e}") from e

    step = float(grid_deg)
    lat0, lat1 = -80.0, 80.0
    lon0, lon1 = -180.0, 180.0
    n_lat = int((lat1 - lat0) / step) + 1
    n_lon = int((lon1 - lon0) / step) + 1

    minutes = list(range(0, 24 * 60, int(step_min)))
    n_t = len(minutes)
    total = n_lat * n_lon * n_t

    bits = []
    if shadow_az is not None:
        bits.append(f"азимут тени {shadow_az:.1f}° ±{tolerance:.1f}°")
    if elevation is not None:
        bits.append(f"высота солнца {elevation:.1f}° ±{elevation_tol:.1f}°")
    log.info("обратный поиск: дата %s, %s, %d точек × %d моментов = %d",
             date_, ", ".join(bits), n_lat * n_lon, n_t, total)
    say(f"Считаю солнце: {n_lat * n_lon} точек × {n_t} моментов…", 0.02)

    base = datetime.combine(date_, _time(0, 0), tzinfo=timezone.utc)

    buckets = {}   # (iso, region) -> {"times":[...], "alts":[...], "azs":[...], "pts":[...], "tzname":...}
    tz_cache = {}  # (iso, region) -> смещение в минутах

    done = 0
    for i_lat in range(n_lat):
        lat = lat0 + i_lat * step
        if lat > lat1:
            break
        for j in range(n_lon):
            lon = lon0 + j * step
            if lon > lon1:
                break
            try:
                near = gaz.nearest(lat, lon)
            except Exception:  # noqa: BLE001
                continue
            iso = near.get("iso") or ""
            admin1 = str(near.get("admin1") or "")
            tzname = near.get("tz") or "UTC"
            if iso == "RU" and admin1 in RU_REGIONS:
                region = RU_REGIONS[admin1]
            elif iso:
                region = gaz.countries.get(iso, iso)
            else:
                continue
            key = (iso, region)

            if key not in tz_cache:
                try:
                    tz_obj = ZoneInfo(tzname)
                    off = tz_obj.utcoffset(datetime.combine(date_, _time(12)))
                    tz_cache[key] = int(off.total_seconds() // 60) if off else 0
                except Exception:  # noqa: BLE001
                    tz_cache[key] = 0
            off_min = tz_cache[key]

            # если задан фильтр по часовому поясу — регион должен совпасть
            if want_off_min is not None and off_min != want_off_min:
                continue

            for m in minutes:
                done += 1
                when = base + timedelta(minutes=m)
                az, alt = sun.position(when, lat, lon)
                if alt < min_alt:
                    continue
                if elevation is not None and abs(alt - elevation) > elevation_tol:
                    continue
                sh_here = None
                if shadow_az is not None:
                    sh_here = sun.norm(az + 180.0)
                    d = abs((sh_here - shadow_az + 180) % 360 - 180)
                    if d > tolerance:
                        continue
                local_min = (m + off_min) % (24 * 60)
                b = buckets.setdefault(key, {
                    "region": region, "iso": iso,
                    "admin1": admin1 if (iso == "RU" and admin1 in RU_REGIONS) else "",
                    "times": [], "alts": [], "azs": [], "pts": [],
                    "tzname": tzname,
                })
                b["times"].append(local_min)
                b["alts"].append(alt)
                b["azs"].append(sh_here if sh_here is not None else alt)
                b["pts"].append((lat, lon))
        say(f"Считаю солнце: {done}/{total}", 0.02 + 0.95 * done / total)

    out = []
    for b in buckets.values():
        n = len(b["times"])
        if n == 0:
            continue
        times = sorted(b["times"])
        mid = times[n // 2]
        t_from, t_to = times[0], times[-1]
        avg_alt = sum(b["alts"]) / n
        avg_az = sum(b["azs"]) / n
        pts = b["pts"]
        avg_lat = sum(p[0] for p in pts) / n
        avg_lon = sum(p[1] for p in pts) / n

        def fmt(mm):
            mm = mm % (24 * 60)
            return f"{mm // 60:02d}:{mm % 60:02d}"

        out.append({
            "region": b["region"], "iso": b["iso"], "admin1": b["admin1"], "points": n,
            "local_time": fmt(mid),
            "time_from": fmt(t_from),
            "time_to": fmt(t_to),
            "sun_alt": round(avg_alt, 1),
            "shadow_az": round(avg_az, 1) if shadow_az is not None else None,
            "lat": round(avg_lat, 3), "lon": round(avg_lon, 3),
        })
    out.sort(key=lambda r: (-r["points"], r["local_time"]))
    log.info("обратный поиск: %d регионов (топ: %s)", len(out),
             ", ".join(f"{r['region']} ~{r['local_time']} ({r['points']})" for r in out[:5]))
    say("Готово", 1.0)
    return out