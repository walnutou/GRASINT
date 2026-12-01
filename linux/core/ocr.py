"""Распознавание надписей на фото (вывески, таблички, названия улиц).

Движки: онлайн-сервис OCR.space (быстрый, нужен бесплатный ключ), офлайн EasyOCR (pip install easyocr, модели
скачиваются при первом запуске или кнопкой в Настройках; может работать на видеокарте), запасной — Tesseract.
Из текста выделяются «поисковые слова», которые затем ищутся в OpenStreetMap через Overpass.
"""
import importlib.util
import io
import re
import shutil
import threading
import time
from pathlib import Path

from PIL import Image, ImageOps

from . import hints, langs as langs_mod, logbus

log = logbus.get("ocr")

_TESS_LANG = {
    "en": "eng", "ru": "rus", "uk": "ukr", "be": "bel", "bg": "bul", "sr": "srp", "de": "deu", "fr": "fra",
    "es": "spa", "it": "ita", "pt": "por", "pl": "pol", "cs": "ces", "tr": "tur", "el": "ell", "ar": "ara",
    "he": "heb", "ja": "jpn", "ko": "kor", "ch_sim": "chi_sim", "ch_tra": "chi_tra", "th": "tha", "nl": "nld",
    "sv": "swe", "ro": "ron", "hu": "hun", "ka": "kat", "hi": "hin", "kk": "kaz",
    "ms": "msa", "da": "dan", "no": "nor", "fi": "fin", "et": "est", "lv": "lav", "lt": "lit", "hr": "hrv", "sl": "slv",
    "sk": "slk", "sq": "sqi", "id": "ind", "vi": "vie", "af": "afr", "is": "isl", "ga": "gle", "fa": "fas", "ur": "urd",
    "ug": "uig", "mr": "mar", "ne": "nep", "ta": "tam", "te": "tel", "kn": "kan", "bn": "ben", "mn": "mon",
    "hy": "hye", "rs_cyrillic": "srp", "mk": "mkd", "ky": "kir", "tg": "tgk", "uz": "uzb", "az": "aze",
}
# слова, которые есть везде и ничего не говорят о месте
STOP = set("""
street road avenue ave str rue via strada calle plaza stop bus taxi open closed exit entrance parking hotel cafe bar
shop market bank pharmacy police school welcome sale free wifi menu food coffee center centre taxi tel phone
улица ул проспект пр переулок магазин аптека продукты кафе остановка вход выход парковка банк
""".split())
_readers: dict = {}
CFG = {"gpu": True, "key": ""}          # из Настроек: EasyOCR на видеокарте, ключ OCR.space
state = {"running": False, "msg": "", "frac": 0.0, "t0": 0.0}      # что сейчас делает OCR — страница показывает прогресс
HOOK = [None]                           # HOOK[0](msg, frac) — вызывается из рабочего потока; frac=None — OCR закончен
_BROKEN = {"ta"}                        # тамильская модель EasyOCR не грузится (Error(s) in loading state_dict) — пропускаем
_gpu_off = [False]                      # на видеокарте не хватило памяти — до перезапуска считаем на процессоре
_lock = threading.Lock()
ONLINE_URL = "https://api.ocr.space/parse/image"


def configure(cfg: dict):
    CFG["gpu"] = bool(cfg.get("ocr_gpu", True))
    CFG["key"] = str(cfg.get("ocr_space_key", "") or "").strip()


def _report(msg, frac):
    state.update(msg=msg, frac=frac if frac is not None else 0.0)
    h = HOOK[0]
    if h:
        try:
            h(msg, frac)
        except Exception:  # noqa: BLE001
            pass


def _cuda() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:  # noqa: BLE001
        return False


def _use_gpu() -> bool:
    return CFG["gpu"] and not _gpu_off[0] and _cuda()


class OCRUnavailable(RuntimeError):
    pass


def available_backends() -> list:
    out = []
    if CFG["key"]:
        out.append("online")
    if importlib.util.find_spec("easyocr"):
        out.append("easyocr")
    if shutil.which("tesseract") and importlib.util.find_spec("pytesseract"):
        out.append("tesseract")
    return out


def _prepare(path, max_side: int) -> Image.Image:
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((max_side, max_side))
    return img


