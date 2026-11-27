"""Офлайн-режим: пока он включён, программа не отправляет в интернет ничего (ни координаты, ни слова с фото).

Подменяет requests.Session.request, через который идут все сетевые запросы приложения (включая карту и камеры).
Локальные адреса (127.0.0.1, localhost) разрешены.
"""
import time

import requests
from urllib.parse import urlparse

from . import netlog

_state = {"offline": False, "blocked": 0}
_orig = requests.sessions.Session.request
MESSAGE = "Офлайн-режим: интернет отключён (Настройки → «Режим работы»)"


class OfflineError(requests.ConnectionError):
    pass


def _guarded(self, method, url, *a, **k):
    if _state["offline"]:
        host = (urlparse(str(url)).hostname or "").lower()
        if host not in ("localhost", "127.0.0.1", "::1"):
            _state["blocked"] += 1
            netlog.record(method, url, "offline", 0.0, error="офлайн-режим")
            raise OfflineError(MESSAGE)
    started = time.monotonic()
    try:
        r = _orig(self, method, url, *a, **k)
    except Exception as e:  # noqa: BLE001
        netlog.record(method, url, "", (time.monotonic() - started) * 1000, error=str(e))
        raise
    netlog.record(method, url, getattr(r, "status_code", ""),
                  (time.monotonic() - started) * 1000)
    return r


def install():
    if requests.sessions.Session.request is not _guarded:
        requests.sessions.Session.request = _guarded


def set_offline(on: bool):
    _state["offline"] = bool(on)

