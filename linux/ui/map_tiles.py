"""Карта на tkintermapview: тайлы OpenStreetMap отдают «403 Access blocked», если клиент представляется стандартным
«TkinterMapView» (так делает библиотека). Правило OSM: у приложения должен быть собственный User-Agent."""
import threading

UA = "GRASINT/1.0 (personal research tool)"
_lock = threading.Lock()


def install():
    """Подменяет requests внутри tkintermapview: каждый запрос тайла уходит с нашим User-Agent и таймаутом.
    Вызывается до создания карты; повторный вызов ничего не делает."""
    with _lock:
        try:
            import tkintermapview.map_widget as mw
        except Exception:  # noqa: BLE001
            return False
        if getattr(mw, "_gt_tiles_patched", False):
            return True
        real = mw.requests

        class _Requests:
            def __getattr__(self, name):
                return getattr(real, name)

            @staticmethod
            def get(url, *args, **kwargs):
                headers = dict(kwargs.pop("headers", None) or {})
                headers["User-Agent"] = UA
                kwargs.setdefault("timeout", 15)
                return real.get(url, *args, headers=headers, **kwargs)

        mw.requests = _Requests()
        mw._gt_tiles_patched = True
        return True


def make_map(parent, **kwargs):
    """TkinterMapView с исправленными тайлами. ImportError, если tkintermapview не установлен."""
    import tkintermapview

    install()
    return tkintermapview.TkinterMapView(parent, **kwargs)
