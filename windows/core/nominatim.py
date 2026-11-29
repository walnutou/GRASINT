"""Общий ограничитель запросов к Nominatim (правила OpenStreetMap: не чаще одного запроса в секунду)."""
import threading
import time

_lock = threading.Lock()
_last = 0.0
MIN_INTERVAL = 1.05


def throttle() -> None:
    """Ждёт, если с предыдущего запроса прошло меньше секунды."""
    global _last
    with _lock:
        now = time.monotonic()
        wait = _last + MIN_INTERVAL - now
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()
