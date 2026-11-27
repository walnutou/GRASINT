"""Журнал исходящих запросов: что, куда и когда ушло.

Нужен, чтобы видеть, какие данные покидают машину: адрес запроса (без
параметров с токенами), хост, код ответа и время. Пишется в
~/.cache/GRASINT/netlog.jsonl, последние записи читает вкладка «Логи».
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from . import logbus

log = logbus.get("netlog")

PATH = Path.home() / ".cache" / "GRASINT" / "netlog.jsonl"
MAX_LINES = 2000
ENABLED = True

_SECRET = re.compile(r"(?i)((?:access_token|api[_-]?key|token|key)=)[^&\s]+")


def _clean(url: str) -> tuple[str, str]:
    try:
        p = urlparse(str(url))
        host = (p.hostname or "").lower()
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        path = _SECRET.sub(lambda m: m.group(1) + "***", path)
        return host, path[:300]
    except ValueError:
        return "", str(url)[:300]


def record(method: str, url: str, status: int | str = "", ms: float = 0.0,
           error: str = "") -> None:
    if not ENABLED:
        return
    host, path = _clean(url)
    row = {"t": round(time.time(), 3), "method": str(method or "GET").upper(),
           "host": host, "path": path, "status": status,
           "ms": round(float(ms or 0.0), 1), "error": str(error or "")[:200]}
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        with PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as e:  # noqa: BLE001
        log.debug("журнал сети не записан: %s", e)


def _trim() -> None:
    try:
        lines = PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) <= MAX_LINES:
        return
    try:
        PATH.write_text("\n".join(lines[-MAX_LINES:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def recent(n: int = 200) -> list[dict]:
    _trim()
    try:
        lines = PATH.read_text(encoding="utf-8").splitlines()[-int(n):]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def stats() -> dict:
    rows = recent(MAX_LINES)
    hosts: dict[str, int] = {}
    errors = 0
    for r in rows:
        hosts[r.get("host") or "?"] = hosts.get(r.get("host") or "?", 0) + 1
        if r.get("error") or str(r.get("status")).startswith(("4", "5")):
            errors += 1
    top = sorted(hosts.items(), key=lambda x: -x[1])[:8]
    return {"total": len(rows), "errors": errors, "hosts": top,
            "file": str(PATH), "enabled": ENABLED}


def clear() -> None:
    try:
        PATH.unlink()
    except OSError:
        pass


def set_enabled(on: bool) -> None:
    global ENABLED
    ENABLED = bool(on)