def _supported():
    """Коды, которые EasyOCR действительно знает (в списке нет, например, финского — он остаётся Tesseract)."""
    try:
        from easyocr.config import all_lang_list
        return set(all_lang_list)
    except Exception:  # noqa: BLE001
        return None


def _make_reader(easyocr, grp):
    if _use_gpu():
        try:
            return easyocr.Reader(grp, gpu=True, verbose=False)
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001  — например, не хватило видеопамяти
            log.warning("EasyOCR на видеокарте не запустился (%s) — считаю на процессоре", (str(e).splitlines() or [""])[0][:100])
            _gpu_off[0] = True
    return easyocr.Reader(grp, gpu=False, verbose=False)


def _reader(grp):
    """Читатель EasyOCR для группы языков. Если EasyOCR не знает какой-то код — выкидываем его и пробуем снова."""
    import easyocr

    grp = list(grp)
    for _ in range(6):
        try:
            return _make_reader(easyocr, grp), grp
        except ValueError as e:
            bad = set(e.args[0]) if e.args and isinstance(e.args[0], (set, list, tuple)) else set()
            left = [c for c in grp if c not in bad]
            if not bad or not left or left == grp:
                raise
            log.info("EasyOCR не знает языки %s — пропускаю", ",".join(sorted(bad)))
            grp = left
    raise ValueError("EasyOCR: не удалось подобрать языки")


