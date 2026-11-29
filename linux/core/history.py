"""История анализов: каждый файл сохраняется в history/*.json, включая всё, что нашёл ExifTool.

По желанию история шифруется AES-GCM (ключ — ~/.config/GRASINT/history.key,
права 600). Тогда EXIF, координаты и заметки не лежат на диске открытым
текстом; старые незашифрованные записи продолжают читаться.
"""
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import logbus
from .paths import CONFIG_DIR, HISTORY_DIR

log = logbus.get("history")
_cache: dict = {}
ENABLED = True  # «Сохранять историю» в настройках: выключено — на диск ничего не пишется
ENCRYPT = False  # «Шифровать историю» в настройках
KEY_FILE = CONFIG_DIR / "history.key"


def set_enabled(on: bool):
    global ENABLED
    ENABLED = bool(on)


def set_encryption(on: bool):
    global ENCRYPT
    ENCRYPT = bool(on)


def _key(create: bool = True) -> bytes | None:
    try:
        raw = KEY_FILE.read_bytes()
        if len(raw) == 32:
            return raw
    except OSError:
        pass
    if not create:
        return None
    try:
        raw = os.urandom(32)
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        KEY_FILE.write_bytes(raw)
        os.chmod(KEY_FILE, 0o600)
        return raw
    except OSError as e:
        log.warning("не удалось создать ключ истории: %s", e)
        return None


def _encrypt(text: str) -> bytes | None:
    key = _key()
    if not key:
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = os.urandom(12)
        return b"GSE1" + nonce + AESGCM(key).encrypt(nonce, text.encode("utf-8"), b"grasint-history")
    except Exception as e:  # noqa: BLE001
        log.warning("история не зашифрована: %s", e)
        return None


def _decrypt(blob: bytes) -> str | None:
    key = _key(create=False)
    if not key or len(blob) < 4 + 12 or not blob.startswith(b"GSE1"):
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM(key).decrypt(blob[4:16], blob[16:], b"grasint-history").decode("utf-8")
    except Exception as e:  # noqa: BLE001
        log.warning("история не расшифрована: %s", e)
        return None


def _paths(entry_id: str) -> tuple[Path, Path]:
    return HISTORY_DIR / f"{entry_id}.json", HISTORY_DIR / f"{entry_id}.json.enc"


def encrypt_all() -> int:
    """Перевести уже сохранённые открытые записи в зашифрованные."""
    n = 0
    for f in HISTORY_DIR.glob("*.json"):
        try:
            state = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        blob = _encrypt(json.dumps(state, ensure_ascii=False, indent=1))
        if blob is None:
            continue
        try:
            f.with_suffix(".json.enc").write_bytes(blob)
            f.unlink()
            n += 1
        except OSError:
            log.warning("не удалось зашифровать %s", f.name)
    return n


def new_id(path) -> str:
    stem = re.sub(r"[^\w.-]+", "_", Path(path).stem)[:30]
    return datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + stem


def save(state: dict):
    if not state.get("id"):
        state["id"] = new_id(state.get("file") or state.get("name") or "entry")
    plain, sealed = _paths(state["id"])
    if not ENABLED:
        return None
    tmp = plain.with_suffix(".tmp")
    try:
        text = json.dumps(state, ensure_ascii=False, indent=1)
        blob = _encrypt(text) if ENCRYPT else None
        if blob is not None:
            tmp.write_bytes(blob)
            tmp.replace(sealed)
            plain.unlink(missing_ok=True)
            f = sealed
        else:
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(plain)
            sealed.unlink(missing_ok=True)
            f = plain
    except OSError:
        log.exception("не удалось сохранить историю: %s", state["id"])
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    log.debug("история сохранена: %s", f.name)
    return f


def load(entry_id: str) -> dict:
    plain, sealed = _paths(entry_id)
    if sealed.exists():
        text = _decrypt(sealed.read_bytes())
        if text is not None:
            return json.loads(text)
    return json.loads(plain.read_text(encoding="utf-8"))


def prune(days: int = 0) -> int:
    """Удаляет записи истории старше N дней. 0 — не удалять."""
    days = int(days or 0)
    if days <= 0:
        return 0
    cutoff = time.time() - days * 86400
    n = 0
    for f in list(HISTORY_DIR.glob("*.json")) + list(HISTORY_DIR.glob("*.json.enc")):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                n += 1
        except OSError:
            log.warning("не удалось удалить старую историю %s", f.name)
    return n


def clear_all() -> int:
    """Удаляет все записи истории. Возвращает их число."""
    n = 0
    for f in list(HISTORY_DIR.glob("*.json")) + list(HISTORY_DIR.glob("*.json.enc")):
        try:
            f.unlink()
            n += 1
        except OSError:
            log.warning("не удалось удалить %s", f.name)
    return n


def _entries() -> list[Path]:
    out = {}
    for f in HISTORY_DIR.glob("*.json.enc"):
        out[f.stem.replace(".json", "")] = f
    for f in HISTORY_DIR.glob("*.json"):
        out.setdefault(f.stem, f)
    return [out[k] for k in sorted(out, reverse=True)]


def list_entries(limit: int = 100):
    """[(id, подпись)], новые сверху."""
    if not ENABLED:
        return []
    files = _entries()[:limit]
    try:  # список перечитывается на каждую перерисовку — кэшируем по именам и времени изменения
        sig = (limit, tuple((f.name, f.stat().st_mtime_ns) for f in files))
    except OSError:
        sig = None
    if sig is not None and _cache.get("sig") == sig:
        return list(_cache["items"])
    items = []
    for f in files:
        eid = f.name.replace(".json.enc", "").replace(".json", "")
        try:
            d = load(eid)
            ts = d.get("created", "")[:16].replace("T", " ")
            gps = "  📍" if (d.get("exif") or {}).get("gps") else ""
            items.append((eid, f"{ts}  ·  {d.get('name', eid)}{gps}"))
        except Exception:  # noqa: BLE001
            log.warning("не удалось прочитать запись истории %s", f.name)
    _cache.update(sig=sig, items=list(items))
    return items
