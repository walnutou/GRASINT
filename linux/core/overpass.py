"""Устойчивые запросы к Overpass: повторы, запасные серверы и разбиение большой области на плитки.

Публичный Overpass часто отвечает 429/500/502/504 на тяжёлые запросы (большой радиус, много фильтров).
Поэтому: 1) сначала последний удачный сервер, 2) основной из настроек, 3) зеркала;
занятый (429) или упавший сервер уходит в остывание на 30–90 секунд и не дёргается каждым запросом.
4) Если область большая и сервер не тянет — режем её на квадраты и собираем результат по частям.
"""
import hashlib
import json
import math
import re
import threading
import time

import requests

from . import logbus
from .paths import CACHE_DIR

log = logbus.get("overpass")

# Порядок: свой сервер из настроек → последний удачный → эти зеркала.
# kumi.systems и private.coffee — один и тот же сервер, поэтому kumi не дублируем.
FALLBACKS = [
    # Россия/глобальные данные, без ключа и лимитов (VK Maps)
    "https://maps.vk.com/osm/tools/overpass/api/interpreter",
    # Бывш. kumi.systems, глобальные данные, без лимитов
    "https://overpass.private.coffee/api/interpreter",
    # Основной FOSSGIS — запасной, если в настройках выбран VK
    "https://overpass-api.de/api/interpreter",
    # Старое зеркало Mail.ru, оставлено последним
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
# Региональные зеркала (osm.ch — Швейцария, dresel — континенты,
# atownsend — Британия) в автоматический fallback не ставим: на запрос
# вне их выгрузки они вернут не ошибку, а пустой результат.
TRANSIENT = {429, 500, 502, 503, 504}
UA = {"User-Agent": "GRASINT/1.0"}
_good = []  # последний сервер, который ответил: с него начинаем следующие запросы
_cooldown = {}  # url -> until: занятый/упавший сервер не дёргаем на каждом запросе


def qstr(text: str) -> str:
    """Безопасная вставка текста в строку Overpass QL (внутри двойных кавычек): экранирует \\ и \", убирает переводы строк."""
    return str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


class OverpassError(Exception):
    """kind: «limit» — нет свободных слотов (429, надо подождать); «heavy» — запрос тяжёлый (таймаут, 500/502/504,
    нехватка памяти: помогает деление области); «down» — сервер недоступен."""

    def __init__(self, msg, kind="down"):
        super().__init__(msg)
        self.kind = kind


class Cancelled(OverpassError):
    """Человек нажал «Отмена»."""

    def __init__(self):
        super().__init__("поиск остановлен", "cancel")


def _sleep(sec, cancel=None):
    """Пауза, которую можно прервать кнопкой «Отмена»."""
    end = time.time() + sec
    while time.time() < end:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        time.sleep(min(0.25, max(0.0, end - time.time())))


class _Transient(Exception):
    def __init__(self, msg, kind="heavy"):
        super().__init__(msg)
        self.kind = kind


def mirrors(primary: str) -> list:
    """Порядок опроса: последний удачный → основной → зеркала.
    Остывающие после 429/5xx серверы уходят в конец, но не исчезают совсем."""
    now = time.time()
    out, cooling = [], []
    for u in ([_good[0]] if _good else []) + [primary] + FALLBACKS:
        if not u or u in out or u in cooling:
            continue
        (cooling if _cooldown.get(u, 0) > now else out).append(u)
    return out + cooling


def _cool(url: str, kind: str) -> None:
    # 429 — занят, ждём дольше; 5xx/таймаут — короткая пауза; down — чуть дольше.
    sec = 90 if kind == "limit" else 30 if kind == "heavy" else 60
    _cooldown[url] = time.time() + sec


def mirror_status() -> list[dict]:
    """Для логов/диагностики: кто в каком порядке и кто остывает."""
    now = time.time()
    return [{"url": u, "cooldown_s": max(0, int(_cooldown.get(u, 0) - now))}
            for u in mirrors("")]


_CACHE = CACHE_DIR / "overpass"
_CACHE_TTL = 14 * 86400


def _cache_path(query: str):
    return _CACHE / (hashlib.sha256(query.encode("utf-8")).hexdigest() + ".json")


def _cache_get(query: str):
    p = _cache_path(query)
    try:
        if p.is_file() and time.time() - p.stat().st_mtime < _CACHE_TTL:
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    return None


def _cache_put(query: str, elements: list):
    try:
        _CACHE.mkdir(parents=True, exist_ok=True)
        p = _cache_path(query)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(elements, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


def _once_blocking(query, url, timeout):
    cached = _cache_get(query)
    if cached is not None:
        return cached
    r = requests.post(url, data={"data": query}, timeout=timeout, headers=UA)
    if r.status_code in TRANSIENT:
        kind = "limit" if r.status_code == 429 else "down" if r.status_code == 503 else "heavy"
        raise _Transient(f"{r.status_code} {url.split('/')[2]}", kind)
    r.raise_for_status()
    try:
        j = r.json()
    except ValueError as e:
        raise _Transient("ответ не JSON", "down") from e
    remark = j.get("remark") or ""
    if re.search(r"error|timed out|out of memory", remark, re.I):  # Overpass может ответить 200, но с ошибкой внутри
        raise _Transient(remark[:100], "heavy")
    els = j.get("elements", [])
    _cache_put(query, els)
    return els


def _once(query, url, timeout, cancel=None):
    """Один запрос. С cancel запрос идёт в отдельном потоке, а ожидание прерывается за доли секунды:
    иначе кнопка «Стоп» выглядела бы мёртвой, пока сервер не ответит (до полутора минут)."""
    if cancel is None:
        return _once_blocking(query, url, timeout)
    box = {}

    def run():
        try:
            box["els"] = _once_blocking(query, url, timeout)
        except BaseException as e:  # noqa: BLE001
            box["err"] = e

    th = threading.Thread(target=run, daemon=True, name="overpass-once")
    th.start()
    while th.is_alive():
        if cancel.is_set():
            raise Cancelled()
        th.join(0.15)
    if "err" in box:
        raise box["err"]
    return box.get("els", [])


def fetch(query, url, attempts=2, timeout=110, pause=3.0, use_mirrors=True, cancel=None):
    """Список объектов или OverpassError (с полем kind), если не ответил ни один сервер."""
    last, kinds = None, set()
    for u in (mirrors(url) if use_mirrors else [url]):
        for a in range(attempts):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            try:
                els = _once(query, u, timeout, cancel)
                _good[:] = [u]
                _cooldown.pop(u, None)
                return els
            except (_Transient, requests.Timeout, requests.ConnectionError) as e:
                kind = getattr(e, "kind", "heavy" if isinstance(e, requests.Timeout) else "down")
                last = e if not isinstance(e, requests.Timeout) else "таймаут " + u.split("/")[2]
                kinds.add(kind)
                _cool(u, kind)
                log.warning("Overpass %s: попытка %d не удалась (%s): %s", u.split("/")[2], a + 1, kind, last)
                if kind == "limit":
                    break  # сервер занят: не долбим его, сразу следующее зеркало
                if a + 1 < attempts:
                    _sleep(pause * (a + 1), cancel)
            except requests.HTTPError as e:  # 4xx — запрос неверный, повторять бессмысленно
                raise OverpassError(f"Overpass отклонил запрос: {e}", "down") from e
    kind = "limit" if "limit" in kinds else "heavy" if "heavy" in kinds else "down"
    raise OverpassError(f"Overpass не ответил ({last})", kind)


# ---------- плитки ----------
def _cover(lat, lon, radius_m, cell_m):
    """Квадраты (south, west, north, east), покрывающие круг."""
    dlat = cell_m / 111320
    dlon = cell_m / (111320 * max(math.cos(math.radians(lat)), 0.05))
    n = int(math.ceil(radius_m / cell_m))
    cells = []
    for i in range(-n, n):
        for j in range(-n, n):
            s, w = lat + i * dlat, lon + j * dlon
            cl, co = s + dlat / 2, w + dlon / 2
            if _hav(lat, lon, cl, co) <= radius_m + cell_m * 0.75:
                cells.append((s, w, s + dlat, w + dlon))
    cells.sort(key=lambda c: _hav(lat, lon, (c[0] + c[2]) / 2, (c[1] + c[3]) / 2))  # ближние к точке — первыми
    return cells


def _split(c):
    s, w, n, e = c
    ms, mw = (s + n) / 2, (w + e) / 2
    return [(s, w, ms, mw), (s, mw, ms, e), (ms, w, n, mw), (ms, mw, n, e)]


def _size_m(c):
    return _hav(c[0], c[1], c[2], c[1])


def _hav(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371000 * 2 * math.asin(math.sqrt(a))


def bbox_clause(c):
    return f"({c[0]:.6f},{c[1]:.6f},{c[2]:.6f},{c[3]:.6f})"


def _center(el):
    lat = el.get("lat") or (el.get("center") or {}).get("lat")
    lon = el.get("lon") or (el.get("center") or {}).get("lon")
    return (lat, lon) if lat is not None and lon is not None else None


def fetch_area(make_query, lat, lon, radius_m, url, say=None, cap=None, cell_m=5000, delay=1.0, min_cell_m=1000,
               cancel=None, budget_s=240, whole=True):
    """make_query(area, timeout) -> текст запроса; area=None — круг `around`, иначе строка с рамкой `(s,w,n,e)`.
    Возвращает (объекты, упёрлись_ли_в_лимит, число_не_просмотренных_участков).
    budget_s — сколько секунд тратить на нарезку: по истечении возвращаем то, что успели (ближние к точке участки идут первыми).
    whole=False — сразу резать на плитки, не пробуя заведомо тяжёлый запрос на всю область."""
    say = say or (lambda m: None)
    t0 = time.time()
    first_err, quick = None, False
    if whole:  # один запрос на всю область — если сервер справляется; для огромных областей это заведомо тяжело
        try:
            els = fetch(make_query(None, 90), url, attempts=1, use_mirrors=False, cancel=cancel)
            return els, bool(cap and len(els) >= cap), 0
        except Cancelled:
            raise
        except OverpassError as e:
            quick = time.time() - t0 < 20
            log.warning("целиком не получилось (%s, %s, %.0f с)", e, e.kind, time.time() - t0)
            first_err = e
    else:
        first_err = OverpassError("большая область — сразу плитками", "heavy")
        log.info("область %.0f км: пропускаю общий запрос, сразу плитки", radius_m / 1000.0)
    if first_err is None:
        return [], False, 0
    if quick and first_err.kind != "heavy":  # быстрый отказ = сервер занят/недоступен: пробуем запасные
        say("Основной сервер Overpass не отвечает — пробую запасные…")
        try:
            els = fetch(make_query(None, 90), url, attempts=2, cancel=cancel)
            return els, bool(cap and len(els) >= cap), 0
        except Cancelled:
            raise
        except OverpassError as e:
            log.warning("запасные серверы тоже не ответили: %s", e)
            if radius_m <= 3000:
                raise
    elif radius_m <= 3000:
        raise first_err

    queue = _cover(lat, lon, radius_m, cell_m)
    seen, capped, skipped, done, fails, waits = {}, False, 0, 0, 0, {}
    last_err, t_tiles = first_err, time.time()
    while queue:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if done and time.time() - t_tiles > budget_s:  # время вышло: отдаём то, что успели (но хоть что-то уже есть)
            skipped += len(queue)
            log.warning("время на нарезку вышло (%d с): не просмотрено участков %d", budget_s, len(queue))
            queue.clear()
            break
        cell = queue.pop(0)
        left = max(0, int(budget_s - (time.time() - t_tiles)))
        say(f"Сервер не тянет всю область — беру по частям: получено {done}, осталось {len(queue) + 1} "
            f"(не дольше {left // 60} мин {left % 60} с). Можно нажать «Отмена».")
        small = _size_m(cell) <= 2 * min_cell_m
        try:
            # плитка должна отвечать быстро: не успел за 30 с — сразу делим, а не ждём минуты
            els = fetch(make_query(bbox_clause(cell), 30), mirrors(url)[0], attempts=2 if small else 1, timeout=40,
                        use_mirrors=small, cancel=cancel)
        except Cancelled:
            raise
        except OverpassError as e:
            last_err = e
            if e.kind == "limit" and waits.get(cell, 0) < 4:  # нет свободных слотов — не делить, а подождать
                waits[cell] = waits.get(cell, 0) + 1
                say(f"Сервер занят (нет свободных слотов) — жду 20 с и повторяю… (осталось {len(queue) + 1})")
                _sleep(20, cancel)
                queue.insert(0, cell)
                continue
            fails += 1
            if not done and fails >= 6:  # ни одна плитка не прошла — сервера не отвечают, дальше бессмысленно
                raise OverpassError(f"серверы Overpass не отвечают ({e})", e.kind) from e
            if e.kind == "heavy" and _size_m(cell) / 2 >= min_cell_m:
                queue = _split(cell) + queue  # плитка тяжёлая — режем на 4 меньших
                log.info("плитка тяжёлая (%s) — делю на 4", e)
            else:
                skipped += 1
                log.warning("плитку пропускаю: %s", e)
            continue
        done += 1  # успех, даже если домов в плитке нет — это тоже ответ
        capped = capped or bool(cap and len(els) >= cap)
        for el in els:
            c = _center(el)
            # объекты с геометрией (вода, реки, берег) не отбрасываем по центру: у way/relation его может не быть,
            # а нужный участок вполне попадает в область
            if c and _hav(lat, lon, c[0], c[1]) > radius_m and not (el.get("geometry") or el.get("members")):
                continue
            seen[(el.get("type"), el.get("id"))] = el
        _sleep(delay, cancel)
    if not done:
        raise OverpassError(f"не удалось получить данные ни с одного сервера Overpass ({last_err})", last_err.kind)
    log.info("плитками получено объектов: %d, плиток: %d, не просмотрено: %d", len(seen), done, skipped)
    return list(seen.values()), capped, skipped
