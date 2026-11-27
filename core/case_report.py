"""Отчёт-дело: один self-contained HTML со всем, что нашлось.

Внутрь встраиваются фото и кадры видео (base64), поэтому файл можно
переслать и открыть без папки с материалом. У каждого исходника считается
SHA-256 — чтобы через месяц было видно, что анализировали именно этот файл.
"""
from __future__ import annotations

import hashlib
import html
from datetime import datetime
from pathlib import Path

from . import logbus
from .export import _CSS, _thumb_b64
from .paths import REPORTS_DIR

log = logbus.get("case")

MARK = {"ok": "✓", "warn": "≈", "fail": "✗", "near": "≈", "far": "✗", "none": "—"}


def sha256(path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _links(lat, lon):
    return [("OpenStreetMap", f"https://www.openstreetmap.org/?mlat={lat:.5f}&mlon={lon:.5f}"
                              f"#map=13/{lat:.5f}/{lon:.5f}"),
            ("Google Maps", f"https://www.google.com/maps?q={lat:.5f},{lon:.5f}"),
            ("Яндекс", f"https://yandex.ru/maps/?pt={lon:.5f},{lat:.5f}&z=13&l=map")]


def _esc(x) -> str:
    return html.escape(str(x))


def _why_cells(p) -> str:
    items = [w for w in (p.get("why") or []) if abs(float(w.get("delta") or 0)) > 0.001]
    items.sort(key=lambda w: -abs(float(w["delta"])))
    if not items:
        return "<span class='muted'>—</span>"
    out = []
    for w in items[:10]:
        d = float(w["delta"])
        cls = "ok" if d > 0 else "fail"
        out.append(f"<span class='{cls}'>{d:+.1f} {_esc(w['label'])}</span>")
    return "<br>".join(out)


def _material(path: Path, label: str = "") -> str:
    digest = sha256(path)
    size = 0
    try:
        size = path.stat().st_size
    except OSError:
        pass
    b64 = _thumb_b64(path, 900)
    head = f"<div class='big'>{_esc(label or path.name)}</div>"
    img = (f"<img class='thumb' src='data:image/jpeg;base64,{b64}'>" if b64 else
           "<div class='muted'>превью недоступно</div>")
    meta = (f"<div class='muted'>{_esc(path)} · {size / 1048576:.1f} МБ</div>"
            f"<div class='muted'><code>SHA-256 {_esc(digest or '—')}</code></div>")
    return head + img + meta


def html_report(result: dict, notes_extra: str = "") -> str:
    """result — то, что вернул core.auto.analyze."""
    e = _esc
    conf = result.get("confidence") or {}
    places = result.get("places") or []
    regions = result.get("regions") or []
    videos = result.get("videos") or []
    photos = [p for p in (result.get("photos") or []) if Path(str(p)).is_file()]

    out = ["<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
           "<title>GRASINT — дело</title>"
           f"<style>{_CSS}"
           ".why{font-size:13px;line-height:1.7}"
           ".coords{font-family:ui-monospace,monospace;font-size:13px}"
           "</style></head><body>",
           "<h1>GRASINT — дело</h1>",
           f"<div class='muted'>Сформировано {datetime.now():%Y-%m-%d %H:%M} · "
           f"материалов: фото {len(photos)}, видео {len(videos)}</div>"]

    # ---- итог -------------------------------------------------------------
    out.append("<h2>Итог</h2><div class='card'>")
    if conf.get("level"):
        gap = conf.get("gap")
        cls = {"высокая": "ok", "средняя": "warn"}.get(conf["level"], "fail")
        out.append(f"<div class='big {cls}'>Уверенность: {e(conf['level'])}"
                   + (f" · отрыв {gap:.1f} балла" if gap is not None else "") + "</div>")
        if conf.get("level") == "низкая":
            out.append("<div class='muted'>Топ-2 почти равны: добавьте фото, укажите область "
                       "или разметьте тень.</div>")
    if regions:
        for i, reg in enumerate(regions, 1):
            out.append(f"<div style='margin-top:10px'><b>{i}. {e(reg.get('label') or '')}</b>"
                       f" · балл {reg.get('score')} · солнце ✓ у {reg.get('sun_ok', 0)}</div>")
    else:
        out.append("<div class='big'>Области не определились</div>")
    d, t = result.get("date") or "—", result.get("time") or "—"
    tz = result.get("tz_offset")
    out.append(f"<div class='muted'>Дата {e(d)} · время {e(t)} · пояс "
               f"{'—' if tz is None else e(tz)}</div>")
    if result.get("weather", {}).get("label"):
        out.append(f"<div class='muted'>Погода из переписки: "
                   f"{e(result['weather'].get('label'))} {e(result['weather'].get('temp') or '')}</div>")
    out.append("</div>")

    # ---- кандидаты --------------------------------------------------------
    if places:
        try:
            from . import prob_map
            pic = prob_map.svg(places[:12])
            if pic:
                out.append("<h2>Карта вероятностей</h2><div class='card'>" + pic + "</div>")
        except Exception:  # noqa: BLE001
            pass
        out.append("<h2>Кандидаты</h2><div class='card'><table>"
                   "<tr><th>#</th><th>Место</th><th>Координаты</th><th>Балл</th>"
                   "<th>Вклады</th><th>Проверки</th></tr>")
        for i, p in enumerate(places[:12], 1):
            name = p.get("city") or p.get("label") or "без названия"
            lat, lon = p.get("lat"), p.get("lon")
            links = ""
            if lat is not None and lon is not None:
                links = "<br>" + " · ".join(f"<a href='{u}'>{n}</a>" for n, u in _links(lat, lon))
            checks = []
            if p.get("sun"):
                checks.append("солнце " + MARK.get(str((p["sun"] or {}).get("status")), "?"))
            if p.get("shadow_lat") in MARK:
                checks.append("широта по тени " + MARK[str(p["shadow_lat"])])
            if p.get("weather"):
                checks.append("погода")
            out.append(f"<tr><td>{i}</td><td>{e(name)}{links}</td>"
                       f"<td class='coords'>{'' if lat is None else f'{lat:.5f}, {lon:.5f}'}</td>"
                       f"<td><b>{e(p.get('score'))}</b></td>"
                       f"<td class='why'>{_why_cells(p)}</td>"
                       f"<td class='muted'>{e(' · '.join(checks))}</td></tr>")
        out.append("</table></div>")

    # ---- что отсекло ------------------------------------------------------
    tcheck = result.get("time_check") or {}
    if tcheck.get("sources"):
        out.append("<h2>Сверка времени</h2><div class='card'><table>")
        for s in tcheck["sources"]:
            out.append(f"<tr><th>{_esc(s.get('source'))}</th><td>{_esc(s.get('date') or '—')} "
                       f"{_esc(s.get('time') or '—')}</td></tr>")
        out.append("</table>")
        for c in tcheck.get("conflicts") or []:
            out.append(f"<div class='fail'>✗ {_esc(c)}</div>")
        if not tcheck.get("conflicts"):
            out.append("<div class='muted'>Источники не противоречат друг другу.</div>")
        out.append("</div>")

    filters = result.get("filters") or []
    wcheck = result.get("weather_check") or {}
    if wcheck.get("total"):
        ok = wcheck.get("matched", 0)
        cls = "ok" if ok == wcheck["total"] else "warn" if ok else "fail"
        out.append("<h2>Сверка погоды</h2><div class='card'>"
                   f"<div class='{cls}'>«{_esc(wcheck.get('label'))}» подходит "
                   f"{ok} из {wcheck['total']} кандидатов</div></div>")

    if filters:
        out.append("<h2>Что отсекло</h2><div class='card'><table>")
        for f in filters:
            out.append(f"<tr><th>{e(f.get('name'))}</th><td>убрано {f.get('dropped')} из "
                       f"{f.get('before')}, осталось {f.get('kept')}"
                       + (f" · {e(f.get('note'))}" if f.get("note") else "") + "</td></tr>")
        out.append("</table></div>")

    # ---- широта по тени ---------------------------------------------------
    sband = result.get("shadow_band")
    if sband:
        bands = ", ".join(f"{b['lat_min']:.1f}…{b['lat_max']:.1f}°" for b in sband.get("bands") or [])
        out.append("<h2>Широта по тени</h2><div class='card'>"
                   f"<div class='big'>{e(sband.get('observed'))}° над горизонтом</div>"
                   f"<div>Полосы: {e(bands)}</div>"
                   "<div class='muted'>Долгота взята по меридиану пояса; это подсказка, а не приговор.</div>"
                   "</div>")

    # ---- дополнительные проверки -----------------------------------------
    mp = result.get("mapillary") or {}
    cams = result.get("webcams") or {}
    ws = result.get("web_search") or {}
    plants = result.get("plants") or {}
    if mp.get("items") or cams.get("items") or ws.get("candidates") or plants.get("plants"):
        out.append("<h2>Дополнительные проверки</h2><div class='card'>")
        if mp.get("items"):
            out.append(f"<h3>Mapillary · снимки рядом ({len(mp['items'])})</h3><table>")
            for it in mp["items"][:12]:
                out.append(f"<tr><th>{e(it.get('verdict') or '')}</th>"
                           f"<td>схожесть {float(it.get('sim') or 0) * 100:.0f}% · "
                           f"{e(it.get('dist_m'))} м · {e(it.get('id'))}</td></tr>")
            out.append("</table>")
        if cams.get("items"):
            out.append(f"<h3>Камеры рядом ({len(cams['items'])})</h3><table>")
            for it in cams["items"][:12]:
                out.append(f"<tr><th>{e(it.get('verdict') or it.get('name') or 'камера')}</th>"
                           f"<td>{e(it.get('dist_m'))} м · {e(it.get('title') or '')}</td></tr>")
            out.append("</table>")
        if ws.get("candidates"):
            out.append(f"<h3>Похожие фото в сети ({len(ws['candidates'])})</h3><table>")
            for c in ws["candidates"][:12]:
                addr = c.get("address") or c.get("page_address") or c.get("gps_address") or ""
                out.append(f"<tr><th>{float(c.get('sim') or 0) * 100:.0f}%</th>"
                           f"<td>{e(addr)}<br><span class='muted'>{e(str(c.get('source') or c.get('url') or '')[:200])}</span></td></tr>")
            out.append("</table>")
        pls = [x for x in (plants.get("plants") or []) if x.get("top")]
        if pls:
            out.append("<h3>Растения</h3><table>")
            for x in pls[:8]:
                top = x.get("top") or {}
                out.append(f"<tr><th>{e(top.get('scientificName'))}</th><td>"
                           f"{float(top.get('score') or 0) * 100:.0f}%"
                           + (f" · {e((x.get('local') or {}).get('name'))}" if x.get("local") else "")
                           + "</td></tr>")
            out.append("</table>")
        out.append("</div>")

    # ---- материалы --------------------------------------------------------
    out.append("<h2>Материалы</h2><div class='card'>")
    if not photos and not videos:
        out.append("<div class='muted'>Файлы не сохранились на диске.</div>")
    for p in photos[:12]:
        out.append(_material(Path(p)))
    for v in videos:
        out.append("<hr>")
        info = (f"{e(v.get('name'))} · {float(v.get('duration') or 0):.1f} с · "
                f"{e(v.get('width'))}×{e(v.get('height'))}")
        out.append(f"<div class='big'>{info}</div>")
        if v.get("created"):
            out.append(f"<div class='muted'>снято (контейнер): {e(v['created'])}</div>")
        gps = v.get("gps") or {}
        if gps.get("lat") is not None:
            out.append(f"<div class='ok'>GPS: {gps['lat']:.5f}, {gps['lon']:.5f}</div>")
        if v.get("make") or v.get("model"):
            out.append(f"<div class='muted'>камера: {e(' '.join(x for x in (v.get('make'), v.get('model')) if x))}</div>")
        if v.get("contact_sheet") and Path(v["contact_sheet"]).is_file():
            b64 = _thumb_b64(v["contact_sheet"], 1000)
            if b64:
                out.append(f"<img class='thumb' src='data:image/jpeg;base64,{b64}'>")
        for f in (v.get("frames") or [])[:12]:
            fp = Path(str(f.get("path") or ""))
            if fp.is_file():
                b64 = _thumb_b64(fp, 420)
                if b64:
                    out.append(f"<div style='display:inline-block;margin:4px;text-align:center'>"
                               f"<img class='thumb' style='max-height:160px' "
                               f"src='data:image/jpeg;base64,{b64}'>"
                               f"<div class='muted'>{e(f.get('time'))}</div></div>")
    out.append("</div>")

    # ---- источники --------------------------------------------------------
    out.append("<h2>Источники</h2><div class='card'>")
    conv = result.get("conversation") or {}
    if conv.get("facts"):
        out.append("<b>Из переписки</b><ul>"
                   + "".join(f"<li>{e(x[:300])}</li>" for x in conv["facts"][:15]) + "</ul>")
    if result.get("ocr"):
        out.append("<b>Надписи на фото</b><div class='muted'>"
                   + e(", ".join(result["ocr"][:40])) + "</div>")
    pois = result.get("pois") or []
    if pois:
        out.append("<b>Найденные кафе / магазины / улицы</b><table>")
        for h in pois[:10]:
            out.append(f"<tr><th>{e(h.get('name'))}</th><td>{e(h.get('city') or '')}, "
                       f"{e(h.get('address') or h.get('street') or 'адрес не указан')} · "
                       f"{h.get('score', 0) * 100:.0f}% · {h.get('dist_m')} м</td></tr>")
        out.append("</table>")
    if result.get("terrain"):
        out.append("<b>Рельеф</b><div class='muted'>"
                   + e(", ".join(f"{k} {v * 100:.0f}%" for k, v in result["terrain"].items()))
                   + "</div>")
    if result.get("road"):
        out.append("<b>Дорога</b><div class='muted'>"
                   + e(", ".join(f"{k} {v * 100:.0f}%" for k, v in result["road"].items()))
                   + "</div>")
    if result.get("skipped"):
        out.append(f"<div class='muted'>Пропущено: {e(', '.join(result['skipped']))}</div>")
    if result.get("notes"):
        out.append("<b>Заметки</b><ul>"
                   + "".join(f"<li>{e(x)}</li>" for x in result["notes"][:20]) + "</ul>")
    out.append("</div>")

    if notes_extra.strip():
        out.append("<h2>Заметки дела</h2><div class='card'>"
                   + e(notes_extra.strip()).replace("\n", "<br>") + "</div>")

    out.append("<p class='muted'>Оценки нейросети, погода и проверка по тени не являются "
               "доказательством. SHA-256 считался по файлам на момент отчёта. "
               "PDF: откройте этот файл в браузере → «Печать» → «Сохранить как PDF».</p>"
               "</body></html>")
    return "\n".join(out)


def save(result: dict, path=None, notes_extra: str = "") -> Path:
    if path is None:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        path = REPORTS_DIR / f"delo_{datetime.now():%Y%m%d_%H%M%S}.html"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_report(result, notes_extra), encoding="utf-8")
    log.info("дело сохранено: %s", path)
    return path
