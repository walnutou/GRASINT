"""Конвейер: шаг 0 (ExifTool) → OCR → шаг 1 (GeoCLIP) → поиск надписей в OSM.
Шаги 2 (карта) и 3 (SunCalc) делает человек в интерфейсе — состояние в том же словаре.
"""
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from . import exif, gps_check, history, logbus, netcfg, ocr, osm, tzfilter

log = logbus.get("pipeline")

STEP_TITLES = [
    "ExifTool — метаданные",
    "GeoCLIP — гипотеза",
    "Карта — конкретная улица",
    "SunCalc — проверка физикой",
]
DEFAULT_HINTS = {"side": "any", "script": "auto", "country": None}


def pct(p: float) -> str:
    return "<1%" if p * 100 < 1 else f"{p * 100:.0f}%"


def _in_russia(lat: float, lon: float) -> bool:
    """Приблизительная проверка: попадает ли точка в границы РФ."""
    return 41.0 <= lat <= 82.0 and 19.0 <= lon <= 180.0


def new_state(path, pre=None, name=None) -> dict:
    """path=None — «место без фото»: человек сам выбрал страну и город, анализа фото нет (file пустой)."""
    path = Path(path) if path else None
    return {
        "pre": dict(pre or {}),
        "id": history.new_id(path or "place"), "created": datetime.now().isoformat(timespec="seconds"),
        "file": str(path) if path else "", "name": name or (path.name if path else "Место без фото"), "exif": None, "clip": None, "point": None,
        "rejected": [], "sun": None, "ocr": None, "hints": dict(DEFAULT_HINTS), "hints_applied": None,
        "address": None, "mapillary": None, "gps_check": None, "city": None,
        "web_search": None,
        "steps": [{"status": "pending", "text": ""} for _ in STEP_TITLES],
    }


def make_point(lat, lon, label, source, hyp=None) -> dict:
    return {"lat": round(float(lat), 6), "lon": round(float(lon), 6), "label": label, "source": source, "hyp": hyp}


def clip_place(state):
    """(номер, место) города нейросети: выбранная гипотеза, иначе лучшая не отклонённая."""
    state = state or {}
    places = (state.get("clip") or {}).get("places") or []
    hyp = (state.get("point") or {}).get("hyp")
    if isinstance(hyp, int) and 0 <= hyp < len(places):
        return hyp, places[hyp]
    if places:
        rejected = set(state.get("rejected") or [])
        i = next((i for i in range(len(places)) if i not in rejected), 0)
        return i, places[i]
    return None, None


def city_info(state) -> tuple:
    """Город, который показывается рядом с радиусом: (текст, источник)."""
    manual = ((state or {}).get("city") or "").strip()
    if manual:
        return manual, "manual"
    _, p = clip_place(state)
    if p:
        label = p.get("city") or f"{p['lat']:.4f}, {p['lon']:.4f}"
        return label, "clip"
    return "", "none"


def set_step(state: dict, i: int, status: str, text: str = "", emit=None):
    state["steps"][i] = {"status": status, "text": text}
    log.info("шаг %d [%s] %s: %s", i, STEP_TITLES[i], status, text)
    if emit:
        emit("state")


# ---------- этапы ----------
def _stage_exif(state, cfg, emit):
    set_step(state, 0, "running", "Читаю метаданные…", emit)
    res = exif.read(state["file"], cfg.get("exiftool_path", ""))
    state["exif"] = asdict(res)
    history.save(state)
    return res


def _stage_ocr(state, cfg, emit=None, touch_step=True):
    if touch_step:
        set_step(state, 1, "running", "Читаю надписи на фото…", emit)
    try:
        state["ocr"] = ocr.read_text(state["file"], cfg.get("ocr_langs", "en,ru"), cfg.get("ocr_backend", "auto"))
    except ocr.OCRUnavailable as e:
        log.info("OCR пропущен: %s", e)
        state["ocr"] = {"error": str(e), "items": [], "tokens": [], "hits": [], "script": None}
    except Exception as e:  # noqa: BLE001
        log.exception("OCR завершился ошибкой")
        state["ocr"] = {"error": str(e), "items": [], "tokens": [], "hits": [], "script": None}
    history.save(state)


CITY_RADIUS_KM = 60          # если задан город: гипотезы ищутся только вокруг него


