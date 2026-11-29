"""Атлас рельефа: в каких странах, областях и городах бывает такая местность, как на фото.

Идея: рельеф города (равнина / холмы / горы) считается по карте высот (Open-Meteo, окно ±10 км) и запоминается на диске,
поэтому каждый город проверяется по сети только один раз. Регион или страна оцениваются по нескольким самым крупным
городам: доля городов каждого класса → оценка «насколько регион подходит под рельеф на фото».

Работает только когда нейросеть УВЕРЕНА (terrain.verdict()['sure']). Неуверенный ответ фильтром не становится.
Нет сети — города без кэша остаются «не проверено» и регион НЕ отбрасывается: отсутствие данных не довод против.

Что честно знать: города стоят в низинах, поэтому горные регионы по ним выглядят мягче, чем есть. Соседние классы
засчитываются частично (terrain._M): «горы» на фото не отбрасывают область, где все города — на холмах.
"""
import json
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from . import logbus, terrain
from .paths import CACHE_DIR
from .regions import names as region_names

log = logbus.get("relief_atlas")

CACHE_FILE = CACHE_DIR / "relief_cities.json"
KEEP = 0.30            # мягкий режим: регион остаётся, если оценка подходящести не ниже
KEEP_STRICT = 0.50     # строгий режим (человек сам назвал местность): остаются регионы, где преобладает именно она
# Строгая матрица: соседние классы почти не засчитываются. В мягкой (terrain._M) холмы дают горам 0,6, поэтому при
# выборе «Горы» оставались холмистые регионы, а при «Равнина» — горные.
_M_STRICT = {("flat", "flat"): 1.0, ("flat", "hilly"): 0.30, ("flat", "mountains"): 0.05,
             ("hilly", "hilly"): 1.0, ("hilly", "flat"): 0.35, ("hilly", "mountains"): 0.40,
             ("mountains", "mountains"): 1.0, ("mountains", "hilly"): 0.40, ("mountains", "flat"): 0.05}
SHORT = {"flat": "равнина", "hilly": "холмы", "mountains": "горы"}
CHUNK = 40             # городов за один обход сети (3×3 точек на город)
PER_REGION = 6         # сколько самых людных городов описывают область
PER_COUNTRY = 8        # … и страну (по одному из разных областей, потом остальные)
PER_WORLD = 4          # когда ограничений нет и стран очень много

_lock = threading.Lock()
_cache = {}
_loaded = False


# ------------------------------------------------------------------ кэш ----
def _key(c) -> str:
    return f"{c['lat']:.2f},{c['lon']:.2f}"


