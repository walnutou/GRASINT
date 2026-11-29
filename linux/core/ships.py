"""Суда рядом по AISStream (WebSocket).

AISStream отдаёт поток AIS в реальном времени: подписываемся на прямоугольник
вокруг точки, слушаем несколько секунд и собираем суда с координатами, курсом,
скоростью и названием. Это подтверждает береговую/портовую точку, а не ищет
место по фото.
"""
from __future__ import annotations

import json
import math
import time

from . import logbus

log = logbus.get("ships")
URL = "wss://stream.aisstream.io/v0/stream"


class ShipError(RuntimeError):
    pass


def available() -> bool:
    try:
        import websocket  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _dist_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def _kind(code) -> str:
    try:
        c = int(code)
    except (TypeError, ValueError):
        return ""
    if 70 <= c <= 79:
        return "грузовое"
    if 60 <= c <= 69:
        return "пассажирское"
    if 80 <= c <= 89:
        return "танкер"
    if 30 <= c <= 39:
        return "рыболовное"
    if c in (31, 32, 52):
        return "буксир"
    if 40 <= c <= 49:
        return "скоростное"
    return ""


def collect(lat: float, lon: float, radius_km: float = 20.0, seconds: int = 12,
            key: str = "", cancel=None, progress=None) -> dict:
    """Слушает AIS ``seconds`` секунд и возвращает суда в радиусе.

    progress(msg, frac) — необязательный колбэк. cancel — Event с .is_set().
    """
    key = str(key or "").strip()
    if not key:
        raise ShipError("Нет ключа AISStream (Настройки → Ключи API).")
    if not available():
        raise ShipError("Нет пакета websocket-client: pip install websocket-client")

    import websocket

    def say(msg, frac=None):
        if progress:
            try:
                progress(msg, frac)
            except Exception:  # noqa: BLE001
                pass

    dlat = max(0.05, float(radius_km) / 111.0)
    dlon = max(0.05, float(radius_km) / (111.0 * max(0.2, math.cos(math.radians(lat)))))
    bbox = [[lat - dlat, lon - dlon], [lat + dlat, lon + dlon]]
    sub = {
        "APIKey": key,
        "BoundingBoxes": [bbox],
        "FilterMessageTypes": ["PositionReport", "ShipStaticData", "StaticDataReport"],
    }
    say("Подключаюсь к AISStream…", 0.05)
    try:
        ws = websocket.create_connection(URL, timeout=15)
    except Exception as e:  # noqa: BLE001
        raise ShipError(f"нет связи с AISStream: {e}") from e

    vessels: dict[str, dict] = {}
    deadline = time.time() + max(3, int(seconds))
    try:
        ws.send(json.dumps(sub))
        ws.settimeout(2.0)
        while time.time() < deadline:
            if cancel is not None and cancel.is_set():
                break
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except Exception as e:  # noqa: BLE001
                raise ShipError(f"AISStream оборвал связь: {e}") from e
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            typ = str(msg.get("MessageType") or "")
            meta = msg.get("MetaData") or {}
            body = msg.get("Message") or {}
            mmsi = str(meta.get("MMSI") or "").strip()
            if not mmsi:
                continue
            name = str(meta.get("ShipName") or "").strip()
            item = vessels.setdefault(mmsi, {"mmsi": mmsi, "name": "", "kind": "",
                                             "lat": None, "lon": None, "sog": None,
                                             "cog": None, "callsign": "", "destination": ""})
            if name:
                item["name"] = name
            if typ == "PositionReport":
                pr = body.get("PositionReport") or {}
                try:
                    item["lat"] = float(pr.get("Latitude"))
                    item["lon"] = float(pr.get("Longitude"))
                except (TypeError, ValueError):
                    continue
                for src, dst in (("Sog", "sog"), ("Cog", "cog")):
                    try:
                        item[dst] = round(float(pr.get(src)), 1)
                    except (TypeError, ValueError):
                        pass
            elif typ == "ShipStaticData":
                sd = body.get("ShipStaticData") or {}
                item["name"] = item["name"] or str(sd.get("Name") or "").strip()
                item["callsign"] = str(sd.get("CallSign") or "").strip()
                item["destination"] = str(sd.get("Destination") or "").strip()
                item["kind"] = item["kind"] or _kind(sd.get("Type"))
            elif typ == "StaticDataReport":
                rep = body.get("StaticDataReport") or {}
                a = rep.get("ReportA") or {}
                b = rep.get("ReportB") or {}
                item["name"] = item["name"] or str(a.get("Name") or b.get("Name") or "").strip()
                item["callsign"] = item["callsign"] or str(b.get("CallSign") or "").strip()
                item["kind"] = item["kind"] or _kind(b.get("ShipType"))
        say("Разбираю…", 0.9)
    finally:
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass

    items = []
    for v in vessels.values():
        if v.get("lat") is None or v.get("lon") is None:
            continue
        d = _dist_km(lat, lon, v["lat"], v["lon"])
        if d <= float(radius_km):
            items.append({**v, "dist_km": round(d, 1)})
    items.sort(key=lambda x: x["dist_km"])
    log.info("AIS: %d судов в %.0f км за %d с", len(items), radius_km, seconds)
    return {"ok": True, "items": items,
            "summary": f"Суда рядом: {len(items)}" if items else "Судов рядом не слышно",
            "seconds": seconds, "radius_km": radius_km}
