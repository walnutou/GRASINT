"""Автоматический режим: переписка → EXIF → SunCalc → погода/местность/дороги
→ GeoCLIP/OCR → переписка как фильтр → точное солнце → 1–2 области.

Все шаги необязательные: если данных нет, пайплайн продолжает работу и
пишет, что было пропущено.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import conversation, geocode, sun_scan, video
from .logbus import get as _log

log = _log("auto")


@dataclass
class AutoOptions:
    country: str = ""
    region: str = ""
    city: str = ""
    tz: str = ""                 # "+3" или "+03:00"
    date_s: str = ""             # YYYY-MM-DD
    time_s: str = ""             # HH:MM
    conversation: str = ""
    media_dir: str = ""
    photos: list = field(default_factory=list)
    pole: dict | None = None      # base/top/shadow/shadow_ratio/camera_heading
    shadow_bearing: float | None = None
    shadow_ratio: float | None = None
    sun_overhead: bool = False
    no_shadow: bool = False
    country_iso: str = ""
    region_code: str = ""
    deep: bool = True            # Mapillary + камеры + Google Lens/веб-поиск
    deep_web: bool = True        # открывать браузер и искать похожие фото
    plants: bool = False         # определять растения (PlantNet, долго)


def _say(progress, msg, frac=None):
    if progress:
        try:
            progress(msg, frac)
        except Exception:  # noqa: BLE001
            pass


def _parse_offset(text) -> float | None:
    s = str(text or "").strip().replace(",", ".")
    if not s:
        return None
    m = re.fullmatch(r"([+-]?)(\d{1,2})(?::(\d{2}))?", s)
    if not m:
        return None
    sign = -1 if m.group(1) == "-" else 1
    return sign * (int(m.group(2)) + (int(m.group(3) or 0) / 60.0))


def _taken(state) -> tuple[str, str, float | None]:
    ex = (state or {}).get("exif") or {}
    t = ex.get("taken") or {}
    local = str(t.get("local") or "").strip()
    date_s = time_s = ""
    m = re.search(r"(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2})", local)
    if m:
        date_s, time_s = f"{m.group(1)}-{m.group(2)}-{m.group(3)}", f"{m.group(4)}:{m.group(5)}"
    offset = _parse_offset(t.get("offset"))
    return date_s, time_s, offset


def _minutes(hhmm: str) -> int | None:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(hhmm or "").strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _time_conflicts(sources: list[dict]) -> list[str]:
    """Расхождения между источниками даты/времени: EXIF, переписка, контейнер видео."""
    out = []
    dated = [s for s in sources if s.get("date") or s.get("time")]
    for i, a in enumerate(dated):
        for b in dated[i + 1:]:
            if a.get("date") and b.get("date") and a["date"] != b["date"]:
                out.append(f"{a['source']}: {a['date']} ≠ {b['source']}: {b['date']}")
                continue
            ma, mb = _minutes(a.get("time")), _minutes(b.get("time"))
            if ma is not None and mb is not None:
                diff = abs(ma - mb)
                diff = min(diff, 1440 - diff)
                if diff > 60:
                    out.append(f"{a['source']} {a['time']} ≠ {b['source']} {b['time']} "
                               f"(разница {diff // 60} ч {diff % 60:02d} мин)")
    return out


def _tz_offset(name: str, date_s: str) -> float | None:
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        dt = datetime.fromisoformat((date_s or datetime.now().date().isoformat()) + "T12:00")
        off = dt.replace(tzinfo=ZoneInfo(name)).utcoffset()
        return off.total_seconds() / 3600 if off else 0.0
    except Exception:  # noqa: BLE001
        return None


def _relief(tags: dict) -> str:
    return max((tags or {}), key=lambda k: (tags or {}).get(k, 0)) if tags else ""


# Вывеска «Москва» — это магазин, а не город. Сравниваем надписи с найденными POI:
# если слово совпало с названием торговой точки, в бонус за город оно не идёт.
COMMERCIAL = {"shop", "amenity", "tourism", "leisure", "office", "healthcare"}


def _sign_tokens(tokens, pois) -> set[str]:
    try:
        from . import poi_match
    except Exception:  # noqa: BLE001
        return set()
    out = set()
    for h in pois or []:
        kind = str(h.get("kind") or "").split("=")[0]
        if kind not in COMMERCIAL:
            continue
        name = str(h.get("name") or "")
        for tok in tokens or []:
            if len(str(tok)) >= 4 and poi_match.similarity(tok, name) >= 0.7:
                out.add(str(tok).lower())
    return out


def _weather_label(facts: list[str]) -> tuple[str, str]:
    text = " ".join(facts).lower()
    weather = "Снег" if "снег" in text else "Дождь" if "дожд" in text else \
        "Ясно" if ("солнеч" in text or "ясно" in text) else \
        "Облачно" if "облач" in text else ""
    temp = "Жарко" if any(x in text for x in ("жарко", "+30", "35°")) else \
        "Холодно" if any(x in text for x in ("холодно", "мороз", "-10", "-20")) else ""
    return weather, temp


def _score_place(p, opts, date_s, sun_status, tz_off, rel_fit, weather_ok, city_hit):
    base = float(p.get("p") or 0.0) * 10
    s = base
    why = [{"label": f"GeoCLIP {float(p.get('p') or 0):.2f}", "delta": round(base, 2),
            "kind": "base"}]
    reasons = [f"GeoCLIP {s:.1f}"]
    if sun_status == "ok":
        s += 100
        reasons.append("солнце ✓ приоритет")
        why.append({"label": "солнце ✓ приоритет", "delta": 100, "kind": "sun"})
    elif sun_status == "warn":
        s += 40
        reasons.append("солнце ≈")
        why.append({"label": "солнце ≈", "delta": 40, "kind": "sun"})
    elif sun_status == "fail":
        s -= 100
        reasons.append("солнце ✗")
        why.append({"label": "солнце ✗", "delta": -100, "kind": "sun"})
    if tz_off is not None and p.get("tz_off") is not None:
        if abs(float(p["tz_off"]) - tz_off) <= 0.5:
            s += 2
            reasons.append("пояс ✓")
            why.append({"label": "пояс ✓", "delta": 2, "kind": "tz"})
        elif abs(float(p["tz_off"]) - tz_off) > 2:
            s -= 2
            reasons.append("пояс ✗")
            why.append({"label": "пояс ✗", "delta": -2, "kind": "tz"})
    if rel_fit is not None:
        s += 2 * float(rel_fit)
        reasons.append(f"рельеф {rel_fit * 100:.0f}%")
        why.append({"label": f"рельеф {rel_fit * 100:.0f}%",
                    "delta": round(2 * float(rel_fit), 2), "kind": "relief"})
    if weather_ok is True:
        s += 0.8
        reasons.append("погода ✓")
        why.append({"label": "погода ✓", "delta": 0.8, "kind": "weather"})
    elif weather_ok is False:
        s -= 0.5
        reasons.append("погода ≈")
        why.append({"label": "погода ≈", "delta": -0.5, "kind": "weather"})
    if city_hit:
        s += 4
        reasons.append("город из переписки")
        why.append({"label": "город из переписки", "delta": 4, "kind": "city"})
    p["score"] = round(s, 2)
    p["score_base"] = round(base, 2)
    p["reasons"] = reasons
    p["why"] = why
    return s


def _confidence(places) -> dict:
    """Насколько топ-1 оторвался от топ-2."""
    if not places:
        return {"level": "нет данных", "gap": None, "top": None, "second": None,
                "hints": ["добавьте фото или видео", "укажите страну или область"]}
    top = float(places[0].get("score") or 0)
    if len(places) < 2:
        return {"level": "высокая", "gap": None, "top": round(top, 2), "second": None,
                "hints": []}
    second = float(places[1].get("score") or 0)
    gap = round(top - second, 2)
    level = "высокая" if gap >= 30 else "средняя" if gap >= 10 else "низкая"
    hints = []
    if level == "низкая":
        hints = ["разметьте столб и тень — солнце отсекает чужие регионы",
                 "укажите область или город, если знаете хотя бы примерно",
                 "добавьте 1–2 фото с разных ракурсов",
                 "проверьте дату и часовой пояс: без них SunCalc не работает"]
    elif level == "средняя":
        hints = ["можно уточнить область или пояс — отрыв станет больше"]
    return {"level": level, "gap": gap, "top": round(top, 2), "second": round(second, 2),
            "hints": hints}


def analyze(paths, cfg, get_locator, gaz_fn=None, opts: AutoOptions | None = None,
            progress=None, cancel=None) -> dict:
    opts = opts or AutoOptions(photos=list(paths))
    if not opts.photos:
        opts.photos = list(paths)
    skipped, notes = [], []
    filters: list[dict] = []

    def _filter(name: str, before: list, after: list, note: str = "") -> list:
        dropped = len(before) - len(after)
        if dropped > 0:
            filters.append({"name": name, "before": len(before), "kept": len(after),
                            "dropped": dropped, "note": note})
        return after

    _say(progress, "1/8 переписка", 0.02)

    # ---- 1. переписка первой ------------------------------------------------
    conv = None
    if opts.conversation:
        try:
            user_offset = _parse_offset(opts.tz) or 3.0
            conv = conversation.analyze(opts.conversation, user_offset,
                                        opts.city, gaz=gaz_fn() if gaz_fn else None,
                                        media_dir=opts.media_dir or None)
            if not opts.photos:
                opts.photos = list(conv.get("media") or [])[:20]
        except Exception as e:  # noqa: BLE001
            log.exception("переписка")
            notes.append(f"Переписка не разобрана: {e}")
    else:
        skipped.append("переписка")

    if not opts.photos:
        return {"ok": False, "error": "Нет фото, видео и нет файлов в папке переписки",
                "regions": [], "places": [], "skipped": skipped, "notes": notes}

    # ---- видео: метаданные + ключевые кадры ---------------------------------
    videos: list[dict] = []
    video_paths = [p for p in opts.photos if video.is_video(p)]
    if video_paths:
        _say(progress, "0/8 видео", 0.01)
        image_paths = [p for p in opts.photos if not video.is_video(p)]
        frame_paths, frame_labels = [], {}
        for vp in video_paths[:5]:
            if cancel is not None and cancel.is_set():
                break
            try:
                vinfo = video.analyze(vp, max_n=8, cancel=cancel,
                                      progress=lambda m, f=None: _say(progress, "0/8 " + m, 0.01))
                videos.append(vinfo)
                for f in vinfo.get("frames") or []:
                    frame_paths.append(f["path"])
                    frame_labels[f["path"]] = f"{Path(vp).name} · {f['time']}"
                notes.append(f"Видео {Path(vp).name}: кадров {len(vinfo.get('frames') or [])}")
            except Exception as e:  # noqa: BLE001
                log.exception("видео %s", vp)
                notes.append(f"Видео не разобрано: {Path(vp).name}: {e}")
        opts.photos = image_paths[:8] + frame_paths[:8]
    else:
        frame_labels = {}

    _say(progress, "2/8 EXIF и GeoCLIP", 0.08)
    # ---- 2. EXIF + GeoCLIP через готовый мультифото-анализ -------------------
    states = []
    try:
        from . import investigation
        states = investigation.analyze(opts.photos, cfg, get_locator, gaz_fn,
                                       progress=lambda m, f=None: _say(progress, "2/8 " + m, f),
                                       cancel=cancel)
    except Exception as e:  # noqa: BLE001
        log.exception("анализ фото")
        notes.append(f"GeoCLIP/EXIF: {e}")

    for st in states:
        lbl = frame_labels.get(str(st.get("file") or ""))
        if lbl:
            st["name"] = lbl
            st["video"] = True

    # ---- метаданные ---------------------------------------------------------
    date_s, time_s, exif_off = "", "", None
    for st in states:
        d, t, off = _taken(st)
        if d:
            date_s, time_s = date_s or d, time_s or t
            exif_off = off if exif_off is None else exif_off
    exif_date, exif_time = date_s, time_s
    time_sources = []
    if opts.date_s or opts.time_s:
        time_sources.append({"source": "вы указали", "date": opts.date_s, "time": opts.time_s})
    if exif_date or exif_time:
        time_sources.append({"source": "EXIF фото", "date": exif_date, "time": exif_time})
    conv_date = conv_time = ""
    if conv:
        text = str(conv.get("text") or "")
        m = re.search(r"\b(\d{1,2})[./](\d{1,2})[./](\d{2,4})\b", text)
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if y < 100:
                y += 2000
            try:
                conv_date = f"{y:04d}-{mo:02d}-{d:02d}"
            except Exception:  # noqa: BLE001
                conv_date = ""
        times = conv.get("times") or []
        if times:
            conv_time = times[0]
        if conv_date or conv_time:
            time_sources.append({"source": "переписка", "date": conv_date, "time": conv_time})
    date_s = opts.date_s or conv_date or date_s
    time_s = opts.time_s or conv_time or time_s
    tz_off = _parse_offset(opts.tz)
    if tz_off is None:
        tz_off = exif_off
    if tz_off is None and conv:
        tz_off = conv.get("tz", {}).get("guess")
    if tz_off is None and states:
        gps = ((states[0].get("exif") or {}).get("gps") or {})
        if gps.get("lat") is not None and gaz_fn:
            try:
                tz_name = gaz_fn().timezone_at(float(gps["lat"]), float(gps["lon"]))
                tz_off = _tz_offset(tz_name, date_s)
            except Exception:  # noqa: BLE001
                pass
    if not date_s:
        skipped.append("дата")
    if not time_s:
        skipped.append("время")
    if tz_off is None:
        skipped.append("часовой пояс")

    # ---- дата/время из видео (контейнер точнее кадров) ----------------------
    video_created = next((v.get("created") for v in videos if v.get("created")), "")
    if video_created:
        vd, vt = video.parse_created(video_created, tz_off)
        if vd and vt:
            if not date_s:
                date_s = vd
            if not time_s:
                time_s = vt
            if "дата" in skipped and date_s:
                skipped.remove("дата")
            if "время" in skipped and time_s:
                skipped.remove("время")
            tz_txt = "—" if tz_off is None else f"{float(tz_off):+.1f}"
            notes.append(f"Видео снято: {vd} {vt} (пояс {tz_txt})")
            time_sources.append({"source": "видео (контейнер)", "date": vd, "time": vt})

    time_conflicts = _time_conflicts(time_sources)
    if time_conflicts:
        notes.append("Время расходится: " + "; ".join(time_conflicts))

    gaz = gaz_fn() if gaz_fn else None

    # ---- 3. кандидаты из консенсуса -----------------------------------------
    _say(progress, "3/8 кандидаты", 0.30)
    places = []
    try:
        from . import investigation
        clusters = investigation.consensus(states, get_gaz=gaz_fn, limit=15)
        for c in clusters:
            p = {"lat": c["lat"], "lon": c["lon"], "p": max(0.01, c["score"]) / 10,
                 "label": c["label"], "city": "", "iso": "", "admin1": "",
                 "photos": c["photos"], "spread_km": c["spread_km"]}
            if gaz:
                try:
                    near = gaz.nearest(c["lat"], c["lon"])
                    p.update(city=near.get("name", ""), iso=near.get("iso", ""),
                             admin1=near.get("admin1", ""), tz=near.get("tz", ""))
                except Exception:  # noqa: BLE001
                    pass
            places.append(p)
    except Exception as e:  # noqa: BLE001
        log.exception("консенсус")
        notes.append(f"Консенсус: {e}")

    # город из переписки/настроек — сильный кандидат
    city_name = opts.city or ""
    if not city_name and conv and gaz:
        text = " ".join(conv.get("facts") or []) or str(conv.get("text") or "")
        found = [name for name in getattr(gaz, "cyr_cities", {}) if name.lower() in text.lower()]
        if found:
            city_name = max(found, key=len)
    if city_name and gaz:
        try:
            c = geocode.find_city(city_name, gaz)
            if c:
                places.insert(0, {"lat": float(c["lat"]), "lon": float(c["lon"]), "p": 1.0,
                                  "label": f"{city_name}, {c.get('iso', '')}", "city": city_name,
                                  "iso": c.get("iso", ""), "admin1": c.get("admin1", ""),
                                  "source": "conversation"})
        except Exception:  # noqa: BLE001
            pass

    # страна/область/город: жёсткое сужение
    if opts.country_iso:
        name = opts.country or opts.country_iso
        places = _filter(f"страна {name}", places,
                         [p for p in places if not p.get("iso") or p.get("iso") == opts.country_iso])
    if opts.region_code:
        before = places
        inside = [p for p in places if str(p.get("admin1") or "") == str(opts.region_code)]
        places = _filter(f"область {opts.region or opts.region_code}", before, inside)
        if not inside:
            notes.append("В указанной области не было гипотез GeoCLIP — беру города области")

    # если GeoCLIP пуст или область сузила всё — берём крупные города
    # (но не когда GPS уже есть в самом видео: он точнее справочника)
    has_video_gps = any((v.get("gps") or {}).get("lat") is not None for v in videos)
    if gaz and ((not places and not has_video_gps) or opts.region_code):
        iso = opts.country_iso or "RU"
        if not places:
            for c in (gaz.cities.get(iso) or []):
                if opts.region_code and str(c.get("admin1") or "") != str(opts.region_code):
                    continue
                places.append({"lat": c["lat"], "lon": c["lon"], "p": 0.05,
                               "city": c["name"], "iso": iso, "admin1": c.get("admin1", ""),
                               "tz": c.get("tz", ""), "source": "gazetteer"})
                if len(places) >= 40:
                    break
        if not places:
            notes.append("Нет кандидатов: укажите страну/город или загрузите больше фото")

    # ---- GPS из фото: сильнее любой гипотезы ------------------------------
    for st in states:
        gps = (st.get("exif") or {}).get("gps") or {}
        if gps.get("lat") is None or gps.get("lon") is None:
            continue
        lat, lon = float(gps["lat"]), float(gps["lon"])
        match = next((p for p in places
                      if p.get("lat") is not None
                      and abs(float(p["lat"]) - lat) < 0.05
                      and abs(float(p["lon"]) - lon) < 0.05), None)
        if match is not None:
            match["gps_boost"] = 200.0
            match["source"] = "photo-gps"
            notes.append(f"GPS из фото: {lat:.5f}, {lon:.5f}")
            continue
        gplace = {"lat": lat, "lon": lon, "p": 1.0, "city": "", "iso": "", "admin1": "",
                  "source": "photo-gps", "gps_boost": 200.0,
                  "label": f"GPS из фото {st.get('name') or ''}".strip()}
        if gaz:
            try:
                near = gaz.nearest(lat, lon)
                gplace.update(city=near.get("name", ""), iso=near.get("iso", ""),
                              admin1=near.get("admin1", ""), tz=near.get("tz", ""))
            except Exception:  # noqa: BLE001
                pass
        places.insert(0, gplace)
        notes.append(f"GPS из фото: {lat:.5f}, {lon:.5f}")

    # ---- GPS из видео: сильнее любой гипотезы ------------------------------
    for v in videos:
        gps = v.get("gps") or {}
        if gps.get("lat") is None or gps.get("lon") is None:
            continue
        lat, lon = float(gps["lat"]), float(gps["lon"])
        match = next((p for p in places
                      if p.get("lat") is not None
                      and abs(float(p["lat"]) - lat) < 0.05
                      and abs(float(p["lon"]) - lon) < 0.05), None)
        if match is not None:
            match["gps_boost"] = 200.0
            match["source"] = "video-gps"
            notes.append(f"GPS из видео: {lat:.5f}, {lon:.5f}")
            continue
        gplace = {"lat": lat, "lon": lon, "p": 1.0, "city": "", "iso": "", "admin1": "",
                  "source": "video-gps", "gps_boost": 200.0,
                  "label": f"GPS из видео {v.get('name') or ''}".strip()}
        if gaz:
            try:
                near = gaz.nearest(lat, lon)
                gplace.update(city=near.get("name", ""), iso=near.get("iso", ""),
                              admin1=near.get("admin1", ""), tz=near.get("tz", ""))
            except Exception:  # noqa: BLE001
                pass
        places.insert(0, gplace)
        notes.append(f"GPS из видео: {lat:.5f}, {lon:.5f}")

    # часовой пояс у кандидатов
    for p in places:
        p["tz"] = p.get("tz") or (gaz.timezone_at(p["lat"], p["lon"]) if gaz else "")
        p["tz_off"] = _tz_offset(p["tz"], date_s)

    # ---- 4. SunCalc ---------------------------------------------------------
    _say(progress, "4/8 SunCalc", 0.40)
    sun_note = ""
    sun_all_fail = False
    if places and date_s and time_s:
        inp = {"date": date_s, "time": time_s, "ratio": opts.shadow_ratio,
               "bearing": opts.shadow_bearing, "tol_el": 6.0, "tol_az": 25.0}
        if opts.sun_overhead:
            inp.update(ratio=None, bearing=None)
        try:
            scanned = sun_scan.scan(places, inp,
                                    tz_of=(gaz.timezone_at if gaz else (lambda *_: "UTC")))
            for p, s in zip(places, scanned, strict=False):
                p["sun"] = s["sun"]
            if opts.sun_overhead:
                for p in places:
                    alt = (p.get("sun") or {}).get("alt")
                    p["sun"]["status"] = "ok" if alt is not None and alt >= 60 else "warn"
                    p["sun_note"] = "солнце сверху"
            # железный приоритет: если солнце дало ok — оставляем только их
            strong = [p for p in places if (p.get("sun") or {}).get("status") == "ok"]
            if strong:
                places = _filter("солнце ✓", places, strong)
                notes.append(f"Солнце: приоритет {len(strong)} точек")
            else:
                warned = [p for p in places if (p.get("sun") or {}).get("status") == "warn"]
                if warned:
                    places = _filter("солнце ≈", places, warned)
                else:
                    failed = [p for p in places if (p.get("sun") or {}).get("status") == "fail"]
                    if failed:
                        sun_all_fail = True
                        notes.append("Все гипотезы противоречат солнцу. Оставляю их только чтобы "
                                     "попробовать Google Lens и веб-поиск; без внешнего подтверждения "
                                     "результат будет пустым.")
            sun_note = "проверено по солнцу"
        except Exception as e:  # noqa: BLE001
            log.exception("SunCalc")
            notes.append(f"SunCalc: {e}")
    else:
        skipped.append("SunCalc: нет даты/времени")
    if opts.no_shadow:
        skipped.append("тень (нет тени)")
    elif not opts.shadow_ratio and not opts.sun_overhead:
        skipped.append("тень (не размечена)")
    if opts.sun_overhead:
        notes.append("Солнце сверху: длина тени не используется")

    # ---- 4b. широта по длине тени (независимая подсказка) -------------------
    shadow_band = None
    if opts.shadow_ratio and date_s and time_s and not opts.sun_overhead and not opts.no_shadow:
        try:
            from . import shadow_lat
            shadow_band = shadow_lat.band(opts.shadow_ratio, date_s, time_s, tz_off)
            if shadow_band:
                notes.append(shadow_lat.text(shadow_band))
        except Exception as e:  # noqa: BLE001
            log.exception("широта по тени")
            notes.append(f"Широта по тени: {e}")

    # ---- 5. погода/местность/дороги -----------------------------------------
    _say(progress, "5/8 погода, местность, дороги", 0.52)
    weather_ok = {}
    weather_check = {}
    weather_label, temp_label = _weather_label((conv or {}).get("facts") or [])
    if places and date_s:
        try:
            from . import weather
            weather.prefetch(places, date_s)
            wfilter = weather.weather_filter(weather_label, date_s) if weather_label else None
            tfilter = weather.temp_filter(temp_label, date_s) if temp_label else None
            for p in places:
                w = weather.get(p["lat"], p["lon"], date_s)
                p["weather"] = w
                ok = True
                if wfilter and not wfilter(p):
                    ok = False
                if tfilter and not tfilter(p):
                    ok = False
                if wfilter or tfilter:
                    weather_ok[id(p)] = ok
            checked = [v for v in weather_ok.values() if v is not None]
            matched = sum(1 for v in checked if v)
            weather_check = {"label": weather_label, "temp": temp_label,
                             "matched": matched, "total": len(checked)}
            if weather_label and checked and not matched:
                notes.append(f"Погода «{weather_label}» не сошлась ни с одним кандидатом — "
                             f"проверьте дату или область")
        except Exception as e:  # noqa: BLE001
            log.exception("погода")
            notes.append(f"Погода: {e}")

    relief_tags = None
    rel_profiles = []
    if opts.photos:
        try:
            from . import terrain, netcfg
            relief_tags = terrain.classify_relief(opts.photos[0], netcfg.model_dir(cfg))
            rel_profiles = terrain.profile_cities(places[:8]) if places else []
        except Exception as e:  # noqa: BLE001
            log.exception("рельеф")
            notes.append(f"Рельеф: {e}")

    road = None
    if opts.photos:
        try:
            from . import infra_vision, netcfg
            road = infra_vision.classify(opts.photos[0], "road", netcfg.model_dir(cfg))
        except Exception as e:  # noqa: BLE001
            log.exception("дорога")
            notes.append(f"Дорога: {e}")

    # ---- 6. OCR по фото (необязательно) ------------------------------------
    _say(progress, "6/8 OCR", 0.62)
    ocr_tokens = []
    try:
        from . import ocr
        for path in opts.photos[:3]:
            r = ocr.read_text(path)
            ocr_tokens.extend(r.get("tokens") or [])
    except Exception as e:  # noqa: BLE001
        log.exception("OCR")
        notes.append(f"OCR: {e}")

    # ---- 6b. кафе/магазины/ТЦ по названию из OCR и переписки ----------------
    _say(progress, "6/8 названия и улицы", 0.68)
    pois = []
    try:
        from . import poi_match
        texts = list(ocr_tokens)
        if conv:
            texts += (conv.get("facts") or [])[:30]
        names = poi_match.phrases(texts, limit=8)
        names = [n for n in names if len(n) >= 4][:3]
        if names and places:
            import time as _time
            hits = poi_match.search_candidates(names, places[:3], radius_km=30.0,
                                               max_names=2, max_places=3,
                                               deadline=_time.time() + 25.0, timeout=8)
            for hit in hits[:8]:
                pois.append(hit)
                # ближайший кандидат получает бонус
                best = None
                for p in places:
                    d = ((p["lat"] - hit["lat"]) ** 2 + (p["lon"] - hit["lon"]) ** 2) ** 0.5
                    if best is None or d < best[0]:
                        best = (d, p)
                if best and best[0] <= 0.6:
                    p = best[1]
                    p.setdefault("poi", hit)
                    p["poi_boost"] = max(p.get("poi_boost", 0),
                                         5.0 if hit["score"] >= 0.9 else 2.0)
                elif hit["score"] >= 0.85:
                    places.append({
                        "lat": hit["lat"], "lon": hit["lon"], "p": 0.9,
                        "city": hit["city"], "iso": (hit["candidate"] or {}).get("iso", ""),
                        "admin1": (hit["candidate"] or {}).get("admin1", ""),
                        "tz": (hit["candidate"] or {}).get("tz", ""),
                        "label": f"{hit['name']}, {hit['city']}".strip(", "),
                        "source": "poi", "poi": hit, "poi_boost": 5.0,
                    })
    except Exception as e:  # noqa: BLE001
        log.exception("POI")
        notes.append(f"Кафе/магазины: {e}")

    # ---- 7. сведение -------------------------------------------------------
    _say(progress, "7/8 сведение", 0.75)
    sign_tokens = _sign_tokens(ocr_tokens, pois)
    if sign_tokens:
        notes.append("Вывески-магазины не считаю городами: " + ", ".join(sorted(sign_tokens)))
    city_tokens = [t for t in ocr_tokens if t.lower() not in sign_tokens]
    for i, p in enumerate(places):
        sun_status = (p.get("sun") or {}).get("status")
        fit = None
        try:
            if relief_tags and i < len(rel_profiles) and rel_profiles[i]:
                from . import terrain
                fit = terrain.fit(relief_tags, rel_profiles[i])
        except Exception:  # noqa: BLE001
            fit = None
        city_hit = bool(city_name and city_name.lower() in (p.get("city") or "").lower())
        if not city_hit:
            city_hit = any(tok.lower() in (p.get("city") or "").lower() for tok in city_tokens)
        _score_place(p, opts, date_s, sun_status, tz_off, fit, weather_ok.get(id(p)), city_hit)
        if p.get("poi_boost"):
            p["score"] = round(float(p.get("score") or 0) + float(p["poi_boost"]), 2)
            p.setdefault("reasons", []).append("название ✓")
            p.setdefault("why", []).append({"label": "название ✓", "delta": float(p["poi_boost"]),
                                            "kind": "poi"})
        if p.get("gps_boost"):
            p["score"] = round(float(p.get("score") or 0) + float(p["gps_boost"]), 2)
            p.setdefault("reasons", []).append("GPS из видео")
            p.setdefault("why", []).append({"label": "GPS из видео", "delta": float(p["gps_boost"]),
                                            "kind": "video"})
        p["rz"] = _relief(relief_tags or {})
        if shadow_band:
            try:
                from . import shadow_lat
                p["shadow_lat"] = shadow_lat.match(p.get("lat"), shadow_band)
            except Exception:  # noqa: BLE001
                p["shadow_lat"] = "none"

    places.sort(key=lambda x: -float(x.get("score") or 0))
    top = places[:12]

    # ---- 8. регионы 1–2 ----------------------------------------------------
    groups = {}
    for p in top:
        key = (p.get("iso") or "", p.get("admin1") or "", round(p["lat"], 1), round(p["lon"], 1))
        g = groups.setdefault(key, {"iso": p.get("iso") or "", "admin1": p.get("admin1") or "",
                                    "cities": [], "score": 0.0, "points": []})
        g["score"] += max(0.0, float(p.get("score") or 0))
        if p.get("city") and p["city"] not in g["cities"]:
            g["cities"].append(p["city"])
        g["points"].append(p)
    regions = sorted(groups.values(), key=lambda g: -g["score"])[:3]
    for r in regions:
        r["label"] = (", ".join(r["cities"][:3]) or
                      f"{r['points'][0]['lat']:.3f}, {r['points'][0]['lon']:.3f}")
        r["sun_ok"] = sum(1 for p in r["points"]
                          if (p.get("sun") or {}).get("status") == "ok")
        r["points"] = r["points"][:5]
        r["score"] = round(r["score"], 2)

    # ---- 8b. всё остальное: Mapillary, камеры, Google Lens, растения --------
    deep = {"mapillary": None, "webcams": None, "web_search": None, "plants": None,
            "notes": []}
    photo = next((p for p in opts.photos
                  if str(p) and Path(str(p)).is_file() and not video.is_video(p)), "")
    best = top[0] if top else None
    stop = (lambda: cancel is not None and cancel.is_set())
    if opts.deep and photo and best and best.get("lat") is not None and not stop():
        lat, lon = float(best["lat"]), float(best["lon"])
        cmap = cfg or {}
        mp_token = str(cmap.get("mapillary_token") or "").strip()
        if mp_token:
            _say(progress, "8/9 Mapillary: снимки рядом", 0.80)
            try:
                from . import street_search
                radius = int(cmap.get("mapillary_radius") or 300)
                limit = int(cmap.get("mapillary_limit") or 40)
                items = street_search.find_similar(
                    mp_token, lat, lon, radius, limit, get_locator(), photo, cfg=cfg,
                    on_progress=lambda m, f=None: _say(
                        progress, "8/9 " + str(m), 0.80 + 0.04 * float(f or 0)))
                deep["mapillary"] = {
                    "lat": lat, "lon": lon, "radius": radius,
                    "items": [{k: v for k, v in it.items() if k != "thumb"} for it in items]}
                if items:
                    best_mp = max(items, key=lambda it: float(it.get("sim") or 0))
                    deep["notes"].append(
                        f"Mapillary: {len(items)} снимков, лучший {best_mp.get('sim', 0) * 100:.0f}% · "
                        f"{best_mp.get('dist_m', '?')} м")
                else:
                    deep["notes"].append("Mapillary: похожих снимков нет")
            except Exception as e:  # noqa: BLE001
                log.exception("Mapillary")
                deep["notes"].append(f"Mapillary: {e}")
        else:
            deep["notes"].append("Mapillary пропущен: нет токена")
    elif opts.deep:
        if photo and not best:
            deep["notes"].append("Mapillary/камеры: нет точки-кандидата")
        if not photo:
            deep["notes"].append("Mapillary/камеры/поиск: нет фото")

    if opts.deep and photo and best and best.get("lat") is not None and not stop():
        _say(progress, "8/9 камеры рядом", 0.86)
        try:
            from . import webcams
            street = (best.get("city") or opts.city or "").strip()
            res_cams = webcams.check(
                photo, lat, lon, int((cfg or {}).get("cam_radius_km") or 5),
                str((cfg or {}).get("windy_key") or "").strip(),
                str((cfg or {}).get("overpass_url")
                    or "https://overpass-api.de/api/interpreter"),
                get_locator(), street,
                on_progress=lambda m, f=None: _say(
                    progress, "8/9 " + str(m), 0.86 + 0.03 * float(f or 0)),
                commons=bool((cfg or {}).get("cam_commons", True)))
            deep["webcams"] = res_cams
            n_cams = len((res_cams or {}).get("items") or [])
            deep["notes"].append(f"Камеры: проверено {n_cams} рядом")
        except Exception as e:  # noqa: BLE001
            log.exception("камеры")
            deep["notes"].append(f"Камеры: {e}")

    if opts.deep and opts.deep_web and photo and not stop():
        _say(progress, "8/9 похожие фото: Google Lens и веб", 0.90)
        city_name = (opts.city or (best or {}).get("city") or "").strip()
        gaz = gaz_fn() if gaz_fn else None
        place_arg = None
        if city_name:
            def _resolve(say):
                from . import city_search
                c = city_search.find_one(gaz, city_name, [opts.region_code] if opts.region_code else None)
                if not c:
                    return [], [f"Город «{city_name}» не найден в справочнике"]
                return [c], []

            place_arg = {"resolve": _resolve, "per_city": 20, "threshold": 0.70,
                         "stats": {}, "city_name": city_name,
                         "overpass_url": str((cfg or {}).get("overpass_url")
                                             or "https://overpass-api.de/api/interpreter")}
        hints = [{"lat": p["lat"], "lon": p["lon"],
                  "label": ", ".join(x for x in (p.get("city"), p.get("iso")) if x)}
                 for p in top[:3] if p.get("lat") is not None]
        try:
            from . import web_search
            web_search.CANCEL.clear()
            try:
                from . import browser_fetch
                browser_fetch.STOP.clear()
            except Exception:  # noqa: BLE001
                pass
            ws = web_search.compare_urls(
                photo, [], locator=get_locator(), page=("auto", ""),
                hints=hints, place=place_arg,
                engines=(cfg or {}).get("ws_engines") or None,
                street_only=bool((cfg or {}).get("ws_street_only", True)),
                on_progress=lambda m, f=None: _say(
                    progress, "8/9 " + str(m), 0.90 + 0.08 * float(f or 0)))
            deep["web_search"] = ws
            n_ws = len((ws or {}).get("candidates") or [])
            deep["notes"].append(f"Веб-поиск: найдено похожих {n_ws}")
        except Exception as e:  # noqa: BLE001
            log.exception("веб-поиск")
            deep["notes"].append(f"Веб-поиск: {str(e).splitlines()[0][:160]}")
    elif opts.deep and photo and not opts.deep_web:
        deep["notes"].append("Google Lens/веб-поиск выключен")

    if opts.plants and photo and not stop():
        _say(progress, "8/9 растения", 0.97)
        pkey = str((cfg or {}).get("plantnet_key") or "").strip()
        if pkey:
            try:
                from . import netcfg, plant_auto
                deep["plants"] = plant_auto.run(
                    photo, pkey,
                    say=lambda m, f=None: _say(progress, "8/9 " + str(m), 0.97),
                    cancel=cancel, device=(cfg or {}).get("device", "cpu"),
                    model_dir=netcfg.model_dir(cfg), max_plants=4)
                n_pl = len([p for p in (deep["plants"] or {}).get("plants") or [] if p.get("top")])
                deep["notes"].append(f"Растения: определено {n_pl}")
            except Exception as e:  # noqa: BLE001
                log.exception("растения")
                deep["notes"].append(f"Растения: {e}")
        else:
            deep["notes"].append("Растения пропущены: нет ключа PlantNet")

    # ---- 8c. адреса/координаты из Google Lens и веб-поиска ----------------
    web_places = []
    seen = {(round(float(p["lat"]), 3), round(float(p["lon"]), 3))
            for p in places if p.get("lat") is not None}
    for c in ((deep.get("web_search") or {}).get("candidates") or []):
        gps = c.get("gps") or {}
        lat, lon = gps.get("lat"), gps.get("lon")
        if lat is None or lon is None:
            continue
        key = (round(float(lat), 3), round(float(lon), 3))
        if key in seen:
            continue
        seen.add(key)
        label = (c.get("address") or c.get("page_address") or c.get("gps_address")
                 or c.get("place") or c.get("source") or "адрес из поиска по фото")
        wp = {
            "lat": float(lat), "lon": float(lon), "p": 1.0, "score": 500.0,
            "label": str(label), "city": "", "iso": "", "admin1": "",
            "source": "web", "web": True, "sun": {"status": "unknown"},
            "reasons": ["адрес из Google Lens / веб-поиска"],
            "why": [{"label": "адрес из Google Lens / веб-поиска", "delta": 500.0,
                     "kind": "web"}],
        }
        web_places.append(wp)
    if web_places:
        for wp in reversed(web_places):
            places.insert(0, wp)
        top = places[:12]
        regions = [{
            "iso": "", "admin1": "", "cities": [str(wp["label"])[:80] for wp in web_places[:3]],
            "score": 500.0, "points": web_places[:3],
            "label": str(web_places[0]["label"])[:120], "sun_ok": 0,
        }] + regions
        notes.append("Веб-поиск дал координаты: " + ", ".join(
            str(wp["label"])[:60] for wp in web_places[:3]))
    if sun_all_fail:
        if web_places:
            places = list(web_places)
            top = places[:12]
            regions = [{
                "iso": "", "admin1": "", "cities": [str(wp["label"])[:80] for wp in web_places[:3]],
                "score": 500.0, "points": web_places[:3],
                "label": str(web_places[0]["label"])[:120], "sun_ok": 0,
            }]
            notes.append("Солнце не сошлось ни с одной гипотезой; оставлены только адреса из Google Lens/веб-поиска.")
        else:
            places = []
            top = []
            regions = []
            notes.append("Солнце не сошлось ни с одной гипотезой, а Google Lens/веб-поиск не дал адреса. "
                         "Результат не определён: проверьте дату, время и часовой пояс.")

    notes.extend(deep["notes"])
    _say(progress, "готово", 1.0)
    return {
        "mapillary": deep["mapillary"],
        "webcams": deep["webcams"],
        "web_search": deep["web_search"],
        "plants": deep["plants"],
        "ok": bool(regions),
        "regions": regions,
        "places": top,
        "filters": filters,
        "confidence": _confidence(top),
        "shadow_band": shadow_band,
        "date": date_s, "time": time_s, "tz_offset": tz_off,
        "time_check": {"chosen": {"date": date_s, "time": time_s, "tz": tz_off},
                       "sources": time_sources, "conflicts": time_conflicts},
        "conversation": {"facts": (conv or {}).get("facts", [])[:40],
                          "tz": (conv or {}).get("tz"), "media": (conv or {}).get("media") or [],
                          "cafes": (conv or {}).get("cafes") or []} if conv else None,
        "sun": {"note": sun_note, "overhead": opts.sun_overhead},
        "weather": {"label": weather_label, "temp": temp_label},
        "weather_check": weather_check,
        "terrain": relief_tags,
        "road": road,
        "ocr": ocr_tokens[:40],
        "pois": pois[:8],
        "videos": [{"name": v.get("name"), "path": v.get("path"),
                    "duration": v.get("duration"), "width": v.get("width"),
                    "height": v.get("height"), "fps": v.get("fps"),
                    "created": v.get("created"), "gps": v.get("gps"),
                    "make": v.get("make"), "model": v.get("model"),
                    "has_audio": v.get("has_audio"),
                    "frames": v.get("frames") or [],
                    "contact_sheet": v.get("contact_sheet") or ""} for v in videos],
        "skipped": skipped,
        "notes": notes,
        "photos": opts.photos,
        "states": states,
    }