def _restriction(state, locator):
    """Что человек указал заранее: страна, области РФ, круг на карте, город → ограничение для GeoCLIP или None.
    Раньше эти поля сохранялись, но на выбор гипотез не влияли."""
    from . import geocode, regions

    pre, hints = state.get("pre") or {}, state.get("hints") or {}
    gaz = getattr(locator, "gaz", None)
    iso = hints.get("country") or pre.get("country") or None
    codes = list(pre.get("regions") or [])
    # Вид растения: его ареал сужает поиск до регионов РФ, даже если области не отмечены вручную.
    if not codes and str(pre.get("plant") or "").strip():
        try:
            from . import vegetation
            codes = sorted(vegetation.region_codes(str(pre["plant"]).strip()))
            if codes:
                log.info("ареал растения %s: регионов %d", pre["plant"], len(codes))
        except Exception as e:  # noqa: BLE001
            log.warning("ареал растения не применён: %s", e)
    area = pre.get("area")
    city_txt = str(state.get("city") or pre.get("city") or "").strip()
    if not (iso or codes or area or city_txt) or gaz is None:
        return None
    rs, label, center = {"iso": iso, "regions": codes or None, "area": area}, [], None
    if codes:
        riso = regions.region_iso(pre)
        rs["iso"] = riso
        nm = regions.names(gaz, riso)
        label.append("; ".join(nm.get(c, c) for c in codes[:3]) + (" и др." if len(codes) > 3 else ""))
        ru = [c for c in gaz.cities.get(riso, []) if c.get("admin1") in codes]
        if ru:
            center = (ru[0]["lat"], ru[0]["lon"])
    elif iso:
        label.append(gaz.countries.get(iso, iso))
    if area:
        label.append(f"круг {area['km']:.0f} км")
        center = (area["lat"], area["lon"])
    if city_txt:
        query = f"{city_txt}, {gaz.countries.get(iso, '')}" if iso and "," not in city_txt else city_txt
        try:
            res = geocode.find_city(query, gaz)
        except Exception as e:  # noqa: BLE001
            res = None
            log.warning("город «%s» не найден: %s", city_txt, e)
        if res:
            rs["city"] = {"lat": res["lat"], "lon": res["lon"], "km": CITY_RADIUS_KM}
            label.append(f"{city_txt} ±{CITY_RADIUS_KM} км")
            center = (res["lat"], res["lon"])
        else:
            label.append(f"город «{city_txt}» не найден — не учтён")
    if not (rs["iso"] or rs["regions"] or rs["area"] or rs.get("city")):
        return None
    rs["center"] = center
    rs["label"] = "поиск только: " + ", ".join(label)
    log.info("ограничение поиска гипотез: %s", rs["label"])
    return rs