def _load():
    global _loaded
    with _lock:
        if _loaded:
            return
        try:
            _cache.update(json.loads(CACHE_FILE.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        _loaded = True


def _save():
    with _lock:
        try:
            CACHE_FILE.write_text(json.dumps(_cache, ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            log.warning("кэш рельефа не записан: %s", e)


def cached(c):
    _load()
    return _cache.get(_key(c))


def classify_cities(cities, cancel=None, progress=None):
    """Дописывает кэш рельефом городов. Возвращает (сколько новых определено, текст ошибки или '').

    Ошибка сети не бросается: уже полученное сохраняется, остальные города остаются без данных."""
    _load()
    todo, seen = [], set()
    for c in cities:
        k = _key(c)
        if k not in _cache and k not in seen:
            seen.add(k)
            todo.append(c)
    done, err = 0, ""
    for i in range(0, len(todo), CHUNK):
        if cancel is not None and cancel.is_set():
            _save()
            raise terrain.Cancelled()
        part = todo[i:i + CHUNK]
        if progress:
            progress(f"Определяю рельеф городов: {i}/{len(todo)}…", i / max(1, len(todo)))
        try:
            profs = terrain.profile_cities(part, step_km=10.0, n=1)
        except Exception as e:  # noqa: BLE001
            err = f"{e.__class__.__name__}: нет сети или сервер высот отказал"
            log.warning("карта высот недоступна: %s", e)
            break
        for c, pr in zip(part, profs, strict=False):
            if pr is not None:
                _cache[_key(c)] = {"rng": pr["rng"], "class": pr["class"]}
                done += 1
        _save()
    return done, err


def uncached_count(cities) -> int:
    _load()
    return len({_key(c) for c in cities if _key(c) not in _cache})


# ------------------------------------------------- отбор городов региона ----
_tzc = {}


def tz_offset_min(c, when):
    """Смещение UTC города на дату в минутах (None — пояс неизвестен)."""
    tz = c.get("tz")
    if not tz:
        return None
    k = (tz, when.date())
    if k not in _tzc:
        try:
            off = ZoneInfo(tz).utcoffset(datetime.combine(when.date(), datetime.min.time().replace(hour=12)))
            _tzc[k] = int(off.total_seconds() // 60) if off else 0
        except Exception:  # noqa: BLE001
            _tzc[k] = None
    return _tzc[k]


def _pick(cities, n, spread=False):
    """n самых крупных городов; spread — сначала по одному из каждой области (страна не описывается одной столицей)."""
    cities = sorted(cities, key=lambda c: -c["pop"])
    if not spread:
        return cities[:n]
    out, used = [], set()
    for c in cities:
        if c.get("admin1") not in used:
            used.add(c.get("admin1"))
            out.append(c)
        if len(out) >= n:
            return out
    for c in cities:
        if c not in out:
            out.append(c)
        if len(out) >= n:
            break
    return out


def _passes(c, ok, tz_min, when):
    if ok is not None and not ok(c):
        return False
    if tz_min is not None and tz_offset_min(c, when) != tz_min:
        return False
    return True


def _shares(cities):
    """{'flat': доля, 'hilly': …, 'mountains': …, 'n': сколько городов с данными} или None, если данных нет."""
    cls = [cached(c)["class"] for c in cities if cached(c)]
    if not cls:
        return None
    sh = {k: cls.count(k) / len(cls) for k in ("flat", "hilly", "mountains")}
    sh["n"] = len(cls)
    return sh


def score(target: str, shares, strict: bool = False) -> float | None:
    """0..1: насколько регион подходит под рельеф на фото (None — данных нет). strict — строгая матрица."""
    if not shares:
        return None
    m = _M_STRICT if strict else terrain._M
    return sum(shares[c] * m[(target, c)] for c in ("flat", "hilly", "mountains"))


def _dominant(sh) -> str:
    k = max(("flat", "hilly", "mountains"), key=lambda c: sh[c])
    return f"{SHORT[k]} {round(sh[k] * sh['n'])} из {sh['n']}"


def _row(name, iso, admin1, cities, target):
    sh = _shares(cities)
    sc = score(target, sh)
    big = cities[0] if cities else None
    return {
        "name": name, "iso": iso, "admin1": admin1, "score": sc, "shares": sh,
        "cities": [{"name": c["name"], "class": (cached(c) or {}).get("class"), "rng": (cached(c) or {}).get("rng"),
                    "lat": c["lat"], "lon": c["lon"]} for c in cities],
        "lat": big["lat"] if big else None, "lon": big["lon"] if big else None,
        "pop": big["pop"] if big else 0,
    }


# ----------------------------------------------- список для блока Terrain ----
def where(gaz, target: str, *, isos=None, ok=None, tz_min=None, when=None, by_admin1=False, per_group=None,
          cancel=None, progress=None):
    """Страны (или области одной страны) с подходящим рельефом.

    isos — только эти страны; ok — фильтр города (области, круг на карте); tz_min — только города с этим смещением
    UTC в минутах; by_admin1 — разбить страну на области. Возвращает (строки по убыванию оценки, текст ошибки сети).
    Города для описания берутся уже после фильтров, поэтому лишнего по сети не качается."""
    when = when or datetime.now()
    pool = {iso: lst for iso, lst in gaz.cities.items() if not isos or iso in isos}
    if per_group is None:
        per_group = PER_REGION if (isos or ok or tz_min is not None) else PER_WORLD
    groups = {}                      # ключ → (название, iso, admin1, города)
    for iso, lst in pool.items():
        good = [c for c in lst if _passes(c, ok, tz_min, when)]
        if not good:
            continue
        if by_admin1:
            nm = region_names(gaz, iso)
            by = {}
            for c in good:
                by.setdefault(c.get("admin1") or "", []).append(c)
            for code, cs in by.items():
                groups[(iso, code)] = (nm.get(code, code or "?"), iso, code, _pick(cs, per_group))
        else:
            n = PER_COUNTRY if (isos or ok or tz_min is not None) else per_group
            groups[(iso, "")] = (gaz.countries.get(iso, iso), iso, "", _pick(good, n, spread=True))
    cities = [c for g in groups.values() for c in g[3]]
    log.info("где такой рельеф: %s, групп %d, городов %d (без кэша %d)", target, len(groups), len(cities),
             uncached_count(cities))
    _done, err = classify_cities(cities, cancel, progress)
    rows = [_row(*g, target) for g in groups.values()]
    rows.sort(key=lambda r: (-(r["score"] if r["score"] is not None else -1.0), -r["pop"]))
    return rows, err


# ------------------------------------------ фильтр регионов поиска по солнцу ----
def filter_sun_regions(res, gaz, verdict: dict, when=None, cancel=None, progress=None, strict: bool = False):
    """Убирает из результата find_by_sun_shape регионы с неподходящим рельефом.

    Возвращает (регионы, сколько убрано, пояснение). Неуверенный ответ нейросети — регионы возвращаются как есть.
    strict — строгий режим: порог KEEP_STRICT и строгая матрица, соседние классы почти не засчитываются.
    Каждому региону дописывается r['terrain'] = {'score', 'shares'} (или None, если данных нет). Регион без данных
    не отбрасывается."""
    if not verdict or not verdict.get("sure"):
        return res, 0, "Местность не учитывалась: нейросеть не уверена в рельефе на фото."
    target = verdict["class"]
    when = when or datetime.now()
    groups = []
    for r in res:
        iso, adm = r.get("iso") or "", r.get("admin1") or ""
        lst = gaz.cities.get(iso, [])
        if iso == "RU" and adm:
            cs = _pick([c for c in lst if c.get("admin1") == adm], PER_REGION)
        else:
            cs = _pick(lst, PER_COUNTRY, spread=True)
        groups.append((r, cs))
    allc = [c for _r, cs in groups for c in cs]
    miss = uncached_count(allc)
    if progress and miss:
        progress(f"Рельеф: {miss} городов без данных, определяю по карте высот…", 0.0)
    _done, err = classify_cities(allc, cancel, progress)
    kept, dropped, dropped_names = [], 0, []
    thr = KEEP_STRICT if strict else KEEP
    for r, cs in groups:
        sh = _shares(cs)
        sc = score(target, sh, strict)
        r["terrain"] = None if sc is None else {"score": round(sc, 2), "shares": sh, "target": target, "strict": strict}
        if sc is not None and sc < thr:
            dropped += 1
            dropped_names.append(f"{r.get('region') or r.get('iso') or '?'} ({_dominant(sh)})")
            continue
        kept.append(r)
    note = f"Местность ({terrain.RU[target]}, {'строго' if strict else 'мягко'}): убрано регионов — {dropped}."
    if dropped_names:
        note += " Убраны: " + "; ".join(dropped_names[:8]) + ("…" if len(dropped_names) > 8 else "") + "."
    unknown = sum(1 for r in kept if r["terrain"] is None)
    if unknown:
        note += f" У {unknown} рельеф не проверен (нет данных{', ' + err if err else ''}) — они оставлены."
    return kept, dropped, note


def region_label(r) -> str:
    """Короткая подпись рельефа региона для карточки: «равнина 5 из 6 городов»."""
    t = (r or {}).get("terrain")
    if not t:
        return "рельеф не проверен"
    sh = t["shares"]
    tg = t.get("target")
    if tg:                                       # показываем, насколько регион подходит под ВЫБРАННУЮ местность
        parts = ", ".join(f"{SHORT[c]} {round(sh[c] * sh['n'])}" for c in ("mountains", "hilly", "flat"))
        return f"под «{SHORT[tg]}» подходит на {t['score'] * 100:.0f}% (города: {parts}, всего {sh['n']})"
    k = max(("flat", "hilly", "mountains"), key=lambda c: sh[c])
    return f"{terrain.RU[k]}: {round(sh[k] * sh['n'])} из {sh['n']} городов"
