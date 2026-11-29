"""Сетевые настройки: зеркало Hugging Face, прокси и расположение локальной модели."""
import os
import socket
from urllib.parse import urlparse

from . import logbus
from .paths import BASE_DIR

# Кэш Hugging Face лежит в релизе; головы .pt распаковываются отдельно.
DEFAULT_MODEL_DIR = BASE_DIR / "models" / "StreetCLIP"
WEIGHTS = ("model.safetensors", "pytorch_model.bin")
_applied: set[str] = set()
_original: dict[str, str | None] = {}


def _proxy_alive(p: str) -> bool:
    """Прокси может быть выключен, а настройка осталась — тогда все запросы падают."""
    try:
        u = urlparse(p if "://" in p else "http://" + p)
        if not u.hostname:
            return False
        port = u.port or (443 if u.scheme == "https" else 80)
        with socket.create_connection((u.hostname, port), timeout=1.2):
            return True
    except OSError:
        return False


def proxy_env(cfg: dict) -> dict:
    p = (cfg.get("proxy") or "").strip()
    if not p:
        return {}
    if p.lower() in ("direct", "none", "нет"):  # не использовать системный прокси
        return {"GRASINT_DIRECT": "1", "NO_PROXY": "*", "no_proxy": "*"}
    if "://" not in p:
        p = "http://" + p
    if not _proxy_alive(p):
        logbus.get("netcfg").warning("прокси %s недоступен — работаю напрямую", p)
        return {"GRASINT_DIRECT": "1", "NO_PROXY": "*", "no_proxy": "*"}
    return {"HTTP_PROXY": p, "HTTPS_PROXY": p, "http_proxy": p, "https_proxy": p}


def apply(cfg: dict):
    """Прокси действует и на сам процесс (Overpass, Mapillary, Nominatim, скачивание моделей OCR).
    При смене настроек возвращает прежние значения, а не копит переменные от старого прокси."""
    env = proxy_env(cfg)
    for k in _applied - set(env):
        old = _original.get(k)
        if old is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = old
    for k, v in env.items():
        if k not in _applied:
            _original[k] = os.environ.get(k)
        os.environ[k] = v
    _applied.clear()
    _applied.update(env)


def model_dir(cfg: dict):
    from pathlib import Path

    d = (cfg.get("model_dir") or "").strip()
    return Path(d) if d else DEFAULT_MODEL_DIR


def local_model_ready(path) -> bool:
    from pathlib import Path

    path = Path(path)
    return (path / "config.json").exists() and any((path / w).exists() for w in WEIGHTS) \
        and not list(path.glob("*.part"))