def _easy(img, langs):
    """Языки раскладываются по группам, совместимым в одной модели EasyOCR; результаты групп объединяются.
    Группа, которая не загрузилась или упала, пропускается — остальные продолжают работать."""
    import numpy as np

    sup = _supported()
    codes = [c for c in langs if c not in _BROKEN and (sup is None or langs_mod.ALIAS.get(c, c) in sup)]
    groups, skipped = langs_mod.easy_groups(codes)
    if skipped:
        log.info("EasyOCR не читает языки %s (их читает только Tesseract)", ",".join(skipped))
    arr = np.array(img)
    out, failed = [], 0
    n = len(groups)
    dev = "видеокарта" if _use_gpu() else "процессор"
    if not _use_gpu():
        try:                                   # половину ядер оставляем интерфейсу: иначе окно «замерзает», пока идёт распознавание
            import os

            import torch

            torch.set_num_threads(max(1, (os.cpu_count() or 4) // 2))
        except Exception:  # noqa: BLE001
            pass
    boxes = None                               # области текста: ищутся один раз, дальше каждая группа языков только читает их

    def read(rd):
        """Текст на фото: области ищет детектор один раз; если текста нет вовсе — None (читать остальные языки незачем)."""
        nonlocal boxes
        if boxes is None:
            try:
                h, f = rd.detect(arr)
                boxes = (h[0], f[0])
            except Exception:  # noqa: BLE001
                boxes = False
        if boxes and not boxes[0] and not boxes[1]:
            return None
        if boxes:
            try:
                return rd.recognize(arr, boxes[0], boxes[1])
            except RuntimeError as e:
                if "out of memory" in str(e).lower():
                    raise
                log.debug("EasyOCR: чтение по готовым областям не вышло (%s) — читаю целиком", str(e)[:80])
            except Exception as e:  # noqa: BLE001
                log.debug("EasyOCR: чтение по готовым областям не вышло (%s) — читаю целиком", str(e)[:80])
        return rd.readtext(arr)

    for i, grp in enumerate(groups):
        key = tuple(grp)
        label = ",".join(grp[:5]) + ("…" if len(grp) > 5 else "")
        try:
            if key not in _readers:
                limit = 2 if _use_gpu() else 4
                while len(_readers) >= limit:  # модели тяжёлые: в памяти держим не больше нескольких групп
                    _readers.pop(next(iter(_readers)))
                    _free_gpu()
                _report(f"EasyOCR ({dev}): группа {i + 1} из {n} — загружаю модели ({label}); при первом запуске они "
                        f"скачиваются", i / n)
                log.info("EasyOCR: загрузка моделей для языков %s (при первом запуске скачиваются)…", ",".join(grp))
                rd, used = _reader(grp)
                _readers[key] = rd
            _report(f"EasyOCR ({dev}): группа {i + 1} из {n} — читаю надписи ({label})", (i + 0.5) / n)
            try:
                res = read(_readers[key])
            except RuntimeError as e:
                if "out of memory" not in str(e).lower() or not _use_gpu():
                    raise
                log.warning("EasyOCR: не хватило видеопамяти — дальше считаю на процессоре")
                _gpu_off[0] = True
                _readers.clear()
                _free_gpu()
                rd, used = _reader(grp)
                _readers[key] = rd
                res = read(rd)
            if res is None:
                log.info("EasyOCR: на фото нет текста — остальные группы языков не читаю (%d из %d пропущено)", n - i - 1, n)
                return out
            for _box, text, conf in res:
                out.append({"text": text.strip(), "conf": float(conf), "box": list(_box)})
        except Exception as e:  # noqa: BLE001
            failed += 1
            log.warning("EasyOCR: группа %s пропущена: %s", ",".join(grp[:4]), (str(e).splitlines() or [""])[0][:120])
    if failed and failed == len(groups):
        raise OCRUnavailable("EasyOCR не смог загрузить ни одну группу языков (нет сети для скачивания моделей?)")
    return out


def _box_of(item):
    box = item.get("box")
    if not box:
        return None
    try:
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        return min(xs), min(ys), max(xs), max(ys)
    except (TypeError, ValueError, IndexError):
        return None


def _iou(a, b):
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    iy = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = ix * iy
    ua = max(1.0, (ax1 - ax0) * (ay1 - ay0)) + max(1.0, (bx1 - bx0) * (by1 - by0)) - inter
    return inter / ua


def _merge_tiles(items, width, height):
    """Убрать дубли с перекрытий и склеить разорванные по границе фрагменты."""
    clean = []
    for it in items:
        text = re.sub(r"\s+", " ", str(it.get("text") or "")).strip()
        if not text:
            continue
        box = _box_of(it)
        if box is None:
            continue
        nt = dict(it)
        nt["text"] = text
        nt["bbox"] = box
        clean.append(nt)
    # дубли: одно и то же слово попало в перекрытие двух плиток
    clean.sort(key=lambda x: -float(x.get("conf") or 0))
    kept = []
    for it in clean:
        dup = False
        for k in kept:
            if it["text"].lower() == k["text"].lower() and _iou(it["bbox"], k["bbox"]) > 0.35:
                dup = True
                break
        if not dup:
            kept.append(it)
    # склейка соседей по горизонтали и вертикали
    out = list(kept)
    n = len(kept)
    for i in range(n):
        for j in range(i + 1, n):
            a, b = kept[i], kept[j]
            ax0, ay0, ax1, ay1 = a["bbox"]
            bx0, by0, bx1, by1 = b["bbox"]
            # по горизонтали: одна строка, небольшой зазор
            overlap_y = max(0.0, min(ay1, by1) - max(ay0, by0))
            h = max(1.0, min(ay1 - ay0, by1 - by0))
            gap_x = max(bx0 - ax1, ax0 - bx1)
            if overlap_y / h > 0.55 and -2 <= gap_x <= width * 0.045:
                left, right = (a, b) if ax0 <= bx0 else (b, a)
                text = left["text"] + (" " if gap_x > width * 0.02 else "") + right["text"]
                out.append({"text": text, "conf": min(float(a.get("conf") or 0), float(b.get("conf") or 0)),
                            "bbox": (min(ax0, bx0), min(ay0, by0), max(ax1, bx1), max(ay1, by1)),
                            "joined": True})
            # по вертикали: одна колонка, небольшой зазор
            overlap_x = max(0.0, min(ax1, bx1) - max(ax0, bx0))
            w = max(1.0, min(ax1 - ax0, bx1 - bx0))
            gap_y = max(by0 - ay1, ay0 - by1)
            if overlap_x / w > 0.55 and -2 <= gap_y <= height * 0.035:
                top, bottom = (a, b) if ay0 <= by0 else (b, a)
                text = top["text"] + (" " if gap_y > height * 0.010 else "") + bottom["text"]
                out.append({"text": text, "conf": min(float(a.get("conf") or 0), float(b.get("conf") or 0)),
                            "bbox": (min(ax0, bx0), min(ay0, by0), max(ax1, bx1), max(ay1, by1)),
                            "joined": True})
    return out


def _tile_easy(img, codes, grid=3, overlap=0.20):
    """Режем на квадраты с перекрытием и читаем каждый; координаты переводим в исходные."""
    import numpy as np
    arr = np.array(img)
    h, w = arr.shape[:2]
    step_x, step_y = w / grid, h / grid
    pad_x, pad_y = step_x * overlap, step_y * overlap
    all_items = []
    t_start = time.time()
    # сначала читаем всё фото целиком: вывеска с контекстом иногда читается лучше,
    # чем отдельный увеличенный квадрат
    try:
        all_items.extend(_easy(img, codes))
    except Exception as e:  # noqa: BLE001
        log.debug("OCR всё фото: %s", str(e)[:100])
    # Если на целом кадре уже много уверенного текста (скриншоты, документы),
    # плитки не нужны: это в разы медленнее и ничего не добавляет.
    strong = sum(1 for it in all_items if float(it.get("conf") or 0) >= 0.5)
    if strong >= 6 or max(w, h) <= 900:
        return _merge_tiles(all_items, w, h)
    for row in range(grid):
        for col in range(grid):
            x0 = max(0, int(col * step_x - pad_x))
            y0 = max(0, int(row * step_y - pad_y))
            x1 = min(w, int((col + 1) * step_x + pad_x))
            y1 = min(h, int((row + 1) * step_y + pad_y))
            crop = img.crop((x0, y0, x1, y1))
            # мелкие вывески: увеличиваем и повышаем контраст, иначе EasyOCR читает кириллицу как латиницу
            if crop.width < 900 or crop.height < 500:
                from . import upscale
                crop = upscale.enhance(crop, 2)
                scale = 0.5
            else:
                scale = 1.0
            if time.time() - t_start > 30:
                log.info("OCR: бюджет времени на плитки исчерпан, остальное пропускаю")
                break
            try:
                items = _easy(crop, codes)
            except Exception as e:  # noqa: BLE001
                log.debug("OCR плитка %d,%d: %s", row, col, str(e)[:100])
                continue
            for it in items:
                box = it.get("box")
                if box:
                    it["box"] = [[p[0] * scale + x0, p[1] * scale + y0] for p in box]
                all_items.append(it)
    return _merge_tiles(all_items, w, h)


def _free_gpu():
    try:
        import gc

        gc.collect()
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


def download_models(say=None):
    """Скачивает модели EasyOCR для всех языков (по группам). Возвращает (скачано групп, список групп с ошибкой)."""
    say = say or (lambda m, f=None: None)
    if not importlib.util.find_spec("easyocr"):
        raise OCRUnavailable("EasyOCR не установлен (pip install easyocr)")
    import easyocr

    sup = _supported()
    codes = [c for c in langs_mod.ALL_CODES if c not in _BROKEN and (sup is None or langs_mod.ALIAS.get(c, c) in sup)]
    groups, _skipped = langs_mod.easy_groups(codes)
    ok, bad = 0, []
    for i, grp in enumerate(groups):
        say(f"EasyOCR: группа {i + 1} из {len(groups)} ({','.join(grp[:5])}{'…' if len(grp) > 5 else ''})", i / len(groups))
        try:
            easyocr.Reader(grp, gpu=False, verbose=False)         # конструктор сам скачивает недостающие веса
            ok += 1
        except Exception as e:  # noqa: BLE001
            log.warning("EasyOCR: модели группы %s не скачались: %s", ",".join(grp[:4]), (str(e).splitlines() or [""])[0][:100])
            bad.append(",".join(grp[:3]))
    say("Готово", 1.0)
    return ok, bad


def _online(path, key, max_side=1600):
    """OCR.space (движок 2: язык определяет сам, кириллица и латиница вместе). Бесплатный ключ: файл не больше 1 МБ."""
    import requests

    img = _prepare(path, max_side)
    quality, side = 85, max_side
    while True:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality)
        if buf.tell() <= 1_000_000 or side <= 500:
            break
        side = int(side * 0.8)
        quality = max(60, quality - 5)
        img.thumbnail((side, side))
    buf.seek(0)
    r = requests.post(ONLINE_URL, headers={"apikey": key},
                      files={"file": ("photo.jpg", buf, "image/jpeg")},
                      data={"OCREngine": "2", "isOverlayRequired": "true", "detectOrientation": "true", "scale": "true"},
                      timeout=(5, 20))
    if r.status_code != 200:
        raise OCRUnavailable(f"OCR.space ответил {r.status_code}")
    j = r.json()
    if j.get("IsErroredOnProcessing"):
        msg = j.get("ErrorMessage")
        raise OCRUnavailable("OCR.space: " + (", ".join(msg) if isinstance(msg, list) else str(msg or "ошибка")))
    out = []
    for pr in j.get("ParsedResults") or []:
        lines = (pr.get("TextOverlay") or {}).get("Lines") or []
        if lines:
            for ln in lines:
                text = " ".join(w.get("WordText", "") for w in ln.get("Words") or []).strip()
                if text:
                    out.append({"text": text, "conf": 0.85})        # сервис уверенность не сообщает
        else:
            out += [{"text": t.strip(), "conf": 0.85} for t in str(pr.get("ParsedText") or "").splitlines() if t.strip()]
    return out


def _online_tiles(path, key, max_side=1600, grid=9, overlap=0.18):
    """OCR.space по плиткам: мелкая вывеска на целом фото часто теряется."""
    import tempfile
    from PIL import ImageOps
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    w, h = im.size
    sx, sy = w / grid, h / grid
    px, py = sx * overlap, sy * overlap
    out = []
    tried = failed = 0
    last_err = None
    with tempfile.TemporaryDirectory(prefix="ocr-tiles-") as td:
        for row in range(grid):
            for col in range(grid):
                x0 = max(0, int(col * sx - px))
                y0 = max(0, int(row * sy - py))
                x1 = min(w, int((col + 1) * sx + px))
                y1 = min(h, int((row + 1) * sy + py))
                crop = im.crop((x0, y0, x1, y1))
                if crop.width < 700:
                    crop = crop.resize((crop.width * 2, crop.height * 2), Image.Resampling.LANCZOS)
                cp = Path(td) / f"{row}_{col}.jpg"
                crop.save(cp, quality=95)
                try:
                    if out:
                        time.sleep(1.1)          # бесплатный OCR.space: не чаще ~1 запроса в секунду
                    tried += 1
                    out.extend(_online(str(cp), key, max_side))
                except Exception as e:  # noqa: BLE001
                    failed += 1
                    last_err = e
                    log.debug("OCR.space плитка %d,%d: %s", row, col, str(e)[:100])
    if not out and tried and failed == tried and last_err is not None:
        raise OCRUnavailable(str(last_err))
    # уникальные строки
    seen, merged = set(), []
    for it in out:
        t = re.sub(r"\s+", " ", str(it.get("text") or "")).strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            merged.append({"text": t, "conf": float(it.get("conf") or 0.8)})
    return merged


def _tess(img, langs):
    import pytesseract

    try:
        have = set(pytesseract.get_languages(config=""))
    except Exception:  # noqa: BLE001
        have = set()
    wanted = [_TESS_LANG.get(code, code) for code in langs]
    wanted = [w for w in dict.fromkeys(wanted) if not have or w in have] or ["eng"]   # не установленные пакеты языков пропускаем
    lang = "+".join(wanted)
    d = pytesseract.image_to_data(img, lang=lang, output_type=pytesseract.Output.DICT)
    lines: dict = {}
    for i, word in enumerate(d["text"]):
        word = word.strip()
        try:
            conf = float(d["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not word or conf < 0:
            continue
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        lines.setdefault(key, []).append((word, conf / 100))
    return [{"text": " ".join(w for w, _ in ws), "conf": sum(c for _, c in ws) / len(ws)} for ws in lines.values()]


def _pick_backends(backend, have):
    """Порядок движков: выбранный первым, остальные — запасные (онлайн → EasyOCR → Tesseract)."""
    order = ["online", "easyocr", "tesseract"]
    if backend in order and backend in have:
        order.remove(backend)
        order.insert(0, backend)
    return [b for b in order if b in have]


def read_text(path, langs="en,ru", backend="auto", min_conf=0.35, max_side=1600) -> dict:
    t0 = time.time()
    codes = list(langs_mod.ALL_CODES)               # параметр langs оставлен для совместимости: читаем все языки всегда
    have = available_backends()
    if backend == "online" and "online" not in have:
        log.warning("OCR: выбран онлайн-режим, но нет ключа OCR.space — использую локальный движок")
    order = _pick_backends(backend, have)
    if not order:
        raise OCRUnavailable("Нет движка OCR. Укажите ключ OCR.space в Настройках или установите EasyOCR (pip install easyocr) "
                             "или Tesseract.")
    with _lock:
        state.update(running=True, t0=t0)
        try:
            img = None
            raw, used, last_err = None, None, None
            for be in order:
                log.info("OCR (%s%s): %s", be, "" if be == "online" else ", все языки", Path(path).name)
                try:
                    if be == "online":
                        _report("Онлайн-распознавание (OCR.space)…", 0.3)
                        raw = _online_tiles(path, CFG["key"], max_side, grid=3, overlap=0.25)
                        if not raw:
                            log.info("OCR.space: 3×3 не нашёл текст — пробую 9×9")
                            raw = _online_tiles(path, CFG["key"], max_side, grid=9, overlap=0.18)
                    else:
                        if img is None:
                            img = _prepare(path, max_side)
                        if be == "easyocr":
                            raw = _tile_easy(img, codes)
                        else:
                            raw = _tess(img, codes)
                    used = be
                    break
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    log.warning("OCR: %s не сработал (%s)%s", be, (str(e).splitlines() or [""])[0][:120],
                                " — пробую следующий" if be != order[-1] else "")
            if raw is None:
                raise last_err if isinstance(last_err, OCRUnavailable) else OCRUnavailable(str(last_err))
        finally:
            state["running"] = False
            _report("", None)
    backend = used

    items, seen = [], set()
    for it in sorted(raw, key=lambda x: -x["conf"]):
        text = re.sub(r"\s+", " ", it["text"]).strip()
        if it["conf"] < min_conf or sum(ch.isalpha() for ch in text) < 2 or text.lower() in seen:
            continue
        seen.add(text.lower())
        items.append({"text": text, "conf": round(it["conf"], 2)})
    from . import textfix
    items = textfix.fix_items(items)
    # после правки два разных сырых варианта могут стать одним словом
    uniq, seen2 = [], set()
    for it in sorted(items, key=lambda x: -float(x.get("conf") or 0)):
        key = it["text"].strip().lower()
        if key and key not in seen2:
            seen2.add(key)
            uniq.append(it)
    items = uniq
    script = hints.dominant_script(" ".join(i["text"] for i in items))
    tokens = search_tokens(items)
    for it in items:
        log.debug("надпись: %r (%.0f%%)", it["text"], it["conf"] * 100)
    log.info("OCR: надписей %d, письменность %s, слов для поиска %d (%.1f с)", len(items), script, len(tokens),
             time.time() - t0)
    return {"backend": backend, "langs": codes, "items": items, "script": script, "tokens": tokens,
            "hits": [], "seconds": round(time.time() - t0, 1)}


def search_tokens(items, limit: int = 6) -> list:
    """Фразы и слова, по которым имеет смысл искать место в OSM: подлиннее и увереннее — важнее."""
    cands = []
    for it in items:
        text = it["text"]
        words = [w for w in re.split(r"[^\w'-]+", text) if w]
        name_words = [w for w in words if not any(ch.isdigit() for ch in w)]  # без номеров домов и телефонов
        phrase = " ".join(name_words)
        if len(name_words) >= 2 and 5 <= len(phrase) <= 40:
            cands.append((it["conf"] * len(phrase) * 1.3, phrase))
        for w in words:
            alpha = sum(ch.isalpha() for ch in w)
            min_len = 4 if hints.dominant_script(w) in (None, "latin", "cyrillic") else 2
            if alpha >= min_len and alpha == len(w.replace("-", "").replace("'", "")) and w.lower() not in STOP:
                cands.append((it["conf"] * len(w), w))
    out, low = [], []
    for _score, tok in sorted(cands, key=lambda x: -x[0]):
        t = tok.lower()
        if t in low or any(t in p for p in low):
            continue
        out.append(tok)
        low.append(t)
        if len(out) >= limit:
            break
    return out
