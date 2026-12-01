"""Пути приложения: настройки — вне папки программы, рабочие данные — рядом с ней."""
import os
import shutil
import sys
from pathlib import Path

# В скомпилированном exe ресурсы лежат во временной папке PyInstaller, а логи,
# история и кэш — рядом с GRASINT.exe.
# Для установки «частями» лаунчер задаёт GRASINT_BASE — корень установки
# (runtime\, libs\, torch\, app\, models\, assets\).
_ENV_BASE = os.environ.get("GRASINT_BASE")
if _ENV_BASE:
    BASE_DIR = Path(_ENV_BASE).resolve()
    _BUNDLE = BASE_DIR / "app"
elif getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
    _BUNDLE = Path(getattr(sys, "_MEIPASS", BASE_DIR))
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    _BUNDLE = BASE_DIR
# Головы могут быть распакованы из exe в кэш: пути задаёт лаунчер.
MODELS_DIR = Path(os.environ.get("GRASINT_MODELS_DIR") or (BASE_DIR / "models"))
HEADS_ASSETS = Path(os.environ.get("GRASINT_HEADS_ASSETS") or (_BUNDLE / "assets"))
LOG_DIR = BASE_DIR / "logs"
HISTORY_DIR = BASE_DIR / "history"
CACHE_DIR = BASE_DIR / "cache"
TOOLS_DIR = BASE_DIR / "tools"
REPORTS_DIR = BASE_DIR / "reports"

APP_NAME = "GRASINT"
# Старое имя папки настроек: нужно только для однократного переноса и больше нигде не используется.
_LEGACY_CONFIG_DIR_NAME = "GeoTrace"


def _user_config_dir() -> Path:
    """Настройки (в том числе токен Mapillary) лежат вне папки программы — при распаковке новой версии они не пропадают."""
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / APP_NAME


def _harden(path: Path) -> None:
    """Настройки содержат токены: владелец — только чтение/запись."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _copy_config(src: Path, dst: Path) -> bool:
    try:
        shutil.copy2(src, dst)
        _harden(dst)
        return True
    except OSError:
        return False


LEGACY_CONFIG = BASE_DIR / "config.json"
try:
    CONFIG_DIR = _user_config_dir()
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(CONFIG_DIR, 0o700)
    except OSError:
        pass
    _USER_CONFIG_OK = True
except OSError:  # нет прав — храним рядом с программой
    CONFIG_DIR = BASE_DIR
    _USER_CONFIG_OK = False
CONFIG_PATH = CONFIG_DIR / "config.json"

if not CONFIG_PATH.exists() and _USER_CONFIG_OK:
    # 1) настройки прошлой версии приложения (до переименования GeoTrace → GRASINT)
    _legacy_dir = CONFIG_DIR.parent / _LEGACY_CONFIG_DIR_NAME / "config.json"
    if _legacy_dir.exists():
        _copy_config(_legacy_dir, CONFIG_PATH)
    # 2) совсем старый вариант — config.json рядом с app.py
    elif LEGACY_CONFIG.exists() and CONFIG_PATH != LEGACY_CONFIG:
        if not _copy_config(LEGACY_CONFIG, CONFIG_PATH):
            CONFIG_PATH = LEGACY_CONFIG

for _d in (LOG_DIR, HISTORY_DIR, CACHE_DIR, TOOLS_DIR, REPORTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
