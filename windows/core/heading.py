"""Направление камеры: куда смотрел фотограф (азимут по компасу, 0° = север, 90° = восток).

Два способа, оба опираются на положение солнца из core.sun:
  1) солнце видно в кадре — по его положению в пикселях и фокусному расстоянию;
  2) солнца нет, но видно, куда падают тени — по направлению тени относительно камеры.

Допущение: горизонт не завален (крен камеры ≈ 0). Наклон вверх/вниз (pitch) вычисляется сам.
"""
import math
import re


_POINTS = ["север", "северо-северо-восток", "северо-восток", "востоко-северо-восток", "восток",
           "востоко-юго-восток", "юго-восток", "юго-юго-восток", "юг", "юго-юго-запад", "юго-запад",
           "западо-юго-запад", "запад", "западо-северо-запад", "северо-запад", "северо-северо-запад"]


def norm(a: float) -> float:
    return a % 360.0


def diff(a: float, b: float) -> float:
    """Знаковая разность a−b в диапазоне (−180, 180]."""
    d = (a - b + 180.0) % 360.0 - 180.0
    return 180.0 if d == -180.0 else d


def compass_name(az: float) -> str:
    return _POINTS[int((norm(az) + 11.25) // 22.5) % 16]


def parse_focal35(raw: dict) -> float | None:
    """Достаёт эквивалентное фокусное (35 мм) из словаря тегов ExifTool."""
    def find(name):
        for k, v in (raw or {}).items():
            if k.split(":")[-1] == name and str(v).strip():
                return str(v)
        return ""

    s = find("FocalLengthIn35mmFormat")
    if s:
        m = re.search(r"[\d.]+", s)
        if m and float(m.group()) > 0:
            return float(m.group())
    s = find("FocalLength35efl")
    m = re.search(r"equivalent:\s*([\d.]+)", s) or re.search(r"[\d.]+", s)
    if m:
        v = float(m.group(1) if m.re.groups else m.group())
        if v > 0:
            return v
    return None


def focal_px(W: float, H: float, f35: float) -> float:
    """Фокусное расстояние в пикселях по эквиваленту 35 мм (диагональ кадра 43.27 мм)."""
    return f35 / 43.2666 * math.hypot(W, H)


def shadow_azimuth(base, tip, W, H, f35, cam_heading, horizon_y=None):
    """Азимут тени по компасу из двух точек НА ЗЕМЛЕ: основание предмета и конец его тени (пиксели).

    Модель: плоская земля, камера без крена, ось камеры горизонтальна (горизонт на уровне horizon_y, по умолчанию
    середина кадра). Высота камеры в ответ не входит. Возвращает (азимут°, угол от оси камеры°: + вправо) или None,
    если точки не ниже горизонта. Допущение про горизонтальную камеру даёт ошибку, когда камера заметно наклонена."""
    cx = W / 2.0
    yh = H / 2.0 if horizon_y is None else horizon_y
    (xb, yb), (xs, ys) = base, tip
    margin = 0.02 * H
    if yb <= yh + margin or ys <= yh + margin:
        return None
    f = focal_px(W, H, f35)
    dx = (xs - cx) / (ys - yh) - (xb - cx) / (yb - yh)       # в единицах высоты камеры
    dd = f / (ys - yh) - f / (yb - yh)
    if math.hypot(dx, dd) < 1e-9:
        return None
    rel = math.degrees(math.atan2(dx, dd))                    # 0 — от камеры вперёд, + вправо
    return norm(cam_heading + rel), rel


def is_foreshortened(base, tip) -> bool:
    """Тень идёт к камере или от неё (в кадре она круче 45°): длина тени в пикселях сильно занижена перспективой."""
    return abs(tip[1] - base[1]) > abs(tip[0] - base[0])


def describe(az: float, fov: float | None = None) -> list[str]:
    """Текстовое описание: куда смотрит камера и где в кадре стороны света."""
    lines = [f"Камера смотрит на {compass_name(az)} ({az:.0f}°)."]
    half = (fov or 0) / 2
    for name, bearing in (("Север", 0), ("Восток", 90), ("Юг", 180), ("Запад", 270)):
        rel = diff(bearing, az)
        side = "правее" if rel > 0 else "левее"
        if fov and abs(rel) <= half:
            lines.append(f"{name}: в кадре, {side} центра на {abs(rel):.0f}°.")
        elif abs(rel) < 1:
            lines.append(f"{name}: прямо по центру.")
        elif abs(rel) >= 135:
            lines.append(f"{name}: позади камеры.")
        else:
            lines.append(f"{name}: за кадром, {'справа' if rel > 0 else 'слева'} ({abs(rel):.0f}° от центра).")
    return lines
