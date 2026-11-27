"""Сетевой журнал: запоминает все исходящие запросы приложения для вкладки «Логи»."""
import time
from urllib.parse import urlparse

import requests

from . import netlog

_orig = requests.sessions.Session.request


def _guarded(self, method, url, *a, **k):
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
