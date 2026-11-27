"""Адрес по координатам и экспорт результатов: HTML-отчёт, KML (Google Earth / карты), CSV (Excel)."""
import base64
import csv
import html
import io
import re
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

import requests
from PIL import Image, ImageOps

from . import logbus, nominatim, osm
from .paths import REPORTS_DIR

log = logbus.get("export")

NOMINATIM = "https://nominatim.openstreetmap.org/reverse"
STATUS_RU = {"pending": "ожидает", "running": "выполняется", "ok": "готово", "warn": "внимание", "fail": "ошибка",
             "skipped": "пропущено", "action": "нужно ваше действие"}
SUN_RU = {"ok": "сходится", "warn": "сомнительно", "fail": "не сходится", "none": "нет данных"}
SOURCE_RU = {"exif": "GPS из метаданных", "streetclip": "гипотеза StreetCLIP",
             "geoclip": "координаты GeoCLIP", "manual": "точка, подтверждённая вручную",
             "landmark": "распознанный ориентир", "city": "центр города, указанный вручную"}

# ---------- адрес ----------
def reverse_geocode(lat, lon, lang="ru", url=NOMINATIM, timeout=15) -> dict:
    """Адрес по координатам через Nominatim (OpenStreetMap). Публичный сервер: не чаще 1 запроса в секунду."""
    log.info("адрес по координатам %.5f, %.5f", lat, lon)
    nominatim.throttle()
    r = requests.get(url, params={"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": 18,
                                  "accept-language": lang},
                     headers={"User-Agent": "GRASINT/1.0 (personal research tool)"}, timeout=timeout)
    r.raise_for_status()
    d = r.json()
    if "error" in d:
        raise RuntimeError(d["error"])
    a = d.get("address", {})
    return {"text": d.get("display_name", ""), "country": a.get("country", ""),
            "city": a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or "",
            "road": a.get("road", ""), "lat": lat, "lon": lon}


# ---------- общие выборки ----------
def summary(state: dict) -> dict:
    ex = state.get("exif") or {}
    clip = state.get("clip") or {}
    pt = state.get("point") or {}
    hyp = pt.get("hyp")
    p_top = None
    if hyp is not None and clip.get("places") and hyp < len(clip["places"]):
        p_top = clip["places"][hyp]["p"]
    cam = next((v for k, v in ex.get("summary", []) if k == "Камера"), "")
    taken = next((v for k, v in ex.get("summary", []) if k == "Дата съёмки"), "")
    return {
        "file": state.get("name", ""), "created": state.get("created", ""), "source": pt.get("source", ""),
        "lat": pt.get("lat"), "lon": pt.get("lon"), "label": pt.get("label", ""), "p": p_top,
        "has_gps": bool(ex.get("gps")), "camera": cam, "taken": taken,
        "sun": (state.get("sun") or {}).get("status", ""), "address": (state.get("address") or {}).get("text", ""),
    }


def _links(lat, lon):
    return [("OpenStreetMap", osm.osm_url(lat, lon)), ("Google Maps", osm.gmaps_url(lat, lon)),
            ("Street View", osm.streetview_url(lat, lon))]


