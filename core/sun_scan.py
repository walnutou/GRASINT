"""Автоматическая проверка найденных мест через SunCalc.

Для каждого места берётся его часовой пояс, местное время съёмки переводится в точный момент,
считается положение солнца и сверяется с тенью на фото (длина и/или направление).

Важно: в пределах одного города положение солнца почти одинаково, поэтому такая проверка редко различает
кварталы между собой. Она отвечает на другой вопрос: «совместимы ли место, дата, время и тень на фото вообще».
"""
from . import logbus, sun

log = logbus.get("sunscan")

LABEL = {"ok": "сходится", "warn": "сомнительно", "fail": "не сходится", "none": "нет данных"}
ORDER = {"ok": 0, "warn": 1, "none": 2, "fail": 3}


class ScanInputError(ValueError):
    pass


def parse_inputs(date_s, time_s, h_s="", l_s="", bearing_s="", tol_el_s="", tol_az_s=""):
    """Строки из интерфейса → проверенные значения. Бросает ScanInputError с понятным текстом."""
    def num(s, what):
        s = (s or "").strip().replace(",", ".")
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            raise ScanInputError(f"{what}: «{s}» — не число") from None

    try:
        sun.parse_date(date_s)
        sun.parse_time(time_s)
    except ValueError as e:
        raise ScanInputError(str(e)) from None
    h, l_ = num(h_s, "Высота предмета"), num(l_s, "Длина тени")
    if (h is None) != (l_ is None):
        raise ScanInputError("Укажите и высоту предмета, и длину тени — или оставьте оба поля пустыми.")
    if h is not None and (h <= 0 or l_ <= 0):
        raise ScanInputError("Высота предмета и длина тени должны быть больше нуля.")
    return {
        "date": date_s.strip(), "time": time_s.strip(),
        "ratio": (l_ / h) if h else None, "bearing": num(bearing_s, "Азимут тени"),
        "tol_el": num(tol_el_s, "Допуск по высоте") or 6.0, "tol_az": num(tol_az_s, "Допуск по направлению") or 25.0,
    }


def scan(places, inp: dict, tz_of, fallback_tz="UTC"):
    """places: список словарей с lat/lon. tz_of(lat, lon) -> IANA-пояс. Возвращает копии мест с ключом 'sun'."""
    out = []
    for p in places:
        try:
            tz = tz_of(p["lat"], p["lon"]) or fallback_tz
        except Exception:  # noqa: BLE001
            tz = fallback_tz
        try:
            when = sun.make_local(inp["date"], inp["time"], tz)
            res = sun.check(p["lat"], p["lon"], when, inp["ratio"], inp["bearing"], inp["tol_el"], inp["tol_az"])
        except ValueError as e:
            res = {"status": "none", "headline": str(e), "lines": [], "sun_altitude": None, "sun_bearing": None}
        out.append({**p, "sun": {"status": res["status"], "headline": res["headline"], "lines": res["lines"],
                                 "alt": res.get("sun_altitude"), "az": res.get("sun_bearing"), "tz": tz,
                                 "expected_ratio": res.get("expected_ratio"),
                                 "observed_elevation": res.get("observed_elevation")}})
    return out


def summarize(scanned):
    """Сводка: сколько мест сходится, и общий вердикт для баннера."""
    n = len(scanned)
    cnt = {k: sum(1 for p in scanned if p["sun"]["status"] == k) for k in ORDER}
    matched = cnt["ok"] + cnt["warn"]
    if n == 0:
        kind = "empty"
    elif cnt["none"] == n:
        kind = "nodata"
    elif matched:
        kind = "found"
    else:
        kind = "notfound"
    return {"kind": kind, "total": n, "matched": matched, **cnt}

def norm(a: float) -> float:
    """Приводит угол к диапазону [0, 360)."""
    return a % 360.0
def order(scanned, only_matching=True):
    rows = sorted(scanned, key=lambda p: ORDER[p["sun"]["status"]])  # sorted стабилен: порядок по признакам сохраняется
    if only_matching:
        rows = [p for p in rows if p["sun"]["status"] in ("ok", "warn", "none")]
    return rows