def _stage_clip(state, cfg, get_locator, emit) -> bool:
    """Шаг 1: GeoCLIP — координаты по фото. Возвращает True, если гипотеза получена."""
    path = Path(state["file"])
    set_step(state, 1, "running", "Анализирую снимок (GeoCLIP)…", emit)

    try:
        locator = get_locator()
        out = locator.predict(path, top_k=cfg.get("clip_top_k", 10), pre=state.get("pre"),
                              restrict=_restriction(state, locator))
    except ImportError as e:
        log.exception("GeoCLIP не установлен")
        set_step(state, 1, "fail", f"Нет geoclip: pip install geoclip ({e.name})", emit)
        history.save(state)
        return False
    except Exception as e:  # noqa: BLE001
        log.exception("GeoCLIP завершился ошибкой")
        set_step(state, 1, "fail", f"Ошибка GeoCLIP: {e}", emit)
        history.save(state)
        return False

    # Подсказки из переписки: пояс, температура, погода на дату.
    # Сопоставляем гипотезы с ближайшими городами и отбрасываем не подходящие по климату.
    try:
        from . import convo
        pre = state.get("pre") or {}
        flt = convo.build(pre)
        gaz = getattr(locator, "gaz", None)
        if flt is not None and gaz is not None and out.get("places"):
            pairs = []
            for p in out["places"]:
                c = gaz.nearest(p["lat"], p["lon"])
                if c:
                    pairs.append((p, c))
            if pairs:
                flt.prefetch([c for _p, c in pairs])
                kept = [p for p, c in pairs if flt(c)]
                if kept:
                    out["places"] = kept
                    log.info("переписка: оставлено %d гипотез из %d", len(kept), len(pairs))
                else:
                    log.info("переписка: ни одна гипотеза не прошла фильтр — оставляю все")
    except Exception as e:  # noqa: BLE001
        log.warning("фильтр переписки не применён: %s", e)

    # Приоритет РФ: если включено — оставляем только координаты в границах России
    if cfg.get("prefer_russia", True):
        places = out.get("places") or []
        cands = out.get("candidates") or []
        ru_places = [p for p in places if _in_russia(p["lat"], p["lon"])]
        if ru_places:
            out["places"] = ru_places
            kept_keys = {(round(p["lat"], 4), round(p["lon"], 4)) for p in ru_places}
            out["candidates"] = [p for p in cands
                                 if (round(p["lat"], 4), round(p["lon"], 4)) in kept_keys] + \
                                [p for p in cands if _in_russia(p["lat"], p["lon"])
                                 and (round(p["lat"], 4), round(p["lon"], 4)) not in kept_keys]
            log.info("приоритет РФ: оставлено %d гипотез из %d", len(ru_places), len(places))
        else:
            log.warning("приоритет РФ включён, но ни одна гипотеза не попала в границы — показываю все")

    # Часовой пояс из EXIF: мягкий вес или строгий фильтр городов
    if cfg.get("tz_card", True):
        try:
            mode = (state.get("pre") or {}).get("tz_mode", "soft")
            weight, filt, info = tzfilter.make(state.get("exif") or {}, mode)
            if info and out.get("places"):
                places = out["places"]
                if filt:
                    kept = [p for p in places if filt(p)]
                    if kept:
                        out["places"] = kept
                    else:
                        log.info("пояс: ни один город не совпал — оставляю все")
                elif weight:
                    for p in out["places"]:
                        try:
                            p["p"] = float(p.get("p") or 0) * float(weight(p))
                        except Exception:  # noqa: BLE001
                            pass
                    out["places"].sort(key=lambda p: -float(p.get("p") or 0))
                out["tz_info"] = info
        except Exception:  # noqa: BLE001
            log.exception("пояс из метаданных")

    # Рельеф через CLIP: включается, только если у локатора есть рабочий энкодер
    can_clip = False
    if getattr(locator, "has_text", True):  # у GeoCLIP нет текстового энкодера — рельеф по подписям невозможен
        try:
            import numpy as _np
            probe = locator.image_embedding(state["file"])
            can_clip = probe is not None and _np.asarray(probe).size > 8 and float(_np.abs(probe).sum()) > 1e-6
        except Exception:  # noqa: BLE001
            can_clip = False

    if can_clip:
        try:
            from . import terrain as _tr
            out = _tr.apply(locator, path, out, cfg)
        except Exception:
            log.exception("рельеф: ошибка")
            out["terrain"], out["terrain_note"] = None, "Рельеф не удалось посчитать"
    else:
        out["terrain"] = None
        out["terrain_note"] = "Рельеф недоступен: у текущей модели нет CLIP-энкодера"

    state["clip"] = out
    state["rejected"], state["sun"] = [], None
    top = out["places"][0] if out.get("places") else None
    if top:
        label = top.get("city") or f"{top['lat']:.4f}, {top['lon']:.4f}"
        if top.get("region") and top["region"] != top.get("city"):
            label = f"{label} ({top['region']})"
        state["point"] = make_point(top["lat"], top["lon"], label, "geoclip", hyp=0)
        set_step(state, 1, "ok", f"{label}  ·  {pct(top['p'])}  ·  {out.get('seconds', 0)} с"
                 + (f"  ·  {out['restricted']}" if out.get("restricted") else ""), emit)
        set_step(state, 2, "action", "Координаты найдены. Проверьте улицу и точку, затем — солнце.", emit)
        set_step(state, 3, "pending", "")
    else:
        set_step(state, 1, "warn", "GeoCLIP не дал гипотез", emit)
    history.save(state)
    return bool(top)


def _stage_text(state, cfg, emit=None):
    """Ищет надписи с фото среди названий в OSM вокруг текущей точки."""
    o, pt = state.get("ocr") or {}, state.get("point")
    tokens = o.get("tokens") or []
    if not tokens or not pt:
        return
    set_step(state, 2, "running", f"Ищу надписи с фото в OSM: {len(tokens)}…", emit)
    hits = osm.search_text(tokens, pt["lat"], pt["lon"], radius=cfg.get("text_radius", 5000),
                           url=cfg.get("overpass_url", "https://overpass-api.de/api/interpreter"),
                           on_progress=lambda m: set_step(state, 2, "running", m, emit))
    o["hits"] = hits
    if hits:
        set_step(state, 2, "action", f"Надписи с фото найдены в OSM: {len(hits)} совпадений — смотрите «Street»", emit)
    else:
        set_step(state, 2, "action", "Точка найдена. Проверьте улицу на «Street».", emit)
    history.save(state)


