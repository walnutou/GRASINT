"""Защита от перегрева: тяжёлые расчёты (векторы эталонов) ждут, пока процессор остынет.

Порог один (по умолчанию 90). Если есть датчик температуры (Linux, часть ноутбуков) — это °C.
Если датчика нет — это общая загрузка процессора в %. Если нет ни того, ни другого, пауза не работает.
"""
import glob
import time

from . import logbus

log = logbus.get("thermal")
CFG = {"on": True, "limit": 90}
_last = {"t": 0.0, "temp": None, "load": None}
_prev_stat = [None]


def configure(cfg: dict):
    CFG["on"] = bool(cfg.get("thermal_on", True))
    CFG["limit"] = max(40, min(105, int(cfg.get("thermal_limit", 90))))


def read_temp():
    """Самая горячая температура процессора, °C, или None."""
    try:
        import psutil

        t = psutil.sensors_temperatures()
        best = []
        for name, arr in t.items():
            if name.lower() in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz", "cpu-thermal"):
                best += [x.current for x in arr if x.current]
        if best:
            return max(best)
    except Exception:  # noqa: BLE001  — psutil нет или датчиков нет
        pass
    vals = []
    for f in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            typ = open(f.replace("temp", "type")).read().strip().lower()
            if any(k in typ for k in ("x86_pkg", "cpu", "k10", "core", "acpitz")):
                v = int(open(f).read().strip()) / 1000
                if 10 < v < 130:
                    vals.append(v)
        except (OSError, ValueError):
            continue
    for f in glob.glob("/sys/class/hwmon/hwmon*/temp*_input"):
        try:
            name = open(f.rsplit("/", 1)[0] + "/name").read().strip().lower()
            if name in ("coretemp", "k10temp", "zenpower"):
                v = int(open(f).read().strip()) / 1000
                if 10 < v < 130:
                    vals.append(v)
        except (OSError, ValueError):
            continue
    return max(vals) if vals else None


def read_load():
    """Общая загрузка процессора, %, или None."""
    try:
        import psutil

        return psutil.cpu_percent(interval=None)
    except Exception:  # noqa: BLE001
        pass
    try:
        parts = [int(x) for x in open("/proc/stat").readline().split()[1:8]]
    except (OSError, ValueError):
        return None
    idle, total = parts[3] + parts[4], sum(parts)
    prev, _prev_stat[0] = _prev_stat[0], (idle, total)
    if not prev or total == prev[1]:
        return None
    return 100.0 * (1 - (idle - prev[0]) / (total - prev[1]))


def reading():
    """(значение, единица) — что сейчас меряем: ('54', '°C'), ('37', '%') или (None, '')."""
    t = read_temp()
    if t is not None:
        return t, "°C"
    l = read_load()
    return (l, "%") if l is not None else (None, "")


def _say(say, text):
    """Вызов say терпит обе сигнатуры: say(msg) и say(msg, frac).

    Раньше падало TypeError, когда функция ожидала один аргумент (так делает identify
    в landmarks.py через lambda m: ...), — и весь эталон молча пропускался.
    """
    if not say:
        return
    try:
        say(text, None)
    except TypeError:
        try:
            say(text)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass


def wait_if_hot(cancel=None, say=None, max_wait=1800):
    """Ждёт, пока значение не упадёт ниже порога (с запасом 5 единиц). Возвращает секунды ожидания."""
    if not CFG["on"]:
        return 0
    v, unit = reading()
    if v is None or v < CFG["limit"]:
        return 0
    t0 = time.time()
    log.info("пауза: %.0f%s ≥ порога %d", v, unit, CFG["limit"])
    while time.time() - t0 < max_wait:
        if cancel is not None and cancel.is_set():
            break
        _say(say, f"Пауза: процессор {v:.0f}{unit} (порог {CFG['limit']}). Жду, пока остынет…")
        time.sleep(3)
        v, unit = reading()
        if v is None or v < CFG["limit"] - 5:
            break
    waited = time.time() - t0
    log.info("пауза закончилась через %.0f с", waited)
    return waited