# ---------- CSV / KML ----------
def _csv_cell(value):
    """Текст из интернета не должен выполняться как формула при открытии CSV в Excel."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def csv_text(states) -> str:
    cols = ["file", "created", "source", "lat", "lon", "label", "p", "has_gps", "camera", "taken", "sun", "address"]
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Файл", "Анализ", "Источник точки", "Широта", "Долгота", "Место", "Вероятность модели", "GPS в файле",
                "Камера", "Дата съёмки", "SunCalc", "Адрес"])
    for st in states:
        s = summary(st)
        s["source"] = SOURCE_RU.get(s["source"], s["source"])
        s["p"] = f"{s['p'] * 100:.0f}%" if s["p"] is not None else ""
        s["has_gps"] = "да" if s["has_gps"] else "нет"
        s["sun"] = SUN_RU.get(s["sun"], "")
        w.writerow([_csv_cell(s[c] if s[c] is not None else "") for c in cols])
    return buf.getvalue()


def kml_text(states) -> str:
    marks = []
    for st in states:
        s = summary(st)
        if s["lat"] is None:
            continue
        desc = [SOURCE_RU.get(s["source"], s["source"]), s["label"]]
        if s["p"] is not None:
            desc.append(f"вероятность модели {s['p'] * 100:.0f}%")
        if s["sun"]:
            desc.append(f"SunCalc: {SUN_RU.get(s['sun'], '')}")
        if s["address"]:
            desc.append(s["address"])
        marks.append(f"  <Placemark>\n    <name>{escape(s['file'])}</name>\n"
                     f"    <description>{escape(' · '.join(x for x in desc if x))}</description>\n"
                     f"    <Point><coordinates>{s['lon']:.6f},{s['lat']:.6f},0</coordinates></Point>\n  </Placemark>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2">\n<Document>\n'
            '  <name>GRASINT</name>\n' + "\n".join(marks) + "\n</Document>\n</kml>\n")


# ---------- HTML-отчёт ----------
_CSS = """body{font:15px/1.5 system-ui,Segoe UI,sans-serif;max-width:860px;margin:32px auto;padding:0 20px;color:#1c2230;background:#f6f7fa}
h1{font-size:26px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px}.muted{color:#6b7488;font-size:13px}
.card{background:#fff;border:1px solid #e1e5ee;border-radius:12px;padding:16px 20px;margin:12px 0}
.big{font-size:22px;font-weight:700}.ok{color:#15803d}.warn{color:#b45309}.fail{color:#b91c1c}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:6px 10px;border-bottom:1px solid #eef0f5;font-size:14px;vertical-align:top}
th{color:#6b7488;font-weight:600;width:200px}img.thumb{max-width:100%;max-height:300px;border-radius:10px;border:1px solid #e1e5ee}
a{color:#2f5bd8}code{background:#eef0f5;padding:1px 5px;border-radius:4px}"""


def _thumb_b64(path, side=640):
    try:
        im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        im.thumbnail((side, side))
        b = io.BytesIO()
        im.save(b, "JPEG", quality=82)
        return base64.b64encode(b.getvalue()).decode()
    except Exception:  # noqa: BLE001
        return ""


def _rows(pairs):
    return "<table>" + "".join(f"<tr><th>{html.escape(str(a))}</th><td>{html.escape(str(b))}</td></tr>" for a, b in pairs) + "</table>"


def html_report(state: dict) -> str:
    e = html.escape
    s = summary(state)
    ex = state.get("exif") or {}
    out = [f"<!doctype html><html lang='ru'><head><meta charset='utf-8'><title>GRASINT — {e(s['file'])}</title>"
           f"<style>{_CSS}</style></head><body>",
           f"<h1>{e(s['file'])}</h1><div class='muted'>Анализ от {e(s['created'].replace('T', ' '))} · GRASINT</div>"]
    b64 = _thumb_b64(state.get("file", ""))
    if b64:
        out.append(f"<p><img class='thumb' src='data:image/jpeg;base64,{b64}'></p>")

    # вывод
    out.append("<div class='card'>")
    if s["lat"] is not None:
        out.append(f"<div class='big'>{s['lat']:.6f}, {s['lon']:.6f}</div>")
        out.append(f"<div>{e(SOURCE_RU.get(s['source'], s['source']))}: {e(s['label'])}"
                   + (f" · вероятность модели {s['p'] * 100:.0f}%" if s["p"] is not None else "") + "</div>")
        if s["address"]:
            out.append(f"<div class='muted'>{e(s['address'])}</div>")
        out.append("<div>" + " · ".join(f"<a href='{u}'>{n}</a>" for n, u in _links(s["lat"], s["lon"])) + "</div>")
    else:
        out.append("<div class='big'>Место не определено</div>")
    sun = state.get("sun")
    if sun:
        cls = {"ok": "ok", "warn": "warn", "fail": "fail"}.get(sun.get("status"), "muted")
        out.append(f"<div class='{cls}'>SunCalc: {e(sun.get('headline') or sun.get('status') or '—')}</div>")
    out.append("</div>")

    out.append("<h2>Ход проверки</h2><div class='card'>" + _rows(
        [(f"{i}. {t}", f"{STATUS_RU.get(st['status'], st['status'])}" + (f" — {st['text']}" if st["text"] else ""))
         for i, (t, st) in enumerate(zip(["ExifTool", "GeoCLIP", "Карта", "SunCalc"], state.get("steps", []), strict=False))]) + "</div>")

    if ex:
        out.append("<h2>Метаданные (ExifTool)</h2><div class='card'>")
        g = ex.get("gps")
        rows = [("GPS", f"{g['lat']:.6f}, {g['lon']:.6f}" if g else "не найден")] + [tuple(r) for r in ex.get("summary", [])]
        rows += [(k, v) for k, v in ex.get("place_tags", [])]
        out.append(_rows(rows))
        for n in ex.get("notes", []):
            out.append(f"<div class='muted'>• {e(n)}</div>")
        out.append("</div>")

    clip = state.get("clip")
    if clip and clip.get("places"):
        rej = set(state.get("rejected", []))
        ap = (state.get("hints_applied") or {}).get("parts")
        out.append("<h2>Гипотезы GeoCLIP</h2><div class='card'>")
        if ap:
            out.append(f"<div class='muted'>Применены подсказки: {e(', '.join(ap))}</div>")
        out.append("<table><tr><th>Место</th><th>Вероятность</th><th>Статус</th></tr>")
        for i, p in enumerate(clip["places"]):
            out.append(f"<tr><td>{e(p.get('city') or p.get('label') or '—')}, {e(p.get('country') or '')}</td><td>{float(p.get('p') or 0) * 100:.0f}%</td>"
                       f"<td>{'отклонена проверкой SunCalc' if i in rej else ''}</td></tr>")
        out.append("</table><div class='muted'>Проценты — оценка модели, а не гарантия.</div></div>")

    o = state.get("ocr")
    if o and o.get("items"):
        out.append("<h2>Надписи на фото</h2><div class='card'>" + _rows([(f"{int(i['conf'] * 100)}%", i["text"]) for i in o["items"][:20]]))
        if o.get("hits"):
            out.append("<div class='muted'>Совпадения в OSM:</div>" + _rows(
                [(h["token"], f"{h['label']} ({h['kind']}), {h['dist_m']} м от гипотезы") for h in o["hits"][:15]]))
        out.append("</div>")

    if sun:
        out.append("<h2>Проверка SunCalc</h2><div class='card'>")
        out.append(f"<div class='big'>{e(sun.get('headline') or '—')}</div>")
        if sun.get("when") and sun.get("lat") is not None and sun.get("lon") is not None:
            out.append(f"<div class='muted'>{e(str(sun['when']))} · {float(sun['lat']):.5f}, {float(sun['lon']):.5f}</div>")
        for ln in sun.get("lines") or []:
            out.append(f"<div>{e(ln)}</div>")
        out.append("</div>")

    out.append("<p class='muted'>Отчёт сформирован GRASINT "
               f"{datetime.now():%Y-%m-%d %H:%M}. Оценки нейросети и проверка по тени не являются доказательством.</p></body></html>")
    return "\n".join(out)


# ---------- сохранение ----------
def _name(stem: str, ext: str) -> Path:
    # имя приходит из имени файла/истории: убираем разделители пути и недопустимые символы
    safe = re.sub(r"[^\w.-]+", "_", str(stem)).strip("._")[:80] or "report"
    return REPORTS_DIR / f"{safe}{ext}"


def save_report(state: dict) -> Path:
    f = _name(state.get("id") or state.get("name") or "report", ".html")
    f.write_text(html_report(state), encoding="utf-8")
    log.info("отчёт сохранён: %s", f)
    return f


def save_kml(states, stem: str = None) -> Path:
    f = _name(stem or f"grasint_{datetime.now():%Y%m%d_%H%M%S}", ".kml")
    f.write_text(kml_text(states), encoding="utf-8")
    log.info("KML сохранён: %s (%d записей)", f, len(states))
    return f


def save_csv(states, stem: str = None) -> Path:
    f = _name(stem or f"grasint_{datetime.now():%Y%m%d_%H%M%S}", ".csv")
    f.write_text(csv_text(states), encoding="utf-8-sig")  # BOM — чтобы Excel открыл кириллицу
    log.info("CSV сохранён: %s (%d записей)", f, len(states))
    return f


# ---------- мульти-фото ----------
def investigation_html(states, clusters, notes="") -> str:
    """HTML-отчёт по нескольким фото: кластеры, фото, заметки."""
    e = html.escape
    out = ["<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
           f"<title>GRASINT — расследование</title><style>{_CSS}</style></head><body>",
           "<h1>GRASINT — расследование</h1>",
           f"<div class='muted'>Фото: {len(states)} · кластеров: {len(clusters)} · "
           f"отчёт от {datetime.now():%Y-%m-%d %H:%M}</div>"]
    if notes.strip():
        out.append("<h2>Заметки</h2><div class='card'>" + e(notes.strip()).replace("\n", "<br>") + "</div>")
    out.append("<h2>Кластеры</h2>")
    if not clusters:
        out.append("<div class='card'>Общих кандидатов не найдено.</div>")
    for i, c in enumerate(clusters, 1):
        out.append("<div class='card'>"
                   f"<div class='big'>{i}. {e(c.get('label') or 'кандидат')}</div>"
                   f"<div>{c['lat']:.5f}, {c['lon']:.5f}</div>"
                   f"<div class='muted'>фото: {c.get('photos', 0)} · вес: {c.get('score', 0):.2f} · "
                   f"разброс: {c.get('spread_km', 0):.0f} км · {e(', '.join(c.get('sources') or []))}</div>"
                   f"<div><a href='https://www.openstreetmap.org/?mlat={c['lat']:.5f}&mlon={c['lon']:.5f}#map=12/"
                   f"{c['lat']:.5f}/{c['lon']:.5f}'>OpenStreetMap</a></div></div>")
    out.append("<h2>По фото</h2><div class='card'><table><tr><th>Фото</th><th>Точка</th><th>Источник</th></tr>")
    for st in states:
        pt = st.get("point") or {}
        label = pt.get("label") or "—"
        if pt.get("lat") is not None:
            label += f" ({pt['lat']:.5f}, {pt['lon']:.5f})"
        out.append(f"<tr><td>{e(st.get('name', ''))}</td><td>{e(label)}</td>"
                   f"<td>{e(pt.get('source', ''))}</td></tr>")
    out.append("</table></div>")
    out.append("<p class='muted'>Кластеры — подсказка, а не доказательство. Проверяйте улицу, тени и источники.</p>")
    out.append("</body></html>")
    return "\n".join(out)


def save_investigation(states, clusters, notes="") -> Path:
    f = _name(f"grasint_investigation_{datetime.now():%Y%m%d_%H%M%S}", ".html")
    f.write_text(investigation_html(states, clusters, notes), encoding="utf-8")
    log.info("отчёт расследования сохранён: %s", f)
    return f