# ---------- сценарии ----------
def _stage_gps(state, cfg, get_locator, gaz_fn, emit):
    """Проверка GPS из метаданных: пояс, время спутников, солнце, следы правки."""
    g = state["exif"]["gps"]
    if not cfg.get("gps_check", True):
        set_step(state, 3, "skipped", "проверка GPS выключена в настройках", emit)
        for i in (1, 2):
            set_step(state, i, "skipped", "не нужен — GPS уже есть")
        return
    set_step(state, 3, "running", "Проверяю GPS: пояс, время, солнце, следы правки…", emit)
    try:
        gaz = gaz_fn() if gaz_fn else None
    except Exception:  # noqa: BLE001
        log.exception("справочник городов не загрузился — проверка GPS без часовых поясов")
        gaz = None
    try:
        res = gps_check.check(state["exif"], gaz, state["file"])
    except Exception:  # noqa: BLE001
        log.exception("проверка GPS завершилась ошибкой")
        set_step(state, 3, "warn", "проверка GPS не удалась, см. «Logs»", emit)
        return
    state["gps_check"] = res

    use_clip = cfg.get("gps_verify_clip", True) and not cfg.get("skip_extras") \
        and netcfg.local_model_ready(netcfg.model_dir(cfg))
    if use_clip:
        had = state.get("clip")
        if _stage_clip(state, cfg, get_locator, emit) and state.get("clip"):
            res = gps_check.merge(res, gps_check.clip_item(g, state["clip"], gaz))
            state["gps_check"] = res
            if res["status"] == "ok":
                state["clip"] = had
        state["hints_applied"] = None

    st = res["status"]
    text = res["headline"]
    bad = [i["text"] for i in res["items"] if i["status"] in ("warn", "fail")]
    if bad:
        text += " — " + bad[0]
    if st == "ok":
        set_step(state, 2, "skipped", "не нужен — GPS подтверждён проверками")
        set_step(state, 3, "ok", text + ". Хотите перепроверить по тени — вкладка «Sun & Shadow».", emit)
    else:
        extras = cfg.get("ocr_enabled", True) and not cfg.get("skip_extras")
        if extras:
            _stage_ocr(state, cfg, emit, touch_step=False)
        set_step(state, 2, "action", "GPS не подтверждён. Смотрите гипотезы ниже или «Description»", emit)
        set_step(state, 3, "fail" if st == "fail" else "warn", text, emit)
    history.save(state)


def run_auto(state: dict, cfg: dict, get_locator, emit, gaz_fn=None):
    """get_locator() -> GeoCLIP; gaz_fn() -> справочник; emit('state') просит интерфейс перерисоваться."""
    log.info("=== анализ файла %s ===", state["name"])
    res = _stage_exif(state, cfg, emit)
    if res.gps:
        g = res.gps
        state["point"] = make_point(g["lat"], g["lon"], "GPS из метаданных", "exif")
        set_step(state, 0, "ok", f"GPS найден: {g['lat']:.6f}, {g['lon']:.6f}", emit)
        _stage_gps(state, cfg, get_locator, gaz_fn, emit)
        history.save(state)
        emit("state")
        return
    if not res.ok:
        set_step(state, 0, "fail", res.error or "не удалось прочитать метаданные", emit)
    else:
        extra = f" · есть подсказки о месте: {len(res.place_tags)}" if res.place_tags else ""
        set_step(state, 0, "warn", "GPS не найден" + extra, emit)

    extras = cfg.get("ocr_enabled", True) and not cfg.get("skip_extras")
    if extras:
        _stage_ocr(state, cfg, emit)
    if _stage_clip(state, cfg, get_locator, emit) and extras and cfg.get("auto_overpass", True):
        _stage_text(state, cfg, emit)
    history.save(state)
    emit("state")
    log.info("=== автоматическая часть завершена ===")


def rerun_clip(state: dict, cfg: dict, get_locator, emit):
    """Пересчёт шага 1 (например, после смены настроек)."""
    log.info("=== пересчёт гипотез ===")
    if _stage_clip(state, cfg, get_locator, emit) and cfg.get("auto_overpass", True) and not cfg.get("skip_extras"):
        _stage_text(state, cfg, emit)
    history.save(state)
    emit("state")


def run_ocr_manual(state: dict, cfg: dict, emit):
    """Ручной запуск OCR и поиск надписей в OSM."""
    _stage_ocr(state, cfg, emit, touch_step=False)
    emit("state")
    if (state.get("ocr") or {}).get("tokens") and state.get("point"):
        _stage_text(state, cfg, emit)
    history.save(state)
    emit("state")