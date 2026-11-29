"""Логи: пишутся в файл logs/grasint.log и одновременно уходят в очередь для вкладки «Логи»."""
import logging
import queue
import re
import time
from logging.handlers import RotatingFileHandler

from .paths import LOG_DIR

ui_queue: "queue.Queue[tuple]" = queue.Queue()
_configured = False
ENABLED = True  # «Вести логи» в настройках: выключено — ничего не пишется ни в файл, ни во вкладку «Логи»


_SECRET = re.compile(r"(?i)((?:access_token|api[_-]?key|token|key)=)[^&\s'\"]+|((?:Authorization|x-windy-api-key)['\"]?\s*[:=]\s*['\"]?)(?:(?:OAuth|Bearer|Basic)\s+)?[^\s'\",]+")
_AI_NAMES = (
    "CLIP ViT-L/14", "CLIP + SigLIP2", "Grounding DINO", "SAM 2",
    "GeoCLIP", "MegaLoc", "GeoRSCLIP", "StreetCLIP", "SigLIP2", "SigLIP",
    "SegFormer", "EasyOCR", "PlantNet", "OWL-ViT", "Tesseract", "CLIP",
)
_SOURCE_ALIASES = {
    "geo.geoclip": "geo.model", "geo.matcher": "geo.model", "geo.satscan": "geo.model",
    "geo.ocr": "geo.model", "geo.weather_photo": "geo.model", "geo.plant_auto": "geo.model",
    "geo.street_search": "geo.model", "geo.web_search": "geo.model", "geo.mount_seg": "geo.model",
    "geo.peaks": "geo.model", "geo.struct_detect": "geo.model", "geo.terrain": "geo.model",
    "geo.infra_vision": "geo.model", "geo.landmark_loc": "geo.model",
}
LOG_NAME = "grasint.log"
_LEGACY_LOG_NAME = "geotrace.log"  # имя до переименования GeoTrace → GRASINT


def _migrate_legacy_logs() -> None:
    """Один раз переименовывает старые логи, чтобы история не потерялась при обновлении."""
    old = LOG_DIR / _LEGACY_LOG_NAME
    new = LOG_DIR / LOG_NAME
    if old.exists() and not new.exists():
        try:
            old.replace(new)
        except OSError:
            pass
    for f in LOG_DIR.glob(_LEGACY_LOG_NAME + ".*"):
        target = LOG_DIR / (LOG_NAME + f.name[len(_LEGACY_LOG_NAME):])
        if not target.exists():
            try:
                f.replace(target)
            except OSError:
                pass


def redact(text: str) -> str:
    """Прячет ключи, токены и названия внутренних ИИ-модулей в логах и интерфейсе."""
    out = _SECRET.sub(lambda m: (m.group(1) or m.group(2)) + "***", str(text))
    for name in _AI_NAMES:
        out = out.replace(name, "ИИ-модуль")
    return out


class _NameGate(logging.Filter):
    """Обобщает имена подсистем, чтобы в логах не было точных названий моделей."""
    def filter(self, record: logging.LogRecord) -> bool:
        record.name = _SOURCE_ALIASES.get(record.name, record.name)
        return True


class _Gate(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if ENABLED:
            try:
                record.msg, record.args = redact(record.getMessage()), None
            except Exception:  # noqa: BLE001
                pass
        return ENABLED


class _QueueHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = redact(record.getMessage())
            if record.exc_info:
                msg += "\n" + logging.Formatter().formatException(record.exc_info)
            ui_queue.put_nowait((record.created, record.levelname, record.name.replace("geo.", ""), msg))
        except Exception:  # noqa: BLE001
            pass


def setup() -> logging.Logger:
    global _configured
    root = logging.getLogger("geo")
    if _configured:
        return root
    root.setLevel(logging.DEBUG)
    root.propagate = False
    _migrate_legacy_logs()
    fh = RotatingFileHandler(LOG_DIR / LOG_NAME, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"))
    qh = _QueueHandler()
    for h in (fh, qh):
        h.addFilter(_Gate())
        h.addFilter(_NameGate())
        root.addHandler(h)
    _configured = True
    return root


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"geo.{name}")


def set_enabled(on: bool):
    global ENABLED
    ENABLED = bool(on)


def prune(days: int = 0) -> int:
    """Удаляет строки логов старше N дней. 0 — не трогать."""
    days = int(days or 0)
    if days <= 0:
        return 0
    cutoff = time.time() - days * 86400

    def keep(line: str) -> bool:
        try:
            from datetime import datetime
            ts = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").timestamp()
            return ts >= cutoff
        except Exception:  # noqa: BLE001 — строка без даты остаётся
            return True

    removed = 0
    active = None
    for h in logging.getLogger("geo").handlers:
        if isinstance(h, RotatingFileHandler):
            active = h
            break
    if active is not None:
        active.acquire()
        try:
            active.flush()
            path = LOG_DIR / LOG_NAME
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            except OSError:
                lines = []
            kept = [line for line in lines if keep(line)]
            if len(kept) != len(lines):
                active.stream.seek(0)
                active.stream.truncate()
                active.stream.write("".join(kept))
                active.stream.flush()
                removed += len(lines) - len(kept)
        except (OSError, ValueError):
            pass
        finally:
            active.release()
    for f in LOG_DIR.glob(LOG_NAME + ".*"):
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            kept = [line for line in lines if keep(line)]
            if len(kept) != len(lines):
                f.write_text("".join(kept), encoding="utf-8")
                removed += len(lines) - len(kept)
        except OSError:
            pass
    return removed


def clear() -> int:
    """Очищает файл логов (и его архивные части) и очередь вкладки «Логи». Возвращает число удалённых файлов."""
    n = 0
    try:
        while True:
            ui_queue.get_nowait()
    except queue.Empty:
        pass
    for h in logging.getLogger("geo").handlers:
        if isinstance(h, RotatingFileHandler):
            h.acquire()
            try:
                if h.stream is not None:
                    h.stream.seek(0)
                    h.stream.truncate()
            except (OSError, ValueError):
                pass
            finally:
                h.release()
    for f in LOG_DIR.glob(LOG_NAME + ".*"):
        try:
            f.unlink()
            n += 1
        except OSError:
            pass
    return n
