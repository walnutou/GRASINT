"""Водяные знаки сайтов объявлений на найденных фото («ДомКлик от Сбербанка», «ЦИАН», «Авито»…).

Знак на картинке говорит, на каком сайте она опубликована: значит, у неё есть страница с адресом. Определяем знак
двумя способами: по адресу самой картинки (img.dmclk.ru → ДомКлик) и по тексту на ней (OCR, с запасом на ошибки
распознавания: «Дом Клик», «DomKlick», «ДомКпик»).
"""
import difflib
import os
import re
import tempfile

from . import logbus

log = logbus.get("watermark")

# имя → (домены страниц, домены картинок, шаблоны текста: кириллица и латиница без пробелов, регистр не важен)
BRANDS = {
    "ДомКлик": {"pages": ("domclick.ru",), "imgs": ("dmclk.ru", "domclick.ru"),
                "text": ("домклик", "domclick", "domklick", "отсбербанка")},
    "ЦИАН": {"pages": ("cian.ru",), "imgs": ("cian.site", "cian.ru"), "text": ("циан", "cian.ru"), "exact": True},
    "Авито": {"pages": ("avito.ru",), "imgs": ("avito.st", "avito.ru"), "text": ("авито", "avito"), "exact": True},
    "Яндекс Недвижимость": {"pages": ("realty.yandex.ru", "realty.ya.ru"), "imgs": ("realty.yandex",),
                            "text": ("яндекснедвижимость", "яндексnедвижимость")},
    "Домофонд": {"pages": ("domofond.ru",), "imgs": ("domofond.ru",), "text": ("домофонд", "domofond")},
    "Юла": {"pages": ("youla.ru",), "imgs": ("youla.io", "youla.ru"), "text": ("юла", "youla"), "exact": True},
    "Мир квартир": {"pages": ("mirkvartir.ru",), "imgs": ("mirkvartir.ru",), "text": ("мирквартир", "mirkvartir")},
    "N1": {"pages": ("n1.ru",), "imgs": ("n1.ru",), "text": ("n1.ru",), "exact": True},
}

_LAT2CYR = str.maketrans({"a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у", "k": "к", "m": "м",
                          "h": "н", "t": "т", "b": "в"})


def _flat(s: str) -> str:
    s = (s or "").lower().replace("ё", "е")
    return re.sub(r"[^a-zа-я0-9.]", "", s)


def _cyr(s: str) -> str:
    return _flat(s).translate(_LAT2CYR)


def host_brand(url: str):
    """Бренд по адресу картинки или страницы, если он известен."""
    from urllib.parse import urlparse

    h = (urlparse(url or "").hostname or "").lower()
    for name, b in BRANDS.items():
        if any(h == d or h.endswith("." + d) or d in h for d in b["imgs"] + b["pages"]):
            return name
    return None


def text_brand(text: str):
    """Бренд по тексту, прочитанному на картинке: (название, найденный фрагмент) или None."""
    flat, cyr = _flat(text), _cyr(text)
    if not flat:
        return None
    words = {w.strip(".") for w in re.findall(r"[a-zа-яё0-9.]+", (text or "").lower().replace("ё", "е"))}
    cwords = {w.translate(_LAT2CYR) for w in words}
    for name, b in BRANDS.items():
        for pat in b["text"]:
            if b.get("exact") or len(pat) < 5:             # короткие названия — только отдельным словом («Циановый» не в счёт)
                if pat in words or _cyr(pat) in cwords:
                    return name, pat
                continue
            if pat in flat:
                return name, pat
            pc = _cyr(pat)
            if pc in cyr:
                return name, pat
            if b.get("exact") or len(pc) < 7:           # короткие названия — только точное совпадение
                continue
            n = len(pc)
            for i in range(0, max(1, len(cyr) - n + 2)):
                if difflib.SequenceMatcher(None, pc, cyr[i:i + n]).ratio() >= 0.8:
                    return name, pat
    return None


def _prep(path: str) -> str:
    """Мелкие миниатюры для OCR увеличиваем: водяной знак на 160 px иначе не читается."""
    from PIL import Image

    im = Image.open(path).convert("RGB")
    if max(im.size) >= 900:
        return path
    k = 900 / max(im.size)
    im = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)
    fd, tmp = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    im.save(tmp)
    return tmp


def read_mark(path: str):
    """Бренд на файле (OCR) → {"brand", "text"} или None. Бросает ocr.OCRUnavailable, если движка нет."""
    from . import ocr

    tmp = None
    try:
        tmp = _prep(path)
        res = ocr.read_text(tmp, langs="en,ru", min_conf=0.2, max_side=1400)
        text = " ".join(i["text"] for i in res["items"])
        hit = text_brand(text)
        if hit:
            return {"brand": hit[0], "text": text[:80]}
        return None
    finally:
        if tmp and tmp != path:
            try:
                os.remove(tmp)
            except OSError:
                pass


def annotate(cands, say=None, top=25, min_sim=0.45):
    """Ставит c["watermark"] = {"brand", "how"} кандидатам. Сначала по адресу картинки (бесплатно), затем OCR у лучших
    по сходству, которым бренд ещё не определён. Возвращает (сколько помечено, причина_если_OCR_недоступен)."""
    from . import ocr

    say = say or (lambda m, f=None: None)
    marked, why = 0, ""
    for c in cands:
        b = host_brand(c.get("url", "")) or host_brand(c.get("source", ""))
        if b:
            c["watermark"] = {"brand": b, "how": "адрес картинки"}
            marked += 1
    todo = [c for c in sorted(cands, key=lambda x: -(x.get("sim") or 0))
            if "watermark" not in c and (c.get("sim") or 0) >= min_sim and c.get("file")][:top]
    if not todo:
        return marked, why
    if not ocr.available_backends():
        return marked, "нет движка OCR (EasyOCR или Tesseract)"
    for i, c in enumerate(todo):
        say(f"Читаю надписи на фото: {i + 1}/{len(todo)}…", 0.3 + 0.3 * i / len(todo))
        try:
            m = read_mark(c["file"])
        except Exception as e:  # noqa: BLE001
            log.debug("OCR %s: %s", c.get("file"), e)
            continue
        if m:
            c["watermark"] = {"brand": m["brand"], "how": "надпись на фото", "text": m["text"]}
            marked += 1
    return marked, why
