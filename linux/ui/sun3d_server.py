"""Локальный сервер 3D-просмотра солнца (обход CORS для OSM)."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
STREETS = ROOT / "assets" / "streets-gl"
if not STREETS.is_dir():
    # Windows build script copies the assets into windows/assets; source runs
    # can reuse the single copy from linux/assets.
    _alt = ROOT.parent / "assets" / "streets-gl"
    if _alt.is_dir():
        STREETS = _alt
_streets = None
_lock = threading.Lock()
# Один активный город: пока карта открыта, её данные живут в памяти браузера.
# При смене города версия растёт — обёртка выгружает старый iframe целиком.
_city = {"version": 0, "lat": 55.751244, "lon": 37.618423, "name": "Москва"}
_city_names: dict[tuple[float, float], str] = {}

# Overpass отдаёт дома для 3D-карты. С российских провайдеров
# overpass-api.de нередко закрыт (406/таймаут), поэтому локальный сервер
# сам перебирает зеркала: браузеру CORS и блокировки уже не мешают.
_OVERPASS = (
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.osm.ch/api/interpreter",
)
_ov_cache: dict[str, bytes] = {}
_ov_lock = threading.Lock()
_ov_bbox = re.compile(r"\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,"
                      r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)")


def _overpass_query(raw: bytes) -> bytes:
    """Упростить запрос Streets GL до того, что понимают все зеркала.

    Оригинал использует regex по ключам и ``building:part`` — старые сборки
    Overpass (например, зеркало mail.ru) на них отвечают 400. Домов и их
    координат достаточно, чтобы город отрисовался.
    """
    text = raw.decode("utf-8", "replace")
    m = _ov_bbox.search(text)
    if not m:
        return raw
    box = ",".join(m.groups())
    return (
        "[out:json][timeout:60];\n(\n"
        f'  way["building"]({box});\n'
        f'  relation["building"]({box});\n'
        ");\nout body;\n>;\nout skel qt;\n"
    ).encode("utf-8")


def _overpass(query: bytes) -> bytes:
    """Запрос к Overpass с перебором зеркал и кэшем готовых тайлов."""
    q = _overpass_query(bytes(query or b"").strip())
    if not q:
        return b'{"elements":[]}'
    key = hashlib.sha1(q).hexdigest()
    with _ov_lock:
        hit = _ov_cache.get(key)
    if hit is not None:
        return hit
    headers = {
        "User-Agent": "GRASINT/1.0.4 (3D map; https://github.com/walnutou/GRASINT)",
        "Accept": "application/json",
    }
    for url in _OVERPASS:
        try:
            res = requests.post(url, data=q, headers=headers, timeout=(4, 45))
        except requests.RequestException:
            continue
        body = res.content
        if res.status_code == 200 and b'"elements"' in body:
            with _ov_lock:
                if len(_ov_cache) > 128:
                    _ov_cache.clear()
                _ov_cache[key] = body
            return body
    # Пустой ответ лучше ошибки: страница не крутит бесконечные повторы.
    return b'{"elements":[]}'


def _reverse_name(lat: float, lon: float) -> str:
    """Название города по координатам. Кэш только на текущий процесс."""
    key = (round(lat, 2), round(lon, 2))
    if key in _city_names:
        return _city_names[key]
    try:
        r = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"format": "jsonv2", "lat": lat, "lon": lon, "zoom": 10,
                    "accept-language": "ru"},
            headers={"User-Agent": "GRASINT/3D"}, timeout=6)
        r.raise_for_status()
        addr = (r.json() or {}).get("address") or {}
        name = ""
        for key_name in ("city", "town", "village", "hamlet", "municipality",
                         "county", "state"):
            if addr.get(key_name):
                name = str(addr[key_name])
                break
        for prefix in ("городской округ ", "муниципальный округ ",
                       "городское поселение ", "сельское поселение "):
            if name.lower().startswith(prefix):
                name = name[len(prefix):]
                break
        name = name.strip()
        if name:
            _city_names[key] = name
        return name
    except Exception:  # noqa: BLE001
        return ""


def _resolve_city_name(version: int, lat: float, lon: float) -> None:
    name = _reverse_name(lat, lon)
    if not name:
        return
    with _lock:
        # Название уточняем без смены версии: карту перезагружать не нужно.
        if int(_city["version"]) == int(version):
            _city["name"] = name


def current_city() -> dict:
    with _lock:
        return dict(_city)


def _set_city(lat: float | None, lon: float | None, name: str = "") -> dict:
    with _lock:
        try:
            la = float(lat) if lat is not None else float(_city["lat"])
            lo = float(lon) if lon is not None else float(_city["lon"])
        except (TypeError, ValueError):
            la, lo = float(_city["lat"]), float(_city["lon"])
        nm = str(name or "").strip()
        old_lat, old_lon = float(_city["lat"]), float(_city["lon"])
        old_name = str(_city.get("name") or "")
        moved = abs(la - old_lat) + abs(lo - old_lon)
        same_coords = round(la, 4) == round(old_lat, 4) and round(lo, 4) == round(old_lon, 4)
        # Старое название нельзя тащить в другой город. Если точка уехала далеко
        # и подпись совпала с прошлым городом — показываем «3D город», пока
        # обратный геокодер не вернёт настоящее имя.
        stale = moved > 0.15 and (not nm or nm == old_name)
        final_name = "" if stale else (nm or old_name)
        if not same_coords:
            _city.update(version=int(_city["version"]) + 1, lat=la, lon=lo,
                         name=final_name)
            if moved > 0.02 or not final_name:
                threading.Thread(target=_resolve_city_name,
                                 args=(int(_city["version"]), la, lo),
                                 daemon=True, name="city-name").start()
        elif nm and nm != old_name:
            # Название уточнили без переезда — карту перезагружать не нужно.
            _city["name"] = nm
        return dict(_city)


class _StreetsHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STREETS), **kwargs)

    def log_message(self, *_args):
        pass

    def _send_json(self, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        if urlparse(self.path).path == "/overpass":
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_error(404)

    def do_POST(self):
        if urlparse(self.path).path == "/overpass":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            query = self.rfile.read(length) if length > 0 else b""
            self._send_json(_overpass(query))
            return
        self.send_error(405)

    def end_headers(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html", "/map.html", "/api/city", "/open-gpu", "/open-best") \
                or path.endswith((".js", ".css", ".json")):
            self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()

    def do_GET(self):
        if urlparse(self.path).path == "/overpass":
            qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            self._send_json(_overpass((qs.get("data") or [""])[0].encode("utf-8")))
            return
        if urlparse(self.path).path in ("/open-gpu", "/open-best"):
            try:
                from tools import map_browser
                q = parse_qs(urlparse(self.path).query)
                quality = (q.get("quality") or [""])[0]
                quality = quality if quality in ("low", "high", "minimal", "firefox") else ""
                day = _norm_date((q.get("date") or [""])[0])
                clock = _norm_time((q.get("time") or [""])[0])
                epoch = (q.get("t") or [""])[0]
                port = self.server.server_address[1]
                suffix = _map_query(quality, day, clock, epoch=epoch)
                res = map_browser.open_url(f"http://127.0.0.1:{port}/{suffix}")
                payload = {"opened": bool(res.get("opened")),
                           "browser": res.get("browser", ""),
                           "gpu": res.get("gpu", "")}
            except Exception as exc:  # noqa: BLE001
                payload = {"opened": False, "error": str(exc)}
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if urlparse(self.path).path == "/api/city":
            data = json.dumps(current_city(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        return super().do_GET()


def _norm_date(value: str | None) -> str:
    """Дата из Sun-вкладки: только ГГГГ-ММ-ДД, иначе пусто (текущая дата)."""
    text = str(value or "").strip()
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else ""


def _norm_time(value: str | None) -> str:
    """Время из Sun-вкладки: только ЧЧ:ММ, иначе пусто (текущее время)."""
    text = str(value or "").strip()
    return text if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", text) else ""


def _map_query(quality: str = "", date: str = "", time: str = "",
               extra: dict | None = None, epoch=None) -> str:
    params: dict[str, str] = {}
    if quality:
        params["quality"] = quality
    day, clock = _norm_date(date), _norm_time(time)
    if day:
        params["date"] = day
        if clock:
            params["time"] = clock
    try:
        stamp = int(float(epoch)) if epoch not in (None, "") else 0
    except (TypeError, ValueError):
        stamp = 0
    if stamp > 0:
        # Абсолютный момент: карта не зависит от часового пояса браузера.
        params["t"] = str(stamp)
    if extra:
        params.update({k: str(v) for k, v in extra.items() if v})
    return ("?" + urlencode(params)) if params else ""


def _streets_server() -> ThreadingHTTPServer:
    global _streets
    with _lock:
        if _streets is None:
            srv = ThreadingHTTPServer(("127.0.0.1", 0), _StreetsHandler)
            _streets = srv
            threading.Thread(target=srv.serve_forever, daemon=True, name="streets3d").start()
        return _streets


def streets_url(lat: float | None = None, lon: float | None = None,
                name: str = "", *, date: str = "", time: str = "",
                epoch=None, quality: str = "high") -> str:
    """URL обёртки. Внутри неё живёт ровно один iframe текущего города.

    ``date``/``time`` попадают в адрес карты: солнце и тени считаются
    на выбранный момент, а не на «сейчас». ``epoch`` (мс) фиксирует
    момент точно, без оглядки на часовой пояс браузера.
    """
    if lat is not None or lon is not None or name:
        _set_city(lat, lon, name)
    srv = _streets_server()
    port = srv.server_address[1]
    return f"http://127.0.0.1:{port}/" + _map_query(quality, date, time, epoch=epoch)


def open_streets(lat: float | None = None, lon: float | None = None,
                 name: str = "", *, date: str = "", time: str = "",
                 epoch=None) -> bool:
    if not (STREETS / "index.html").is_file():
        return False
    # Карта открывается во встроенном Chromium в полном качестве: он
    # справляется без ручной оптимизации. Координаты, дата и время
    # передаются в URL, поэтому карта сразу показывает нужный момент.
    url = streets_url(lat, lon, name, date=date, time=time, epoch=epoch,
                      quality="high")
    # Автоматически выбираем лучший браузер и GPU-настройки для системы.
    try:
        from tools import map_browser
        if map_browser.open_url(url).get("opened"):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        webbrowser.open(url)
        return True
    except Exception:  # noqa: BLE001
        return False
