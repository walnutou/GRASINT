"""Сравнение фото с найденными в сети.

Как работает:
  1. «Открыть Google Lens» — вы загружаете своё фото в браузере и смотрите результаты.
  2. Вариант А: копируете адрес страницы результатов и вставляете его в окне «Вставить ссылку на результаты».
     Для Google включите «Открыть в браузере (Selenium)» — страницу откроет настоящий Chrome/Edge/Firefox (core/browser_fetch.py).
     Вариант Б: сохраняете страницу (Ctrl+S) и выбираете файл .html. Вариант В: вставляете адреса картинок по строкам.
  3. Программа находит на странице картинки, скачивает их, сравнивает с исходным через CLIP + SIFT
     и вытаскивает GPS из EXIF (если есть).
  4. Временные файлы удаляются после анализа.

Безопасность скачивания (картинки берутся с чужих сайтов и считаются недоверенными):
  * только http/https, адреса во внутренней сети и на этом компьютере запрещены (в том числе после перенаправлений);
  * лимит размера и числа пикселей, таймауты;
  * тип определяется по содержимому, а не по заголовку; файл не сохраняется «как есть» —
    картинка декодируется и записывается заново чистым JPEG (метаданные и всё лишнее отбрасываются);
  * ничего из скачанного не запускается и не открывается другими программами.
"""
import base64
import binascii
import io
import ipaddress
import math
import re
import threading
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from PIL import Image

from . import build_flags as features, logbus, overpass, sun_scan
from .paths import CACHE_DIR

log = logbus.get("websearch")

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) GRASINT/1.0"}
COMPARE_DIR = CACHE_DIR / "compare"
COMPARE_DIR.mkdir(exist_ok=True)
MAX_DOWNLOAD = 8 * 1024 * 1024    # 8 МБ на фото
MAX_PAGE = 6 * 1024 * 1024        # страница результатов
MAX_PIXELS = 40_000_000           # больше — не декодируем (память)
MAX_REDIRECTS = 4
MAX_URLS = 100                    # на странице Lens много плиток; значки и мусор отсеиваются до скачивания
MIN_SIDE_TITLED = 64               # у плиток с описанием (Google даёт миниатюры 90–110 px) порог ниже
MIN_SIDE = 120                    # меньше по большей стороне — значок сайта или заглушка, не фото места
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP"}
_DATA_IMG = re.compile(r"^data:image/(?:jpe?g|png|webp|gif);base64,", re.I)
MIN_DATA_LEN = 1500               # data:-картинки короче — значки и однопиксельные заглушки


CANCEL = threading.Event()      # «Остановить» в окне программы


class WebSearchError(RuntimeError):
    pass


def _public_host(host) -> bool:
    """Хост указывает только на публичные адреса (не localhost, не домашняя/офисная сеть, не служебные)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    try:
        return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)
    except ValueError:
        return False


def _fetch(url, limit, timeout=20):
    """Безопасное скачивание: (байты, Content-Type, итоговый url). Перенаправления проверяются вручную."""
    cur = url
    with requests.Session() as sess:
        for _ in range(MAX_REDIRECTS + 1):
            p = urlparse(cur)
            if p.scheme not in ("http", "https") or not p.hostname:
                raise WebSearchError("Разрешены только адреса http:// и https://")
            if not _public_host(p.hostname):
                raise WebSearchError(f"Адрес «{p.hostname}» не публичный или не найден — пропущен")
            try:
                r = sess.get(cur, timeout=timeout, headers=UA, stream=True, allow_redirects=False)
            except requests.Timeout as e:
                raise WebSearchError(
                    f"«{p.hostname}» не ответил за {timeout} с. Сайты поиска часто не отвечают программам (только браузеру). "
                    "Сохраните страницу в браузере (Ctrl+S) и выберите файл кнопкой «Из файла…».") from e
            except requests.RequestException as e:
                raise WebSearchError(f"Нет связи с «{p.hostname}» ({e.__class__.__name__}). "
                                     "Проверьте интернет и прокси в Настройках.") from e
            if r.status_code in (301, 302, 303, 307, 308):
                loc = r.headers.get("Location", "")
                r.close()
                if not loc:
                    raise WebSearchError("Пустое перенаправление")
                cur = urljoin(cur, loc)
                continue
            break
        else:
            raise WebSearchError("Слишком много перенаправлений")
        try:
            if r.status_code != 200:
                raise WebSearchError(f"Сервер ответил {r.status_code}")
            try:
                if int(r.headers.get("Content-Length", 0)) > limit:
                    raise WebSearchError("Файл слишком большой")
            except ValueError:
                pass
            try:
                data = r.raw.read(limit + 1, decode_content=True)
            except Exception as e:  # noqa: BLE001  — обрыв или таймаут при чтении тела
                raise WebSearchError(f"Не удалось дочитать ответ «{p.hostname}» ({e.__class__.__name__}).") from e
            ctype = r.headers.get("Content-Type", "")
        finally:
            r.close()
    if len(data) > limit:
        raise WebSearchError("Файл слишком большой")
    return data, ctype, cur


_DOMAINS = {}        # адрес картинки → домен сайта из панели просмотра Google
_HINT_CITIES = []    # города из подсказок (кириллица): с ними сверяется город из заголовка плитки
_TITLES = {}         # адрес картинки → заголовок плитки (текст под миниатюрой в выдаче; у объявлений это и есть адрес)
_SHOTS = {}          # адрес картинки → PNG-снимок плитки, снятый браузером (когда Python не достаёт до сервера)


def _is_google_img(url):
    h = (urlparse(url).hostname or "").lower()
    return h.endswith(("gstatic.com", "googleusercontent.com", "google.com", "google.ru", "yandex.net", "yandex.ru", "yandex.com", "duckduckgo.com"))


def _load_bytes(url, limit, timeout=20):
    """Байты картинки: из встроенного data:-адреса (без сети) или безопасным скачиванием."""
    if _DATA_IMG.match(url):
        try:
            data = base64.b64decode(url.split(",", 1)[1], validate=False)
        except (binascii.Error, ValueError, IndexError) as e:
            raise WebSearchError("Битая встроенная картинка") from e
        if len(data) > limit:
            raise WebSearchError("Файл слишком большой")
        return data
    full = _FULLIMG.get(url)
    if full:
        fh = (urlparse(full).hostname or "").lower()
        if fh not in _HOST_FAIL:
            try:
                return _fetch(full, limit, timeout)[0]            # оригинал лучше миниатюры 148×90: точнее сравнение
            except Exception:  # noqa: BLE001
                _HOST_FAIL.add(fh)
    shot = _SHOTS.get(url)
    if shot and _is_google_img(url):         # до Google из Python часто не достать — берём снимок из браузера сразу
        return shot
    try:
        if (urlparse(url).hostname or "").lower().endswith(("wikimedia.org", "wikipedia.org")):
            return _fetch_wiki(url, limit, timeout)
        return _fetch(url, limit, timeout)[0]
    except Exception:  # noqa: BLE001
        if shot:
            return shot
        raise


_WIKI_GATE = threading.Semaphore(2)       # Wikimedia отвечает 429 на частые запросы — не больше двух одновременно


def _fetch_wiki(url, limit, timeout=20):
    """Скачивание с Wikimedia: два потока максимум, пауза и повтор при 429/503 (с ожиданием)."""
    last = None
    for attempt in range(4):
        with _WIKI_GATE:
            time.sleep(0.15)
            try:
                return _fetch(url, limit, timeout)[0]
            except WebSearchError as e:
                last = e
                if not any(code in str(e) for code in ("429", "503")):
                    raise
        time.sleep(2.0 * (attempt + 1))
    raise last


def _gps_from_image(im):
    try:
        from PIL import ExifTags

        gps_ifd = im.getexif().get_ifd(0x8825)
        if not gps_ifd:
            return None
        gps = {ExifTags.GPSTAGS.get(k, k): v for k, v in gps_ifd.items()}
        lat, lon = gps.get("GPSLatitude"), gps.get("GPSLongitude")
        if not lat or not lon:
            return None

        def dms(v):
            return float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600

        latv, lonv = dms(lat), dms(lon)
        if gps.get("GPSLatitudeRef") in ("S", "s"):
            latv = -latv
        if gps.get("GPSLongitudeRef") in ("W", "w"):
            lonv = -lonv
        if not (-90 <= latv <= 90 and -180 <= lonv <= 180):
            return None
        return {"lat": round(latv, 6), "lon": round(lonv, 6)}
    except Exception:  # noqa: BLE001
        return None


def _download_one(url, idx, timeout=20):
    """Скачивает одно изображение и сохраняет его заново как чистый JPEG. Возвращает (путь, gps) или None."""
    if not url:
        return None
    try:
        data = _load_bytes(url, MAX_DOWNLOAD, timeout)
        with Image.open(io.BytesIO(data)) as im:           # формат определяется по содержимому
            if im.format not in ALLOWED_FORMATS:
                log.debug("формат %s не разрешён: %s", im.format, url[:80])
                return None
            if im.width * im.height > MAX_PIXELS:
                log.debug("слишком много пикселей: %s", url[:80])
                return None
            floor = MIN_SIDE_TITLED if _TITLES.get(url) else MIN_SIDE      # плитка с описанием — настоящая выдача, не значок
            if max(im.width, im.height) < floor:
                log.debug("слишком маленькая (значок?): %dx%d %s", im.width, im.height, url[:60])
                return None
            im.verify()
        with Image.open(io.BytesIO(data)) as im:            # verify() делает файл непригодным — открываем заново
            gps = _gps_from_image(im)
            clean = im.convert("RGB")
        f = COMPARE_DIR / f"cand_{idx}.jpg"
        clean.save(f, "JPEG", quality=92)
        return f, gps
    except Exception as e:  # noqa: BLE001
        log.debug("не скачалось %s: %s", url[:80], e)
        return None


_stage_base = [0]      # у каждого этапа сравнения свои номера файлов cand_N.jpg: иначе этапы затирают превью друг друга


def download_images(urls, workers=12, base=0):
    """Скачивает список URL параллельно. Возвращает [(путь, оригинальный_url, gps)]."""
    if not urls:
        return []
    out = []
    with ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(_download_one, u, base + i, 12): u for i, u in enumerate(urls[:MAX_URLS])}
        for f, u in futs.items():
            try:
                r = f.result()
                if r:
                    out.append((r[0], u, r[1]))
            except Exception:  # noqa: BLE001
                pass
    return out


# ---------- картинки со страницы результатов ----------
_IMG_URL = re.compile(r"https?://[^\s\"'<>\\]+?\.(?:jpe?g|png|webp)(?:\?[^\s\"'<>\\]*)?", re.I)
_TBN_URL = re.compile(r"https?://encrypted-tbn\d\.gstatic\.com/images\?[^\s\"'<>\\]+", re.I)
_SKIP = ("favicon", "logo", "sprite", "/images/branding", "/images/nav_", "googleusercontent.com/a/")
_ESC = (("\\u003d", "="), ("\\u0026", "&"), ("\\x3d", "="), ("\\x26", "&"), ("\\/", "/"))


def _source_href(href: str, base: str) -> str:
    """Адрес страницы-источника из ссылки результата. Обёртки Google (/imgres, /url) раскрываются;
    ссылки на сам поисковик и относительные ссылки без базы отбрасываются."""
    try:
        u = urljoin(base or "", href or "")
        p = urlparse(u)
        host = (p.hostname or "").lower()
        if host.endswith(("yandex.ru", "yandex.com", "yandex.net", "yandex.by", "yandex.kz", "ya.ru", "yastatic.net",
                          "duckduckgo.com")) \
                or host.startswith("yandex."):
            return ""                                    # ссылки самого Яндекса — не страница-источник
        if host.endswith(("google.com", "google.ru", "gstatic.com")) or host.startswith("google."):
            q = parse_qs(p.query)
            if p.path.startswith("/imgres"):
                u = (q.get("imgrefurl") or [""])[0]
            elif p.path == "/url":
                u = (q.get("url") or q.get("q") or [""])[0]
            else:
                return ""
            p = urlparse(u)
            host = (p.hostname or "").lower()
        if p.scheme not in ("http", "https") or not host or host.endswith(("google.com", "google.ru", "gstatic.com")):
            return ""
        return u
    except Exception:  # noqa: BLE001
        return ""


def _one_site(hrefs) -> bool:
    return len({(urlparse(h).hostname or "").lower().removeprefix("www.") for h in hrefs}) == 1


def _best_href(hrefs) -> str:
    """Из нескольких ссылок плитки на один сайт берём самую конкретную (страница, а не корень сайта)."""
    return max(hrefs, key=lambda h: (len(urlparse(h).path.strip("/")), len(h)))


_FULLIMG = {}        # миниатюра → адрес оригинала-файла (Яндекс ссылается на сам файл на чужом сайте, а не на страницу)
_HOST_FAIL = set()   # сайты, с которых оригинал не скачался (не тратим время на повторы)


def _browser_sources(srcmap, sources):
    """Источники, определённые по живой странице в браузере (дополняют найденные по разметке). Ссылка на файл картинки
    (.jpg/.webp…) — не страница: её нельзя открыть как источник и взять адрес, поэтому она идёт в оригиналы для скачивания."""
    n = 0
    for img, hrefs in (srcmap or {}).items():
        good = []
        for h in hrefs:
            u = _source_href(h, "")
            if not u:
                continue
            if _NOT_PAGE.search(u):
                _FULLIMG.setdefault(img, u)
                continue
            if u not in good:
                good.append(u)
        if not good or img in sources:
            continue
        if len(good) == 1 or _one_site(good):
            sources[img] = _best_href(good)
            n += 1
    return n


_VOID = {"img", "meta", "br", "hr", "input", "link", "source", "area", "base", "col", "embed", "param", "track", "wbr"}


class _ImgFinder(HTMLParser):
    """Собирает адреса картинок и страницы-источники. Источник берётся двумя путями:
    1) картинка лежит внутри <a href=…> — берётся этот адрес;
    2) иначе — «плитка»: самый маленький блок, где одна внешняя ссылка и не больше двух картинок
       (так устроены карточки результатов, где ссылка стоит рядом с картинкой, а не вокруг неё).
    Неоднозначные блоки (несколько разных ссылок) пропускаются — чужой адрес хуже, чем никакого."""

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.urls = base, []
        self.sources = {}          # адрес картинки → страница-источник
        self._a = []               # стек открытых <a>: адрес источника или ""
        self._st = []              # стек блоков: {"tag", "hrefs": set, "imgs": [url, ...]}

    def _pop(self):
        f = self._st.pop()
        if 1 <= len(f["imgs"]) <= 2 and f["hrefs"] and (len(f["hrefs"]) == 1 or _one_site(f["hrefs"])):
            src = _best_href(f["hrefs"])
            for u in f["imgs"]:
                self.sources.setdefault(u, src)
            f["imgs"] = []        # уже разобраны — выше не поднимаем
        if self._st:
            self._st[-1]["hrefs"] |= f["hrefs"]
            self._st[-1]["imgs"].extend(f["imgs"])

    def handle_endtag(self, tag):
        if tag == "a" and self._a:
            self._a.pop()
        if tag in _VOID:
            return
        for i in range(len(self._st) - 1, max(len(self._st) - 8, -1), -1):  # терпим незакрытые теги
            if self._st[i]["tag"] == tag:
                while len(self._st) > i:
                    self._pop()
                break

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag not in _VOID:
            self._st.append({"tag": tag, "hrefs": set(), "imgs": []})
            if len(self._st) > 400:   # защита от мусорной разметки
                self._st.pop(0)
        if tag == "a":
            href = _source_href(a.get("href") or "", self.base)
            self._a.append(href)
            if href and self._st:
                self._st[-1]["hrefs"].add(href)
        if tag == "img":
            found = []
            for k in ("src", "data-src", "data-lazy-src", "data-iurl"):
                if a.get(k):
                    found.append(urljoin(self.base, a[k]))
            for part in (a.get("srcset") or "").split(","):
                if part.strip():
                    found.append(urljoin(self.base, part.strip().split()[0]))
            self.urls.extend(found)
            src = next((x for x in reversed(self._a) if x), "")
            if src:
                for u in found:
                    self.sources.setdefault(u, src)
            elif self._st:
                self._st[-1]["imgs"].extend(found)
        elif tag == "meta" and (a.get("property") or a.get("name") or "").lower() in ("og:image", "twitter:image"):
            if a.get("content"):
                self.urls.append(urljoin(self.base, a["content"]))
        elif tag == "a" and a.get("href") and re.search(r"\.(?:jpe?g|png|webp)(?:\?|$)", a["href"], re.I):
            self.urls.append(urljoin(self.base, a["href"]))

    def close(self):
        super().close()
        while self._st:
            self._pop()


def urls_from_html(html: str, base: str = "", extra=None, sources=None) -> list:
    """Адреса картинок в HTML страницы (теги img/meta/a, ссылки внутри скриптов, встроенные data:-миниатюры).

    extra — адреса, уже собранные браузером с отрисованной страницы (идут первыми).
    sources — словарь, который заполняется парами «адрес картинки → страница-источник» (если ссылка вокруг картинки есть)."""
    text = html
    for a, b in _ESC:
        text = text.replace(a, b)
    text = unescape(text)
    finder = _ImgFinder(base)
    try:
        finder.feed(text)
    except Exception:  # noqa: BLE001
        pass
    try:
        finder.close()
    except Exception:  # noqa: BLE001
        pass
    cands = list(extra or []) + finder.urls + _TBN_URL.findall(text) + _IMG_URL.findall(text)
    out, seen = [], set()
    for u in cands:
        u = u.strip()
        if _DATA_IMG.match(u):
            if len(u) >= MIN_DATA_LEN and u not in seen:
                seen.add(u)
                out.append(u)
            continue
        if not u.startswith(("http://", "https://")) or u in seen:
            continue
        low = u.lower()
        host = (urlparse(u).hostname or "").lower()
        is_tbn = host.startswith("encrypted-tbn") and host.endswith(".gstatic.com")
        if any(k in low for k in _SKIP) or (not is_tbn and host.endswith(("google.com", "gstatic.com"))):
            continue
        seen.add(u)
        out.append(u)
    out = out[:MAX_URLS]
    if sources is not None:
        for u in out:
            if u in finder.sources:
                sources[u] = finder.sources[u]
    return out


USE_DATA_SOURCES = False   # поиск источников «по соседству в данных страницы»: на реальной странице Google не подтвердился
_SEARCH_NOTES = []   # заметки по поисковикам (что нашёл Google, что — Яндекс)
# настройки сравнения (задаёт приложение перед поиском): модель, пороги, куда загружать веса
MATCH = {"model": "auto", "device": "cpu", "threads": 0, "model_dir": None,
         # шкала MegaLoc другая, чем у CLIP: на практике чужие здания дают 0–6 %, похожие панельные дома 10–15 %
         "place_thr": 0.15,      # «место похожее» для фото города
         "strong": 0.25,         # «вероятно то же» только по виду
         "like": 0.10,           # «похоже по виду»
         "min_show": 0.08}       # всё, что меньше, вообще не показываем
_APPROX = set()      # картинки, у которых источник определён по соседству в данных страницы (приблизительно)
_PAGE_ANY = re.compile(r"https?://[^\s\"'<>\\]+")
_NOT_PAGE = re.compile(r"\.(?:jpe?g|png|webp|gif|svg|ico|js|css|woff2?|mp4|webm)(?:[?#]|$)", re.I)
_GOOGLE_HOST = ("google.", "gstatic.com", "googleusercontent.com", "googleapis.com", "googleadservices.com",
                "gvt1.com", "ggpht.com", "youtube.com", "schema.org", "w3.org")


def _norm_page(u: str) -> str:
    return re.sub(r"^https?://(?:www\.)?", "", u.strip()).rstrip("/").lower()


def _page_urls_in(text, a, b):
    """Адреса страниц (не картинки, не сервисы Google) в text[a:b] в порядке следования."""
    out = []
    for m in _PAGE_ANY.finditer(text, a, b):
        u = m.group(0).rstrip(".,;)]}")
        host = (urlparse(u).hostname or "").lower()
        if not host or any(k in host for k in _GOOGLE_HOST) or _NOT_PAGE.search(u):
            continue
        out.append(u)
    return out


def _data_sources(html, urls, sources):
    """Миниатюры Google часто лежат только в данных страницы (скриптах), без плитки в разметке. Источник тогда лежит
    рядом: либо сразу после адреса миниатюры, либо перед ним. Какое из двух — не угадываем, а проверяем на плитках,
    у которых ссылка известна точно: правило применяется к остальным, только если на известных оно верно (≥70%).
    Результат помечается как приблизительный. Возвращает число добавленных источников."""
    import bisect

    text = html
    for a, b in _ESC:
        text = text.replace(a, b)
    text = unescape(text)
    tbn = [(m.start(), m.end()) for m in _TBN_URL.finditer(text)]
    if len(tbn) < 5:
        return 0
    starts = [s for s, _e in tbn]
    LIM = 4000

    def rule(i, direction):
        if direction == "after":
            a = tbn[i][1]
            b = min(tbn[i + 1][0] if i + 1 < len(tbn) else len(text), a + LIM)
            c = _page_urls_in(text, a, b)
            return c[0] if c else ""
        b = tbn[i][0]
        a = max(tbn[i - 1][1] if i else 0, b - LIM)
        c = _page_urls_in(text, a, b)
        return c[-1] if c else ""

    known = {_norm_page(p) for p in sources.values() if p}
    low = text.lower()
    lo, hi = starts[0] - LIM, tbn[-1][1] + LIM
    hits = {"after": 0, "before": 0}
    n = 0
    for p in list(known)[:60]:
        occ = [m.start() for m in re.finditer(re.escape(p), low) if lo <= m.start() <= hi]   # вхождения в данных, а не в разметке
        if not occ:
            continue
        n += 1
        ok_a = ok_b = False
        for q in occ:
            j = bisect.bisect_right(starts, q) - 1          # ближайшая миниатюра перед адресом
            if j >= 0 and _norm_page(rule(j, "after")) == p:
                ok_a = True
            k = j + 1                                        # ближайшая миниатюра после адреса
            if k < len(tbn) and _norm_page(rule(k, "before")) == p:
                ok_b = True
        hits["after"] += ok_a
        hits["before"] += ok_b
    if n < 4:
        log.info("источники по данным страницы: мало проверочных плиток (%d) — не применяю", n)
        return 0
    direction = max(hits, key=hits.get)
    acc = hits[direction] / n
    log.info("источники по данным страницы: проверка на %d плитках: после=%d, перед=%d", n, hits["after"], hits["before"])
    if hits["after"] == hits["before"]:
        log.info("источники по данным страницы: «до» и «после» миниатюры по проверке неразличимы — не применяю (чужой адрес хуже, чем никакого)")
        return 0
    if acc < 0.7:
        log.info("источники по данным страницы: правило верно только на %.0f%% проверочных плиток — не применяю", acc * 100)
        return 0
    first = {}
    for i, (s, e) in enumerate(tbn):
        first.setdefault(text[s:e], i)
    added = 0
    for u in urls:
        if sources.get(u) or u not in first:
            continue
        p = rule(first[u], direction)
        if p:
            sources[u] = p
            _APPROX.add(u)
            added += 1
    log.info("источники по данным страницы (%s, точность на проверке %.0f%%): добавлено %d", direction, acc * 100, added)
    return added


def _browser_hint():
    from . import browser_fetch as bf

    i = bf.LAST
    where = (f" Браузер остановился на: {i.get('url', '')[:120]} · заголовок «{i.get('title', '')[:60]}» · "
             f"текст: «{i.get('text', '')[:120]}». Снимки окна: cache/compare/browser_last*.png.") if i else ""
    return ("Результатов в окне браузера не появилось. Ссылка на результаты Lens может не открываться в другом сеансе: "
            "когда окно откроется, загрузите фото в Lens прямо в нём (или пройдите проверку) и дождитесь плиток — "
            "программа ждёт до 90 с." + where)


def _json_blobs(html):
    """JSON-данные, встроенные в страницу: AF_initDataCallback({... data:[...] ...}) и целиком-JSON скрипты."""
    import json

    dec = json.JSONDecoder()
    out = []
    for m in re.finditer(r"AF_initDataCallback\(\s*\{", html):
        j = html.find("data:", m.end(), m.end() + 600)
        k = html.find("[", j, j + 12) if j >= 0 else -1
        if k < 0:
            continue
        try:
            out.append(dec.raw_decode(html[k:])[0])
        except ValueError:
            continue
    for m in re.finditer(r"<script[^>]*>(.*?)</script>", html, re.S | re.I):
        t = m.group(1).strip()
        if t[:2] in ("[[", "[{", "{\"") and 200 < len(t) < 8_000_000:
            try:
                out.append(json.loads(t))
            except ValueError:
                continue
    return out


def _tree_sources(html, urls, sources):
    """Страница-источник по СТРУКТУРЕ данных: в данных страницы каждая карточка результата — небольшой вложенный список, где
    рядом лежат миниатюра и ссылка на сайт. Берём самый вложенный список, в котором ровно одна наша миниатюра и есть ссылка
    на внешний сайт. Ничего не угадываем по расстоянию в тексте (так не вышло): либо они в одной карточке, либо нет.
    Возвращает число найденных источников."""
    want = {}
    for u in urls:
        if u.startswith("http") and not (sources or {}).get(u):
            want[re.sub(r"^https?:", "", u)] = u
    if not want:
        return 0
    pairs = {}
    sample = []

    def strs(node, depth, acc):
        if isinstance(node, str):
            if node.startswith(("http://", "https://", "//")):
                acc.append(node)
        elif depth > 0:
            it = node if isinstance(node, list) else node.values() if isinstance(node, dict) else ()
            for c in it:
                strs(c, depth - 1, acc)

    def walk(node):
        if not isinstance(node, (list, dict)):
            return
        for c in (node if isinstance(node, list) else node.values()):
            walk(c)
        acc = []
        strs(node, 4, acc)
        if not acc:
            return
        ts = {want[re.sub(r"^https?:", "", a)] for a in acc if re.sub(r"^https?:", "", a) in want}
        if len(ts) != 1:
            return
        t = next(iter(ts))
        if t in pairs:
            return
        pg = _page_urls_in("\n".join(acc), 0, 10**9)
        pg = [x for x in pg if x != t]
        if pg:
            pairs[t] = pg[0]
        elif len(sample) < 3:
            sample.append(node)

    for blob in _json_blobs(html):
        try:
            walk(blob)
        except RecursionError:
            continue
    # одна и та же страница у многих миниатюр — это не источник, а общая ссылка (например, «поиск по картинке»)
    cnt = {}
    for pg in pairs.values():
        cnt[pg] = cnt.get(pg, 0) + 1
    added = 0
    for t, pg in pairs.items():
        if cnt[pg] <= 3:
            sources[t] = pg
            added += 1
    log.info("источники по структуре данных страницы: +%d (карточек с миниатюрой без ссылки: %d)", added, len(sample))
    if not added and sample:
        import json

        try:
            COMPARE_DIR.mkdir(parents=True, exist_ok=True)
            (COMPARE_DIR / "tree_sample.txt").write_text(
                "\n\n".join(json.dumps(x, ensure_ascii=False)[:1500] for x in sample), encoding="utf-8")
        except (OSError, TypeError):
            pass
    return added


def _no_source_report(html, urls, sources, limit=6):
    """Диагностика для любого режима (в т. ч. «Из файла…»): сколько миниатюр Google есть в данных страницы и в тегах img,
    у скольких нет источника, и как выглядит разметка вокруг нескольких таких миниатюр → cache/compare/no_source.txt."""
    text = html
    for a, b in _ESC:
        text = text.replace(a, b)
    text = unescape(text)
    in_data = set(_TBN_URL.findall(text))
    in_img = set(re.findall(r'<img[^>]+?\bsrc="(https://encrypted-tbn\d\.gstatic\.com/images\?[^"]+)"', text))
    lost = [u for u in urls if u in in_data and not (sources or {}).get(u)]
    log.info("миниатюр Google: в данных страницы %d, в тегах img %d; из них без источника %d (из %d картинок всего, "
             "data:-картинок %d)", len(in_data), len(in_img), len(lost), len(urls), sum(u.startswith("data:") for u in urls))
    if not lost:
        return
    parts = []
    for u in lost[:limit]:
        i = text.find(u)
        ctx = text[max(0, i - 1000): i + 250]
        ctx = re.sub(r'((?:src|srcset|style|jsdata|jsaction|data-[\w-]+)=")[^"]{80,}"', r'\1…"', ctx)
        ctx = re.sub(r"data:image/[a-z]+;base64,[A-Za-z0-9+/=]{40,}", "data:…", ctx)
        parts.append(f"=== {u[:90]}\nв теге img: {'да' if u in in_img else 'нет, только в данных/скриптах'}\n{ctx}\n")
    try:
        COMPARE_DIR.mkdir(parents=True, exist_ok=True)
        (COMPARE_DIR / "no_source.txt").write_text("\n".join(parts), encoding="utf-8")
    except OSError:
        pass


def urls_from_page(kind: str, value: str, say=None, sources=None, engines=None) -> list:
    """kind: 'url' — адрес страницы результатов (обычный запрос), 'browser' — тот же адрес, но через
    настоящий браузер (Selenium; нужно для Google), 'lens' — фото само загружается в Google Lens в окне браузера
    (ссылка не нужна), 'file' — сохранённая .html."""
    extra, srcmap = None, {}
    _SEARCH_NOTES.clear()
    if kind == "file":
        p = Path(value)
        if not p.is_file() or p.stat().st_size > 20 * 1024 * 1024:
            raise WebSearchError("Файл не найден или слишком большой (предел 20 МБ)")
        html, base = p.read_bytes().decode("utf-8", "replace"), ""
    else:
        if kind not in ("lens", "auto") and not value.lower().startswith(("http://", "https://")):
            raise WebSearchError("Адрес должен начинаться с http:// или https://")
        if kind in ("browser", "lens", "auto"):
            if kind == "browser":
                host = urlparse(value).hostname or ""
                if not _public_host(host):
                    raise WebSearchError(f"Адрес «{host}» не публичный или не найден")
            elif not Path(value).is_file():
                raise WebSearchError("Файл исходного фото не найден")
            from . import browser_fetch

            try:
                if kind == "browser":
                    html, base, extra, shots, srcmap = browser_fetch.fetch_page(value, say)
                else:                                   # «автоматически»: Google + Яндекс в одном окне
                    html, base, extra, shots, srcmap, enotes = browser_fetch.fetch_search(
                        value, say, engines=tuple(engines) if engines else ("google", "yandex"))
                    _SEARCH_NOTES.extend(enotes)
                _SHOTS.clear()
                _SHOTS.update(shots)
                _TITLES.update(getattr(browser_fetch, "TITLES", {}))
                _DOMAINS.update(getattr(browser_fetch, "DOMAINS", {}))
            except browser_fetch.BrowserError as e:
                raise WebSearchError(str(e)) from e
        else:
            data, ctype, final = _fetch(value, MAX_PAGE)
            if "html" not in ctype.lower() and "text" not in ctype.lower():
                raise WebSearchError(f"По адресу не страница, а «{ctype or 'неизвестный тип'}»")
            html, base = data.decode("utf-8", "replace"), final
    urls = urls_from_html(html, base, extra=extra, sources=sources)
    if kind in ("browser", "lens", "auto") and sources is not None:
        added = _browser_sources({u: h for u, h in srcmap.items() if u in urls}, sources)
        log.info("источников определено по живой странице: +%d", added)
    try:  # для разбора: что именно отдал поисковик и у скольких картинок нашлась страница-источник
        COMPARE_DIR.mkdir(parents=True, exist_ok=True)
        (COMPARE_DIR / "last_page.html").write_text(html[:3_000_000], encoding="utf-8")
    except OSError:
        pass
    for img, src_ in list((sources or {}).items()):        # ссылка на файл картинки — не страница: это оригинал для скачивания
        if _NOT_PAGE.search(src_ or ""):
            _FULLIMG.setdefault(img, src_)
            del sources[img]
    log.info("страниц-источников найдено: %d из %d картинок", len(sources or {}), len(urls))
    _APPROX.clear()
    if sources is not None:
        try:
            _tree_sources(html, urls, sources)
        except Exception as e:  # noqa: BLE001
            log.debug("источники по структуре данных не определены: %s", e)
    if sources is not None and USE_DATA_SOURCES:
        try:
            _data_sources(html, urls, sources)
        except Exception as e:  # noqa: BLE001
            log.debug("источники по данным страницы не определены: %s", e)
    try:
        _no_source_report(html, urls, sources)
    except Exception as e:  # noqa: BLE001
        log.debug("отчёт по плиткам без источника не собран: %s", e)
    if not urls:
        raise WebSearchError(
            "На странице не нашлось картинок. "
            + (_browser_hint() if kind in ("browser", "lens", "auto") else
               "Google и другие поисковики отдают результаты только браузеру (нужен JavaScript и ваш вход). "
               "Включите «Открыть в браузере (Selenium)», либо сохраните страницу (Ctrl+S) и выберите файл кнопкой «Из файла…», "
               "либо вставьте адреса картинок по одному на строку."))
    log.info("на странице найдено картинок: %d", len(urls))
    return urls


def _dhash(path, n=8):
    """Перцептивный хеш (разностный) — чтобы узнать на странице собственное фото пользователя."""
    with Image.open(path) as im:
        px = list(im.convert("L").resize((n + 1, n), Image.Resampling.LANCZOS).getdata())
    bits = 0
    for r in range(n):
        for c in range(n):
            bits = (bits << 1) | (px[r * (n + 1) + c] > px[r * (n + 1) + c + 1])
    return bits


def _drop_own_photo(photo_path, paths):
    """Убирает из скачанного само исходное фото (Google показывает его на странице результатов)."""
    try:
        own = _dhash(photo_path)
    except Exception:  # noqa: BLE001
        return paths
    keep = []
    for p, u, gps in paths:
        try:
            same = bin(own ^ _dhash(p)).count("1") <= 4
        except Exception:  # noqa: BLE001
            same = False
        if same:
            log.info("пропущено: это ваше же фото (%s)", u[:60])
            Path(p).unlink(missing_ok=True)
        else:
            keep.append((p, u, gps))
    return keep


def _dedupe(paths, sources):
    """Google отдаёт одну и ту же картинку несколько раз (миниатюра, встроенная копия, разные размеры).
    Оставляем одну на группу похожих (хеш ≤5 бит), предпочитая ту, у которой известна страница-источник."""
    groups = []
    for item in paths:
        p, u, gps = item
        try:
            h = _dhash(p)
        except Exception:  # noqa: BLE001
            groups.append([None, [item]])
            continue
        for g in groups:
            if g[0] is not None and bin(g[0] ^ h).count("1") <= 5:
                g[1].append(item)
                break
        else:
            groups.append([h, [item]])
    out = []
    for _, items in groups:
        items.sort(key=lambda x: (0 if sources.get(x[1]) else 1, -Path(x[0]).stat().st_size))
        best = items[0]
        if not sources.get(best[1]):
            donor = next((x for x in items if sources.get(x[1])), None)
            src = sources[donor[1]] if donor else ""
            if src:
                sources[best[1]] = src
                if donor[1] in _APPROX:
                    _APPROX.add(best[1])
        if not best[2]:
            g = next((x[2] for x in items if x[2]), None)
            if g:
                best = (best[0], best[1], g)
        for tbl in (_TITLES, _DOMAINS):                  # описание и сайт плитки не теряем вместе с выброшенным дублем
            if not tbl.get(best[1]):
                v = next((tbl[x[1]] for x in items if tbl.get(x[1])), "")
                if v:
                    tbl[best[1]] = v
        for x in items[1:]:
            Path(x[0]).unlink(missing_ok=True)
        out.append(best)
    if len(out) < len(paths):
        log.info("одинаковых картинок убрано: %d", len(paths) - len(out))
    return out


_ZS_OUT = ("a photo of a building seen from the street", "a photo of an apartment block facade outdoors",
           "a street view photo of a city", "a photo of houses and a road")
_ZS_BAD = ("a photo of a room interior", "a photo of furniture inside an apartment", "a floor plan",
           "a logo or an app icon", "a 3D architectural rendering of a housing complex",
           "an aerial drone view of buildings", "a close-up photo of an object", "a portrait of a person")


def _street_filter(locator, paths):
    """Нулевое обучение на «сыром» CLIP внутри GeoCLIP: оставляет снимки, похожие на улицу и фасады.
    Возвращает (оставшиеся, сколько скрыто). Если текстовая часть CLIP недоступна — ничего не скрывает."""
    try:
        import torch
        if not locator.loaded:
            locator.load()
        enc = locator.model.image_encoder
        clip, proc = enc.CLIP, enc.image_processor
        tok = getattr(proc, "tokenizer", None)
        if tok is None:
            from transformers import CLIPTokenizer
            tok = CLIPTokenizer.from_pretrained("openai/clip-vit-large-patch14")
        dev = locator.model.logit_scale.device
        half = False
        gclip = None
        if dev.type == "cpu" and MATCH.get("device") == "cuda" and torch.cuda.is_available():
            try:                                           # у GeoCLIP свои 1,7 ГБ: на видеокарту кладём половинную копию только CLIP
                import copy
                gclip = copy.deepcopy(clip).half().to("cuda")
                clip, dev, half = gclip, torch.device("cuda"), True
                log.info("отбор уличных снимков: считаю на видеокарте (fp16)")
            except Exception as e:  # noqa: BLE001
                log.info("отбор уличных снимков: видеокарта не подошла (%s) — считаю на CPU", str(e)[:60])
                gclip = None
                torch.cuda.empty_cache()
        elif dev.type == "cuda":
            half = False
        texts = list(_ZS_OUT) + list(_ZS_BAD)
        with torch.no_grad():
            t = tok(texts, padding=True, return_tensors="pt")
            tf = torch.nn.functional.normalize(
                clip.get_text_features(input_ids=t["input_ids"].to(dev), attention_mask=t["attention_mask"].to(dev)), dim=-1)
            keep, hidden = [], 0
            for item in paths:
                if CANCEL.is_set():
                    raise WebSearchError("Остановлено")
                if _TITLES.get(item[1]):                  # у плитки есть описание — это результат поиска, не отбрасываем
                    keep.append(item)
                    continue
                if dev.type == "cpu":
                    _cool()
                try:
                    with Image.open(item[0]) as im:
                        x = proc(images=im.convert("RGB"), return_tensors="pt")["pixel_values"].to(dev)
                    if half:
                        x = x.half()
                    f = torch.nn.functional.normalize(clip.get_image_features(pixel_values=x), dim=-1)
                    p = (100.0 * f @ tf.T).softmax(dim=-1)[0]
                    outdoor = float(p[:len(_ZS_OUT)].sum())
                except Exception as e:  # noqa: BLE001
                    log.debug("снимок не классифицирован: %s", e)
                    keep.append(item)
                    continue
                if outdoor >= 0.3:
                    keep.append(item)
                else:
                    hidden += 1
                    log.info("скрыто (не улица, %.0f%%): %s", outdoor * 100, item[1][:70])
                    Path(item[0]).unlink(missing_ok=True)
        if gclip is not None:                              # освобождаем видеопамять для MegaLoc
            del gclip, clip
            torch.cuda.empty_cache()
        return keep, hidden
    except Exception as e:  # noqa: BLE001
        log.warning("отбор уличных снимков недоступен (%s) — показываю всё", e)
        return paths, 0


_VCOUNTER = iter(range(10**7, 10**9))
_VLOCK = threading.Lock()


_TRUSTED_SRC = re.compile(r"^https?://[\w.-]*(?:wikimedia|wikipedia)\.org/", re.I)


def _verify_approx(cands, locator, say, max_pages=25, per_page=6, budget=60):
    """Приблизительный источник (по соседству в данных страницы) показывается, только если ФОТО действительно есть на
    этой странице: открываем страницу, скачиваем её картинки и сравниваем с миниатюрой (хеш, затем CLIP).
    Не нашли — источник убираем: чужая ссылка хуже, чем никакой. Возвращает (подтверждено, отброшено)."""
    todo = {}
    for c in cands:
        if c.get("source") and not _TRUSTED_SRC.search(c["source"]):    # Википедия/Commons: страница и есть страница файла
            todo.setdefault(c["source"], []).append(c)
    if not todo:
        return 0, 0
    pages = list(todo)[:max_pages]
    for pg in list(todo)[max_pages:]:
        for c in todo[pg]:
            if c.get("source_approx"):
                c["source"], c["source_approx"] = "", False
    say(f"Проверяю, есть ли фото на страницах-источниках: {len(pages)}…", 0.88)

    def tmp_idx():
        with _VLOCK:
            return next(_VCOUNTER)

    deadline = time.time() + budget          # весь этап — не дольше budget секунд: медленные сайты не держат поиск минутами

    def check(pg):
        files, opened = [], False
        if time.time() > deadline or CANCEL.is_set():
            return [False] * len(todo[pg]), False
        try:
            data, _ctype, final = _fetch(pg, MAX_SRC_PAGE, timeout=10)
            opened = True
            imgs = [u for u in urls_from_html(data.decode("utf-8", "replace"), final)
                    if "/static/" not in u and not u.lower().split("?")[0].endswith((".svg", ".gif", ".ico"))][:per_page]
            for u in imgs:
                if time.time() > deadline:
                    break
                r = _download_one(u, tmp_idx(), timeout=8)
                if r:
                    files.append(r[0])
            hits = []
            for c in todo[pg]:
                try:
                    h0 = _dhash(c["file"])
                except Exception:  # noqa: BLE001
                    hits.append(False)
                    continue
                ok = False
                for f in files:
                    try:
                        if bin(h0 ^ _dhash(f)).count("1") <= 10:
                            ok = True
                            break
                    except Exception:  # noqa: BLE001
                        pass
                if not ok and locator is not None and files:
                    try:
                        import numpy as np
                        e0 = locator._encode_image(str(c["file"]))
                        ok = any(float(np.dot(e0, locator._encode_image(str(f)))) >= 0.95 for f in files)
                    except Exception:  # noqa: BLE001
                        pass
                hits.append(ok)
            return hits, opened
        except Exception as e:  # noqa: BLE001
            log.debug("проверка источника %s: %s", pg[:80], e)
            return [False] * len(todo[pg]), opened
        finally:
            for f in files:
                Path(f).unlink(missing_ok=True)

    good = bad = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        for pg, (hits, opened) in zip(pages, ex.map(check, pages), strict=False):
            for c, ok in zip(todo[pg], hits, strict=False):
                approx = c.get("source_approx")
                c["source_approx"] = False
                if ok:
                    c["source_verified"] = True
                    good += 1
                elif approx and opened:           # страница открылась, а фото на ней нет — приблизительный источник убираем
                    c["source"] = ""
                    bad += 1
                elif approx:                      # страница не открылась программе (закрыта или медленная): ссылку оставляем с пометкой
                    c["source_unchecked"] = True
                elif opened:                      # точная ссылка из разметки: оставляем, но предупреждаем
                    c["source_absent"] = True
                    bad += 1
            log.info("проверка источника %s: %s", pg[:80], "фото найдено на странице" if all(hits) else
                     (("не найдено на открывшейся странице" if opened else "страница не открылась") if not any(hits) else "частично"))
    return good, bad


def _merge_same(cands, embs, np):
    """Одно и то же фото в разных размерах и обрезках (хеш не ловит) — по близости CLIP-векторов (≥0.93).
    Из группы остаётся карточка с источником и с большим числом общих точек."""
    order = sorted(range(len(cands)), key=lambda i: (0 if cands[i].get("source") else 1,
                                                    -(cands[i].get("inliers") or 0)))
    kept = []
    for i in order:
        e = embs[i]
        twin = None
        if e is not None:
            for j in kept:
                if embs[j] is not None and float(np.dot(e, embs[j])) >= 0.93:
                    twin = j
                    break
        if twin is None:
            kept.append(i)
        else:
            if not cands[twin].get("source") and cands[i].get("source"):
                cands[twin]["source"] = cands[i]["source"]
                cands[twin]["source_approx"] = cands[i].get("source_approx", False)
            for k in ("tile_title", "site_name", "file_title"):          # у оставшейся карточки должно быть описание
                if not cands[twin].get(k) and cands[i].get(k):
                    cands[twin][k] = cands[i][k]
            Path(cands[i]["file"]).unlink(missing_ok=True)
    if len(kept) < len(cands):
        log.info("похожих карточек объединено: %d", len(cands) - len(kept))
    return [cands[i] for i in sorted(kept)]



def cleanup():
    """Удаляет временные фото (вызывать после анализа)."""
    n = 0
    _SHOTS.clear()
    _FULLIMG.clear()
    _HOST_FAIL.clear()
    _stage_base[0] = 0
    for f in COMPARE_DIR.glob("cand_*.jpg"):
        try:
            f.unlink()
            n += 1
        except OSError:
            pass
    if n:
        log.info("удалено временных фото: %d", n)


def _compare_core(photo_path, urls, locator=None, on_progress=None, page=None, sun=None, area=None, street_only=True,
                  engines=None, sources_in=None, gps_in=None):
    """Сравнивает исходное фото с найденными по URL.

    photo_path — локальный файл фото пользователя.
    urls — список строк с URL картинок; page — ("url"|"file", значение): найти картинки на странице результатов.
    locator — GeoCLIPLocator (для CLIP-эмбеддингов).
    on_progress(text, frac) — колбэк прогресса.
    sun — {"inp", "tz_of", "fallback_tz", "hide_bad"}: проверять найденные места по солнцу (SunCalc).
    area — {"ok": f(lat, lon) -> bool, "hide": bool}: «Где искать» из настроек; места вне области помечаются (и скрываются).

    Возвращает {"candidates": [...], "urls_total": N, "urls_ok": M, "seconds": float}
    """
    say = on_progress or (lambda m, f=None: None)
    t0 = time.time()
    gps_in = gps_in or {}

    if page:
        say("Читаю страницу результатов…", 0.05)
        sources = {}
        if page[0] in ("lens", "auto"):
            page = ("auto", str(photo_path))             # ищем по выбранному фото (или по фото из анализа)
        urls = urls_from_page(page[0], page[1], say=say, sources=sources, engines=engines)
    else:
        sources = dict(sources_in or {})
    urls = [u.strip() for u in urls if u and u.strip().startswith(("http://", "https://", "data:image/"))]
    page_url = page[1] if page and page[0] in ("url", "browser") else ""
    if not urls:
        raise WebSearchError("Нет валидных URL (должны начинаться с http:// или https://)")

    say(f"Скачиваю {len(urls)} фото…", 0.15)
    base = _stage_base[0]
    _stage_base[0] += 1000
    if _USER_CITY[0]:                                   # описание с другим городом отсекаем до скачивания и нейросетей
        keep = [u for u in urls if not _title_other_city(_TITLES.get(u, ""))]
        if len(keep) < len(urls):
            log.info("описание с другим городом, не скачиваю: %d", len(urls) - len(keep))
            _SEARCH_NOTES.append(f"Не показаны карточки, в описании которых другой город (не «{_USER_CITY[0]}»): {len(urls) - len(keep)}.")
            urls = keep
    t_dl = time.time()
    paths = _drop_own_photo(photo_path, download_images(urls, base=base))
    t_dl = time.time() - t_dl
    paths = [(p, u, gps or gps_in.get(u)) for p, u, gps in paths]     # координаты из метаданных Wikimedia
    paths = _dedupe(paths, sources)
    if not paths:
        raise WebSearchError("Ни одно фото не удалось скачать. Проверьте ссылки и интернет.")

    notes = list(_SEARCH_NOTES)
    if len(paths) < len(urls):
        notes.append(f"Не скачалось {len(urls) - len(paths)} из {len(urls)} картинок (недоступный сервер, слишком мелкие значки "
                     f"или повторы). Если среди нужных фото пусто — включите открытие через браузер (Selenium).")
    if street_only and locator is not None:
        say("Отбираю уличные снимки…", 0.4)
        paths, hidden = _street_filter(locator, paths)
        if hidden:
            notes.append(f"Скрыто как не уличные (комнаты, значки, рендеры): {hidden}. Показать их можно в Настройках.")
        if not paths:
            raise WebSearchError("Среди найденных картинок нет уличных снимков (все похожи на интерьеры, значки или рендеры).")

    say(f"Сравниваю {len(paths)} фото с исходным…", 0.5)

    candidates, embs = [], []
    if locator is not None:
        try:
            if not locator.loaded:
                locator.load()
            import numpy as np
            from . import mapillary
            ref = locator._encode_image(str(photo_path))
            from . import matcher
            ml_ref = None
            if MATCH["model"] in ("auto", "megaloc"):
                if matcher.available() and matcher.load(MATCH["device"], MATCH["threads"], MATCH["model_dir"], say):
                    ml_ref = matcher.encode(str(photo_path))
                else:
                    why = matcher.last_error() or "не установлены torch/safetensors/huggingface_hub"
                    notes.append(f"Нейросеть MegaLoc не загрузилась ({why}) — сравнение идёт через GeoCLIP, он хуже "
                                 f"отличает соседние дома.")
            for i, (p, u, gps) in enumerate(paths):
                say(f"Сравнение {i + 1}/{len(paths)}…", 0.5 + 0.45 * (i + 1) / len(paths))
                _cool(say)
                clip_sim = -1.0
                try:
                    emb = locator._encode_image(str(p))
                    clip_sim = float(np.dot(ref, emb))
                except Exception as e:  # noqa: BLE001
                    log.debug("эмбеддинг %s не посчитан: %s", p, e)
                sim, sim_name = clip_sim, "CLIP"
                if ml_ref is not None:
                    try:
                        sim, sim_name = matcher.similarity(ml_ref, matcher.encode(str(p))), "MegaLoc"
                    except Exception as e:  # noqa: BLE001
                        log.debug("MegaLoc %s: %s", p, e)
                        sim, sim_name = -1.0, "CLIP"
                inl = None
                try:
                    inl = mapillary.sift_inliers(str(photo_path), str(p))
                except Exception:  # noqa: BLE001
                    pass
                embs.append(emb if clip_sim >= 0 else None)
                candidates.append({
                    "url": page_url if u.startswith("data:") else u,
                    "source": sources.get(u, ""),
                    "source_approx": u in _APPROX,
                    "embedded": u.startswith("data:"),
                    "file": str(p),
                    "sim": sim,
                    "sim_name": sim_name,
                    "clip": clip_sim,
                    "inliers": inl,
                    "gps": gps,
                    "verdict": _verdict(sim, inl) if sim_name == "CLIP" else "",
                })
                if _TITLES.get(u):
                    candidates[-1]["tile_title"] = _TITLES[u]
                if _DOMAINS.get(u):
                    candidates[-1]["site_name"] = _DOMAINS[u]
                if u in gps_in:
                    if gps:
                        candidates[-1]["gps_from"] = "координаты файла в метаданных Wikimedia"
                    if gps_in[u].get("title"):
                        candidates[-1]["file_title"] = gps_in[u]["title"]
            ml = [c["sim"] for c in candidates if c["sim_name"] == "MegaLoc" and c["sim"] >= 0]
            mu, sd = (float(np.mean(ml)), float(np.std(ml))) if len(ml) >= 5 else (None, None)
            if ml:
                log.info("MegaLoc: сходство по %d фото: мин %.2f, медиана %.2f, 90%% %.2f, макс %.2f", len(ml), min(ml),
                         float(np.median(ml)), float(np.percentile(ml, 90)), max(ml))
            for c in candidates:
                if c["sim_name"] == "MegaLoc":
                    z = (c["sim"] - mu) / sd if sd else None
                    c["z"] = None if z is None else round(float(z), 2)
                    c["verdict"] = _verdict_ml(c["sim"], c["inliers"], z)
            keep_i = [i for i, c in enumerate(candidates)
                      if not (c["sim_name"] == "MegaLoc" and c["sim"] < MATCH["min_show"])]
            if len(keep_i) < len(candidates):
                log.info("слабее %.0f%% по MegaLoc — не показываю: %d из %d", MATCH["min_show"] * 100,
                         len(candidates) - len(keep_i), len(candidates))
                for i, c in enumerate(candidates):
                    if i not in keep_i:
                        Path(c["file"]).unlink(missing_ok=True)
                candidates = [candidates[i] for i in keep_i]
                embs = [embs[i] for i in keep_i]
            candidates = _merge_same(candidates, embs, np)
            candidates.sort(key=lambda x: (_RANK.get(x["verdict"], 3), -(x["sim"] or 0),
                                           -(x["inliers"] if (x["inliers"] is not None and x["inliers"] >= 0) else -1)))
        except Exception as e:  # noqa: BLE001
            log.warning("сравнение не удалось: %s", e)

    t_post = time.time()
    t_cmp = t_post - t0 - t_dl
    if candidates:
        try:
            g, b = _verify_approx(candidates, locator, say)
            if g or b:
                notes.append(f"Проверка страниц-источников: фото найдено на {g}, не найдено на {b} открывшихся "
                             f"(страница могла измениться или подгружает картинки скриптом).")
        except Exception as e:  # noqa: BLE001
            log.warning("проверка приблизительных источников не удалась: %s", e)
            for c in candidates:
                if c.get("source_approx"):
                    c["source"], c["source_approx"] = "", False
        try:
            _locate_sources(candidates, say)
            _geocode_titles(candidates, say, notes=notes)
            _flag_foreign(candidates, say)
            other = [c for c in candidates if c.get("other_city")]
            if other:
                for c in other:
                    Path(c["file"]).unlink(missing_ok=True)
                candidates[:] = [c for c in candidates if not c.get("other_city")]
                notes.append(f"Не показаны карточки другого города (по описанию и карте): {len(other)}.")
            _reverse_addresses(candidates, say, limit=60)
            if area:
                out_n = 0
                for c in candidates:
                    if c.get("gps"):
                        c["in_area"] = bool(area["ok"](c["gps"]["lat"], c["gps"]["lon"]))
                        out_n += not c["in_area"]
                if out_n:
                    notes.append(f"Вне выбранной области поиска: {out_n}" + (" (скрыты)." if area.get("hide") else "."))
                    if area.get("hide"):
                        candidates = [c for c in candidates if c.get("in_area", True)]
            if sun:
                candidates, more = _sun_and_address(candidates, sun, say)
                notes += more
        except Exception as e:  # noqa: BLE001
            log.warning("проверка по солнцу не удалась: %s", e)
            notes.append("Проверка по солнцу и адреса не выполнены (ошибка, см. журнал).")
    log.info("сравнение: url=%d, скачано=%d, за %.1f с (скачивание %.0f с, сравнение ≈%.0f с, проверка адресов и страниц %.0f с)",
             len(urls), len(paths), time.time() - t0, t_dl, t_cmp, time.time() - t_post)
    say("Готово", 1.0)
    return {
        "candidates": candidates,
        "urls_total": len(urls),
        "urls_ok": len(paths),
        "notes": notes,
        "sun_used": bool(sun),
        "seconds": round(time.time() - t0, 1),
    }


MAX_SRC_PAGE = 2 * 1024 * 1024
MAX_SRC_PAGES = 25
_NUM = r"(-?\d{1,3}\.\d{3,9})"
_COORD_PATTERNS = (
    re.compile(r"(?:latitude|geo\.lat)[\"'][^>]{0,60}?content=[\"']\s*" + _NUM + r"[\"'][\s\S]{0,200}?(?:longitude|geo\.lon)[\"'][^>]{0,60}?content=[\"']\s*" + _NUM, re.I),
    re.compile(r"(?:place:location:|og:latitude|geo\.position|ICBM)[^>]{0,40}?content=[\"']\s*" + _NUM + r"\s*[;,]\s*" + _NUM, re.I),
    re.compile(r"!3d" + _NUM + r"!4d" + _NUM),
    re.compile(r"@" + _NUM + r"," + _NUM + r"[,z/]"),
    re.compile(r"[\"']?lat(?:itude)?[\"']?\s*[:=]\s*[\"']?" + _NUM + r"[\"']?\s*[,;&]\s*[\"']?(?:lng|lon|long|longitude)[\"']?\s*[:=]\s*[\"']?" + _NUM, re.I),
    re.compile(r"[?&](?:ll|q|center|query)=" + _NUM + r"(?:,|%2C)" + _NUM, re.I),
    re.compile(r"(?:mlat=)" + _NUM + r"&(?:amp;)?mlon=" + _NUM, re.I),
)


def coords_from_html(html: str):
    """Первая правдоподобная пара координат на странице или None. Это лишь подсказка: на странице могут быть
    координаты автора, музея, соседней карточки — поэтому результат всегда помечается «приблизительно»."""
    for rx in _COORD_PATTERNS:
        for m in rx.finditer(html or ""):
            try:
                a, b = float(m.group(1)), float(m.group(2))
            except ValueError:
                continue
            if abs(a) <= 90 and abs(b) <= 180 and not (a == 0 and b == 0):
                return {"lat": a, "lon": b}
    return None


_STREET_W = r"(?:улица|ул\.|проспект|пр-т|пр\.|переулок|пер\.|бульвар|б-р|шоссе|проезд|набережная|наб\.|площадь|пл\.|тупик|аллея|микрорайон|мкр\.?)"
_ADDR_RU = re.compile(
    r"(?:(?P<region>[А-ЯЁ][А-Яа-яё\- ]{2,40}(?:область|край|республика|округ|АО)),\s*)?"
    r"(?P<city>[А-ЯЁ][А-Яа-яё\-]+(?: [А-ЯЁ][А-Яа-яё\-]+)?),\s*"
    r"(?:(?:" + _STREET_W + r")\s+[А-ЯЁа-яё0-9][А-ЯЁа-яё0-9\- .]{1,40}?|[А-ЯЁ][А-Яа-яё0-9\- .]{1,40}?\s" + _STREET_W + r")"
    r",\s*(?:д\.\s*)?(?P<house>\d+[А-Яа-я]?(?:[/к]\d+)?)(?![\d])")


def address_from_html(html: str):
    """Адрес объекта на странице (для объявлений и карточек домов) или None.
    Сначала микроразметка schema.org (streetAddress/addressLocality), затем текст «область, город, улица, дом»."""
    h = html or ""
    st = re.search(r'"streetAddress"\s*:\s*"([^"]{3,120})"', h)
    if st:
        loc = re.search(r'"addressLocality"\s*:\s*"([^"]{2,80})"', h)
        reg = re.search(r'"addressRegion"\s*:\s*"([^"]{2,80})"', h)
        return ", ".join(x.group(1) for x in (st, loc, reg) if x)
    text = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", h, flags=re.I)
    text = unescape(re.sub(r"<[^>]+>", "\n", text))
    for line in text.splitlines():
        m = _ADDR_RU.search(line)
        if m:
            parts = [m.group("region"), m.group("city")]
            street = line[m.end("city"):m.end()].lstrip(", ").strip()
            return ", ".join(x.strip() for x in (street, parts[1], parts[0]) if x)
    return None


_TR = dict(zip("абвгдезийклмнопрстуфыэ", "abvgdezijklmnoprstufye", strict=False))
_TR.update({"ё": "e", "ж": "zh", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ь": "", "ю": "yu", "я": "ya"})


def _latin(text: str) -> str:
    """Для сравнения названий: нижний регистр, кириллица → латиница, без диакритики (Rīga → riga)."""
    import unicodedata

    t = "".join(_TR.get(ch, ch) for ch in (text or "").lower())
    return "".join(ch for ch in unicodedata.normalize("NFKD", t) if not unicodedata.combining(ch))


_BT = [("shch", "щ"), ("sch", "щ"), ("shh", "щ"), ("yo", "ё"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ch", "ч"), ("sh", "ш"),
       ("yu", "ю"), ("ya", "я"), ("ye", "е"), ("ij", "ий"), ("yj", "ый"), ("a", "а"), ("b", "б"), ("v", "в"), ("g", "г"),
       ("d", "д"), ("e", "е"), ("z", "з"), ("i", "и"), ("j", "й"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"),
       ("o", "о"), ("p", "п"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"), ("f", "ф"), ("c", "ц"), ("y", "ы"),
       ("h", "х"), ("w", "в"), ("x", "кс"), ("q", "к")]


def _cyr(text: str) -> str:
    """Латиница ссылки → русские буквы (приблизительно: «krasnaya presnya» → «красная пресня»). Для поиска и показа."""
    out, t, i = [], (text or "").lower(), 0
    while i < len(t):
        for lat, ru in _BT:
            if t.startswith(lat, i):
                out.append(ru)
                i += len(lat)
                break
        else:
            out.append(t[i])
            i += 1
    return "".join(out)


_STREET_SLUG = {"ulica", "ul", "ulitsa"}
_GEO_LOCK = threading.Lock()
_geo_last = [0.0]


def _nominatim(q: str):
    if CANCEL.is_set():
        raise WebSearchError("Остановлено")
    with _GEO_LOCK:
        wait = 1.1 - (time.time() - _geo_last[0])
        if wait > 0:
            time.sleep(wait)
        _geo_last[0] = time.time()
        r = requests.get("https://nominatim.openstreetmap.org/search",
                         params={"q": q, "format": "jsonv2", "limit": 1, "addressdetails": 1, "accept-language": "ru"},
                         headers={"User-Agent": "GRASINT/1.0 (personal research tool)"}, timeout=15)
    r.raise_for_status()
    data = r.json()
    return data[0] if data else None


_geo_cache = {}


def geocode_address(addr: str):
    """Адрес «улица дом, город[, область]» → {lat, lon, label, exact} через Nominatim (OpenStreetMap) или None.
    Если адрес латиницей (из ссылки), пробуется и русское написание; если дом не нашёлся — поиск без номера дома
    (тогда exact=False: точность до улицы). Область в запрос не входит (в OSM она называется иначе).
    Результат принимается, только если в нём есть название города из адреса — иначе это чужое место."""
    parts = [x.strip() for x in addr.split(",") if x.strip()]
    if len(parts) < 2:
        return None
    if addr in _geo_cache:
        return _geo_cache[addr]
    street, city = parts[0], next((x for x in parts[1:] if not re.search(r"\d", x)), parts[1])
    no_house = re.sub(r"\s+\d+[\w/\-]*$", "", street)
    latin = not re.search(r"[а-яё]", addr.lower())
    queries = []
    for st in ([street, no_house] if no_house != street else [street]):
        if latin:
            queries.append(f"{_cyr(st)}, {_cyr(city)}")
        queries.append(f"{st}, {city}")
    stem = _latin(city)[:4]
    res = None
    for q in queries:
        d = _nominatim(q)
        if not d:
            continue
        name = _latin(d.get("display_name") or "")
        if stem and stem not in name:
            log.debug("адрес «%s»: Nominatim нашёл другое место (%s)", q, name[:80])
            continue
        res = {"lat": float(d["lat"]), "lon": float(d["lon"]), "label": d.get("display_name", ""),
               "exact": bool((d.get("address") or {}).get("house_number"))}
        break
    _geo_cache[addr] = res
    return res


def address_from_url(url: str):
    """Адрес из самого адреса страницы, если сайт закрыт для программ (Домклик и подобные кладут его в ссылку):
    …/building/amurskaya-oblast--tynda-gorodskoj-okrug--tynda--ulica-krasnaya-presnya--36/…
    Возвращает запрос для геокодера на латинице («Krasnaya Presnya 36, tynda, amurskaya oblast») или None."""
    try:
        u = urlparse(url)
        for seg in u.path.split("/"):
            if seg.count("--") < 1 or not re.search(r"--\d+[a-z0-9\-]*$", seg):
                continue
            parts = seg.split("--")
            house, street, rest = parts[-1].split("-")[0], parts[-2], parts[:-2]
            words = [w for w in street.split("-") if w and w not in _STREET_SLUG]
            if not words:
                continue
            area = [x for x in rest if not re.search(r"rajon|okrug", x)]
            if len(area) >= 2:
                region, city = area[0], area[-1]
            elif area:
                region, city = "", area[0]
            else:
                sub_ = (u.hostname or "").split(".")
                region, city = "", (sub_[0] if len(sub_) > 2 else "")
            if not city:
                continue
            return f"{' '.join(words)} {house}, {city.replace('-', ' ')}" + (f", {region.replace('-', ' ')}" if region else "")
        # без номера дома: …/ul-koltsevaya на сайте tynda.olan.ru
        host = (u.hostname or "").split(".")
        m = re.search(r"/(?:ul|ulica|ulitsa|prospekt|pr|pereulok|per|bulvar|shosse)-([a-z0-9\-]+)", u.path.lower())
        if m and len(host) > 2:
            return f"{m.group(1).replace('-', ' ')}, {host[0]}"
    except Exception:  # noqa: BLE001
        pass
    return None


def _from_slug(url):
    """Адрес из самой ссылки → (координаты|None, откуда, адрес) или None."""
    q = address_from_url(url)
    if not q:
        return None
    g = geocode_address(q)
    if g:
        how = "адрес из ссылки" + ("" if g["exact"] else " (дом не найден, точность до улицы)")
        return {"lat": g["lat"], "lon": g["lon"]}, how + " → OpenStreetMap", q
    return None, "адрес из ссылки (на карте не найден)", q


_PAGE_TITLES = {}      # адрес страницы-источника → её заголовок/описание (для карточек, у которых описания из выдачи нет)
_RX_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_RX_OGD = re.compile(r'<meta[^>]+(?:property|name)=["\'](?:og:title|og:description|description)["\'][^>]*content=["\']([^"\']{10,300})', re.I)


def _remember_title(url, html):
    try:
        m = _RX_TITLE.search(html[:200000])
        t = unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
        if len(t) < 8:
            m = _RX_OGD.search(html[:200000])
            t = unescape(m.group(1)).strip() if m else ""
        if len(t) >= 8:
            _PAGE_TITLES[url] = t[:200]
    except Exception:  # noqa: BLE001
        pass


def _source_coords(url):
    """Страница-источник → (координаты, откуда, адрес) или None. Порядок: координаты в тексте страницы →
    адрес на странице (геокодируем) → адрес из самой ссылки. Любая ошибка сети не должна ломать сравнение."""
    try:
        try:
            html = _fetch(url, MAX_SRC_PAGE)[0].decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001  — сайт не пустил (401/403/таймаут)
            log.debug("источник %s: %s", url, e)
            return _from_slug(url)
        _remember_title(url, html)
        xy = coords_from_html(html)
        if xy:
            return xy, "координаты на странице-источнике (приблизительно)", None
        addr = address_from_html(html)
        if addr:
            g = geocode_address(addr)
            if g:
                how = "адрес со страницы" + ("" if g["exact"] else " (дом не найден, точность до улицы)")
                return {"lat": g["lat"], "lon": g["lon"]}, how + " → OpenStreetMap", addr
        return _from_slug(url)
    except Exception as e:  # noqa: BLE001
        log.debug("источник %s: %s", url, e)
        return None


_STREET_KW = (r"(?:улица|ул\.?|проспект|пр-т|пр-кт|переулок|пер\.?|бульвар|б-р|шоссе|площадь|пл\.?|набережная|наб\.?|"
              r"проезд|тупик|аллея|микрорайон|мкр\.?)")
_TITLE_ADDR = re.compile(rf"\b({_STREET_KW})\s+([^,\d;()|]{{2,40}}?)\s*,?\s*(?:д\.?\s*)?(\d+[а-я]?(?:\s?[/к]\s?\d+)?)(?![а-яa-z\d])",
                         re.I)
_TITLE_NOHOUSE = re.compile(rf"\b({_STREET_KW})\s+([А-ЯЁA-Z][^,\d;()|]{{1,40}}?)(?=\s*(?:[,;()|]|\s[-–—]\s|\s(?:в|на|от|г\.?)\s|$))")
_NAME_FIRST = re.compile(r"\b([А-ЯЁ][а-яё]+(?:\s[А-ЯЁ][а-яё]+)?)\s+(улица|ул\.|проспект|переулок|бульвар|шоссе|проезд)\s*,?\s*(\d+[а-я]?)?(?![а-яa-z\d])")
_CITY_AFTER = re.compile(r"\d+[а-я]?(?:\s?[/к]\s?\d+)?(?![а-яa-z\d])\s*(?:[,\-–—]\s*|\s+)(?:г\.?\s*)?([А-ЯЁ][а-яё]+(?:[\- ][А-ЯЁ][а-яё]+)?)")
_CITY_LOC = re.compile(r"\b(?:в|во|г\.|город)\s+([А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё][а-яё]+)?)")
_NOT_CITY = {"в", "на", "от", "дом", "квартира", "квартиру", "продажа", "купить", "снять", "аренда", "домклик", "циан", "авито",
             "яндекс", "недвижимость", "фото", "карта", "карты", "москва"}
_USER_CITY = [""]          # город из «Область и город» (если указан): он главнее города из описания и запасной, если города там нет
_OVERPASS_URL = ["https://overpass-api.de/api/interpreter"]


def _city_variants(word: str):
    """«Москве» → [«Москва», «Тынд», …]: в описаниях город обычно в предложном падеже («дом в Тынде»)."""
    w = (word or "").strip()
    out = [w]
    lw = w.lower()
    if lw.endswith("е") and len(w) > 3:
        base = w[:-1]
        out += [base + "а", base, base + "о", base + "ь", base + "я"]
        if lw.endswith("ске") or lw.endswith("цке") or lw.endswith("нске"):
            out.insert(1, base)
    if lw.endswith("и") and len(w) > 3:
        out += [w[:-1] + "ь", w[:-1] + "я"]
    seen, res = set(), []
    for x in out:
        if x.lower() not in seen:
            seen.add(x.lower())
            res.append(x)
    return res


def parse_title_address(title: str):
    """Описание → {"street": «улица Красная Пресня», "house": «36»|"", "city": «Москва»|"", "city_forms": [...]} или None.
    Город берётся из описания («… 36 Москва», «… в Тынде»); если его нет — пустая строка (дальше подставится город запроса)."""
    t = title or ""
    m = _TITLE_ADDR.search(t)
    house, rest_from = "", None
    if m:
        kw, name, house = m.group(1), m.group(2).strip(), re.sub(r"\s+", "", m.group(3))
        rest_from = m.start()
    else:
        m = _TITLE_NOHOUSE.search(t)
        if m:
            kw, name, rest_from = m.group(1), m.group(2).strip(), m.start()
        else:
            m2 = _NAME_FIRST.search(t)                       # «Красная Пресня улица, 36»
            if not m2:
                return None
            kw, name, house, rest_from = m2.group(2), m2.group(1), (m2.group(3) or ""), m2.start()
    name = re.sub(r"\s+(?:в|на|от|г)$", "", name, flags=re.I).strip(" .-–—")
    if len(name) < 2:
        return None
    tail = t[rest_from:]
    city = ""
    c = _CITY_AFTER.search(tail)
    if c and c.group(1).strip().lower() not in _NOT_CITY:
        city = c.group(1).strip()
    if not city:
        for c in _CITY_LOC.finditer(t):
            w = c.group(1).strip()
            if w.lower() not in _NOT_CITY:
                city = w
                break
    street = f"{kw} {name}"
    return {"street": street, "name": name, "house": house, "city": city, "city_forms": _city_variants(city) if city else []}



_STREET_WORDS = {"улица", "ул", "проспект", "пр", "просп", "пр-т", "переулок", "пер", "шоссе", "площадь", "пл", "бульвар",
                 "б-р", "набережная", "наб", "проезд", "тупик", "аллея", "мкр", "микрорайон"}
# крупные города (чтобы узнать, что карточка про другое место): название, формы, в которых оно встречается в описаниях.
# Улицы «Московская», «Новосибирская» сюда не попадают: берутся только формы самого города и только не рядом со словом «улица».
_BIG_CITIES = (
    ("Москва", r"москв(?:а|е|ы|ой)|цао|сао|свао|вао|ювао|юао|юзао|зао|сзао|зелао|тинао"),
    ("Санкт-Петербург", r"санкт-петербург(?:е|а)?|петербург(?:е|а)?|спб|питер(?:е)?"),
    ("Новосибирск", r"новосибирск(?:е|а)?"), ("Екатеринбург", r"екатеринбург(?:е|а)?"),
    ("Казань", r"казань|казани"), ("Нижний Новгород", r"нижн(?:ий|ем|его) новгород(?:е|а)?"),
    ("Челябинск", r"челябинск(?:е|а)?"), ("Самара", r"самара|самаре|самары"), ("Омск", r"омск(?:е|а)?"),
    ("Ростов-на-Дону", r"ростов(?:е)?-на-дону"), ("Уфа", r"уфа|уфе|уфы"), ("Красноярск", r"красноярск(?:е|а)?"),
    ("Пермь", r"пермь|перми"), ("Воронеж", r"воронеж(?:е|а)?"), ("Волгоград", r"волгоград(?:е|а)?"),
    ("Краснодар", r"краснодар(?:е|а)?"), ("Саратов", r"саратов(?:е|а)?"), ("Тюмень", r"тюмень|тюмени"),
    ("Тольятти", r"тольятти"), ("Ижевск", r"ижевск(?:е|а)?"), ("Барнаул", r"барнаул(?:е|а)?"),
    ("Ульяновск", r"ульяновск(?:е|а)?"), ("Иркутск", r"иркутск(?:е|а)?"), ("Хабаровск", r"хабаровск(?:е|а)?"),
    ("Владивосток", r"владивосток(?:е|а)?"), ("Ярославль", r"ярославл(?:ь|е|я)"), ("Махачкала", r"махачкал(?:а|е|ы)"),
    ("Томск", r"томск(?:е|а)?"), ("Оренбург", r"оренбург(?:е|а)?"), ("Кемерово", r"кемерово"),
    ("Новокузнецк", r"новокузнецк(?:е|а)?"), ("Рязань", r"рязань|рязани"), ("Набережные Челны", r"набережные челны|набережных челнах|челны"),
    ("Астрахань", r"астрахань|астрахани"), ("Пенза", r"пенза|пензе|пензы"), ("Липецк", r"липецк(?:е|а)?"),
    ("Чебоксары", r"чебоксар(?:ы|ах)"), ("Калининград", r"калининград(?:е|а)?"), ("Сочи", r"сочи"),
    ("Благовещенск", r"благовещенск(?:е|а)?"), ("Нижневартовск", r"нижневартовск(?:е|а)?"), ("Сургут", r"сургут(?:е|а)?"),
    ("Якутск", r"якутск(?:е|а)?"), ("Чита", r"чита|чите|читы"), ("Улан-Удэ", r"улан-удэ"), ("Магадан", r"магадан(?:е|а)?"),
    ("Южно-Сахалинск", r"южно-сахалинск(?:е|а)?"), ("Севастополь", r"севастопол(?:ь|е|я)"), ("Симферополь", r"симферопол(?:ь|е|я)"),
    ("Киев", r"киев(?:е|а)?"), ("Минск", r"минск(?:е|а)?"), ("Харьков", r"харьков(?:е|а)?"), ("Одесса", r"одесса|одессе|одессы"),
    ("Алматы", r"алматы"), ("Астана", r"астана|астане|астаны"), ("Ташкент", r"ташкент(?:е|а)?"),
    ("Московская область", r"московск(?:ая|ой|ую) област(?:ь|и)"),
)
_BIG_RX = [(name, re.compile(r"(?<![\w-])(?:" + forms + r")(?![\w-])", re.I)) for name, forms in _BIG_CITIES]


def _foreign_city(text: str, user_city: str = "") -> str:
    """Название крупного города из описания/адреса страницы, если он не тот, где вы ищете; иначе пустая строка.
    «улица Красная Пресня, 23 ст1а - Москва» → «Москва»; «красная пресня 23, пресненский, цао» → «Москва»."""
    t = (text or "").lower().replace("ё", "е")
    if not t.strip():
        return ""
    uc = _latin(user_city)[:4] if user_city else ""
    for name, rx in _BIG_RX:
        if uc and _latin(name)[:4] == uc:
            continue
        for m in rx.finditer(t):
            before = re.findall(r"[\w.-]+", t[:m.start()])[-1:] or [""]
            after = re.findall(r"[\w.-]+", t[m.end():])[:1] or [""]
            if before[0].strip(".") in _STREET_WORDS or after[0].strip(".") in _STREET_WORDS:
                continue                                        # «улица Москва», «Москва улица» — это название улицы
            return name
    return _known_city(text, user_city)       # остальные города — по справочнику


_KNOWN = {}          # форма слова (нижний регистр) → название города: из справочника, см. set_known_cities
_ADJ_END = ("ый", "ий", "ой", "ая", "яя", "ое", "ее", "ые", "ие")


def set_known_cities(names):
    """Русские названия городов (из справочника) → все падежные формы, по которым их узнают в описаниях.
    «Смоленск» → смоленск, смоленске, смоленска, смоленску, смоленском. Прилагательные («Железнодорожный») не берём."""
    _KNOWN.clear()
    for n in names or ():
        if n.endswith(_ADJ_END):
            continue
        low = n.lower().replace("ё", "е")
        if low[-1] in "ая":
            stem, ends = low[:-1], ("а", "я", "е", "ы", "и", "у", "ю", "ой", "ою")
        elif low[-1] == "ь":
            stem, ends = low[:-1], ("ь", "и", "ью")
        elif low[-1] in "ое":
            stem, ends = low[:-1], (low[-1], "е", "а", "у")
        else:
            stem, ends = low, ("", "е", "а", "у", "ом", "ем")
        for e in ends:
            _KNOWN.setdefault(stem + e, n)


_CAP_WORD = re.compile(r"(?<![\w-])[А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё][а-яё]+)?(?![\w-])")


def _known_city(text: str, user_city: str = "") -> str:
    """Город из справочника, названный в тексте с заглавной буквы и не рядом со словом «улица»."""
    if not _KNOWN or not text:
        return ""
    uc = _latin(user_city)[:4] if user_city else ""
    for m in _CAP_WORD.finditer(text.replace("ё", "е").replace("Ё", "Е")):
        name = _KNOWN.get(m.group(0).lower())
        if not name or (uc and _latin(name)[:4] == uc):
            continue
        before = (re.findall(r"[\w.-]+", text[:m.start()].lower())[-1:] or [""])[0].strip(".")
        after = (re.findall(r"[\w.-]+", text[m.end():].lower())[:1] or [""])[0].strip(".")
        if before in _STREET_WORDS or after in _STREET_WORDS:
            continue
        return name
    return ""


_USER_CENTER = {}


def _user_center():
    """Центр города из «Область и город» (lat, lon) или None. Один запрос на город за запуск."""
    uc = _USER_CITY[0]
    if not uc:
        return None
    if uc not in _USER_CENTER:
        try:
            d = _nominatim(uc)
            _USER_CENTER[uc] = (float(d["lat"]), float(d["lon"])) if d else None
        except Exception as e:  # noqa: BLE001
            log.debug("центр города «%s» не определён: %s", uc, (str(e).splitlines() or [""])[0][:80])
            _USER_CENTER[uc] = None
    return _USER_CENTER[uc]


def _km(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _flag_foreign(cands, say=None, max_km=60):
    """Помечает other_city у карточек, которые не про город запроса: в описании или на странице назван другой город,
    либо координаты страницы/файла далеко от этого города. Без указанного города ничего не делает."""
    uc = _USER_CITY[0]
    if not uc:
        return
    center = _user_center()
    for c in cands:
        if c.get("other_city"):
            continue
        blob = " ".join(str(c.get(k) or "") for k in ("tile_title", "page_address", "gps_address", "file_title", "address"))
        fc = _foreign_city(blob, uc)
        why = ""
        if fc:
            why = f"в описании или на странице город «{fc}», а вы ищете в «{uc}»"
        elif center and c.get("gps") and not str(c.get("gps_from") or "").startswith("адрес из описания"):
            d = _km(center, (c["gps"]["lat"], c["gps"]["lon"]))
            if d > max_km:
                why = f"координаты страницы/файла в {d:.0f} км от «{uc}»"
        if why:
            c["other_city"] = True
            c["addr_check"] = (c.get("addr_check") or "") + (" · " if c.get("addr_check") else "") + why
            log.info("другой город: %s (%s)", why, (c.get("source") or c.get("url") or "")[:80])


def _title_other_city(title):
    """Описание называет другой город, чем в «Область и город» («… 23 в Нижневартовске»): такая карточка не про ваш город."""
    uc = _USER_CITY[0]
    if not uc or not title:
        return False
    if _foreign_city(title, uc):                          # «… - Москва», «в Челнах»: другой крупный город
        return True
    p = parse_title_address(title)
    if not p or not p["city"]:
        return False
    st = _latin(uc)[:4]
    return not any(_latin(f)[:4] == st for f in p["city_forms"])


_OVP_DOWN = [0.0]      # до какого времени не трогаем Overpass: он только что не ответил (иначе каждая проверка ждёт минуты)
_STREET_CACHE = {}


def _street_in_city(name: str, city: str, center=None):
    """Есть ли улица с таким названием в городе (карта OpenStreetMap, Overpass: highway в радиусе от центра города).
    Возвращает (True/False/None, (lat, lon) одной из её точек). None — проверить не удалось (сервер не ответил)."""
    key = (name.lower(), city.lower())
    if key in _STREET_CACHE:
        return _STREET_CACHE[key]
    if time.time() < _OVP_DOWN[0]:
        return None, None
    try:
        if center is None:
            d = _nominatim(city)
            if not d:
                return None, None
            if _latin(city)[:4] not in _latin(d.get("display_name") or ""):
                return None, None
            center = (float(d["lat"]), float(d["lon"]))
        words = [w for w in re.split(r"[\s\-]+", name) if len(w) > 2]
        if not words:
            return None, None
        stems = [re.escape(w[:max(4, len(w) - 2)]) for w in words]
        rx = ".*".join(stems) if len(stems) == 1 else "(" + ".*".join(stems) + "|" + ".*".join(reversed(stems)) + ")"   # POSIX: без lookahead
        q = (f'[out:json][timeout:30];way["highway"]["name"~"{overpass.qstr(rx)}",i]'
             f"(around:15000,{center[0]:.5f},{center[1]:.5f});out center 3;")
        els = overpass.fetch(q, _OVERPASS_URL[0], attempts=1, timeout=15, cancel=CANCEL)
        res = (False, None)
        for e in els:
            cen = e.get("center") or {}
            if "lat" in cen:
                res = (True, (float(cen["lat"]), float(cen["lon"])))
                break
        _STREET_CACHE[key] = res
        return res
    except overpass.Cancelled:
        return None, None
    except overpass.OverpassError as e:
        _OVP_DOWN[0] = time.time() + 240          # серверы карт не отвечают: ближайшие 4 минуты не ждём их впустую
        log.warning("проверка улиц на карте отложена на 4 минуты: %s", (str(e).splitlines() or [""])[0][:80])
        return None, None
    except Exception as e:  # noqa: BLE001
        log.debug("проверка улицы «%s» в «%s» не удалась: %s", name, city, (str(e).splitlines() or [""])[0][:80])
        return None, None


def _geocode_titles(cands, say, limit=30, notes=None):
    """Описание плитки («Купить квартиру улица Красная Пресня, 36 Москва» / «ул. Красная Пресня, 10 в Тынде») → улица, дом,
    город → проверка: есть ли такая улица в этом городе (OpenStreetMap + Overpass), координаты, совпадает ли город с тем, где
    вы ищете. Если города в описании нет — берётся город из запроса. Результат пишется в page_address, gps и addr_check."""
    todo = [c for c in cands if c.get("tile_title")]
    todo.sort(key=lambda c: (bool(c.get("gps")), -(c.get("sim") or 0)))
    jobs = []
    for c in todo:
        p = parse_title_address(c["tile_title"])
        if not p:
            continue
        c["desc_street"] = p["street"] + (f", {p['house']}" if p["house"] else "")
        jobs.append((c, p))
    jobs = jobs[:limit]
    if not jobs:
        return
    say(f"Проверяю адреса из описаний ({len(jobs)})…", 0.92)
    user_city = _USER_CITY[0]
    t_start = time.time()
    for n_done, (c, p) in enumerate(jobs):
        if time.time() - t_start > 90 or CANCEL.is_set():       # геокодер отвечает ~1 запрос в секунду: дольше полутора минут не ждём
            log.info("проверка адресов из описаний остановлена по времени: проверено %d из %d", n_done, len(jobs))
            if notes is not None:
                notes.append(f"Адреса из описаний проверены не все: {n_done} из {len(jobs)} (ограничение по времени).")
            break
        title_city = p["city"]
        forms = list(p["city_forms"])
        note = ""
        fc = _foreign_city(f'{c.get("tile_title") or ""} {c.get("page_address") or ""}', user_city) if user_city else ""
        if fc:                                         # город назван (в описании или на странице), и это не ваш: не проверяем «в вашем»
            c["other_city"] = True
            c["addr_check"] = f"в описании или на странице город «{fc}», а вы ищете в «{user_city}»"
            log.info("описание → %s → %s", p["street"], c["addr_check"])
            continue
        if user_city:
            if title_city and not any(_latin(f)[:4] == _latin(user_city)[:4] for f in forms):
                c["other_city"] = True
                note = f" · в описании город «{title_city}», а вы ищете в «{user_city}»"
            else:
                forms = [user_city]
            if not title_city:
                forms, note = [user_city], " · города в описании нет, взят город из запроса"
        elif not forms:
            note = " · города в описании нет"
        if not forms:
            c["addr_check"] = f"в описании улица {p['street']}, но города нет — проверить нельзя" + note
            continue
        res, city_ok, tried = None, forms[0], 0
        try:
            for f in forms[:4]:
                tried += 1
                addr = f"{p['street']} {p['house']}, {f}" if p["house"] else f"{p['street']}, {f}"
                res = geocode_address(addr)
                if res:
                    city_ok = f
                    break
        except Exception as e:  # noqa: BLE001
            log.debug("адрес из описания «%s» не проверен: %s", p["street"], (str(e).splitlines() or [""])[0][:80])
            break
        full = f"{p['street']} {p['house']}, {city_ok}".replace("  ", " ") if p["house"] else f"{p['street']}, {city_ok}"
        c.setdefault("page_address", full)
        if res:
            if not c.get("gps"):
                c["gps"] = {"lat": res["lat"], "lon": res["lon"]}
                c["gps_from"] = "адрес из описания (геокодер OpenStreetMap)" + ("" if res.get("exact") else ", точность до улицы")
            check = (f"улица и дом найдены в г. {city_ok} (OpenStreetMap)" if res.get("exact")
                     else f"улица {p['street']} есть в г. {city_ok}" + (f", но дома {p['house']} в OpenStreetMap нет" if p["house"] else ""))
        else:
            ok, pt = _street_in_city(p["name"], city_ok)
            if ok:
                check = f"улица {p['street']} есть в г. {city_ok} (карта OpenStreetMap)" + (f", дом {p['house']} не найден" if p["house"] else "")
                if not c.get("gps") and pt:
                    c["gps"] = {"lat": pt[0], "lon": pt[1]}
                    c["gps_from"] = "улица из описания найдена на карте, точка на улице (дом неизвестен)"
            elif ok is False:
                check = f"улицы {p['street']} в г. {city_ok} на карте нет — скорее всего это другой город"
                if user_city and not title_city:
                    c["other_city"] = True
            else:
                check = f"не удалось проверить, есть ли {p['street']} в г. {city_ok} (сервер карт не ответил)"
        c["addr_check"] = check + note
        log.info("описание → %s → %s", full, c["addr_check"])


def _locate_sources(cands, say):
    """Для кандидатов со страницей-источником без GPS ищет координаты на этой странице (параллельно)."""
    todo = {}
    for c in cands:
        if (not c.get("gps") and c.get("source") and not c.get("source_approx")
                and not c.get("source_unchecked")):   # приблизительные и непроверенные — без автокоординат
            todo.setdefault(c["source"], []).append(c)
    todo = dict(list(todo.items())[:MAX_SRC_PAGES])
    if not todo:
        return
    say(f"Открываю страницы-источники ({len(todo)})…", 0.9)
    with ThreadPoolExecutor(max_workers=4) as ex:
        for url, res in zip(todo, ex.map(_source_coords, todo), strict=False):
            log.info("источник %s → %s", url[:90], (res[1] + (" · " + res[2] if res[2] else "")) if res else "адреса нет")
            for c in todo[url]:
                if not c.get("tile_title") and _PAGE_TITLES.get(url):
                    c["tile_title"] = _PAGE_TITLES[url]               # описание берём с самой страницы
                    c["desc_from"] = "заголовок страницы-источника"
            if res:
                xy, how, addr = res
                for c in todo[url]:
                    if xy:
                        c["gps"] = dict(xy)
                        c["gps_from"] = how
                    else:
                        c["gps_note"] = how
                    if addr:
                        c["page_address"] = _cyr(addr) if not re.search(r"[а-яё]", addr.lower()) else addr


def _sun_and_address(cands, sun, say):
    """Проверка по солнцу и адрес для кандидатов с координатами. Возвращает (кандидаты, заметки)."""
    notes = []
    located = [c for c in cands if c.get("gps")]
    if not located:
        return cands, ["Ни у одной найденной картинки нет координат (ни в файле, ни на странице-источнике) — "
                       "проверить по солнцу нечего."]
    scanned = sun_scan.scan([{"lat": c["gps"]["lat"], "lon": c["gps"]["lon"]} for c in located],
                            sun["inp"], sun["tz_of"], sun.get("fallback_tz") or "UTC")
    for c, sc in zip(located, scanned, strict=False):
        c["sun"] = sc["sun"]
    ok = [c for c in located if c["sun"]["status"] in ("ok", "warn")]
    notes.append(f"С координатами: {len(located)} из {len(cands)}; по солнцу сходится: {len(ok)}.")
    # адрес — только для тех, кто сошёлся (или для всех, если проверка по солнцу не проводилась), не более 10
    targets = ok if sun["inp"].get("ratio") is not None or sun["inp"].get("bearing") is not None else located
    from . import export
    last = 0.0
    for i, c in enumerate(targets[:10]):
        say(f"Адрес {i + 1}/{min(len(targets), 10)}…", 0.95)
        wait = 1.1 - (time.time() - last)
        if wait > 0:
            time.sleep(wait)
        last = time.time()
        try:
            c["address"] = export.reverse_geocode(c["gps"]["lat"], c["gps"]["lon"])
        except Exception as e:  # noqa: BLE001
            log.debug("адрес не получен: %s", e)
    if sun.get("hide_bad"):
        bad = [c for c in located if c["sun"]["status"] == "fail"]
        if bad:
            notes.append(f"Скрыто как «не сходится по солнцу»: {len(bad)}.")
        cands = [c for c in cands if c not in bad]
    rank = {"ok": 0, "warn": 1}
    cands.sort(key=lambda c: (rank.get((c.get("sun") or {}).get("status"), 2 if c.get("gps") else 3),))
    return cands, notes


_cool_t = [0.0]


def _cool(say=None):
    """Пауза при перегреве процессора (порог из Настроек) — нейросети на CPU сильно греют ноутбук."""
    if time.time() - _cool_t[0] < 1.5:
        return
    _cool_t[0] = time.time()
    try:
        from . import thermal

        if not thermal.wait_if_hot(None, say):
            v, _u = thermal.reading()
            if v is not None and thermal.CFG["on"] and v >= thermal.CFG["limit"] - 12:
                time.sleep(1.0 + 0.25 * (v - (thermal.CFG["limit"] - 12)))     # заранее притормаживаем, пока не дошло до порога
    except Exception:  # noqa: BLE001
        pass
    _cool_t[0] = time.time()


def _verdict_ml(sim, inliers, z=None) -> str:
    """Вердикт по MegaLoc (нейросеть узнавания места). Общие точки SIFT усиливают вывод, но не обязательны:
    с другого ракурса точек почти нет. z — насколько фото выделяется среди остальных найденных (в σ)."""
    if inliers is None:
        inliers = 0
    sim = sim if sim is not None and sim >= 0 else 0.0
    if inliers >= 40 and sim >= MATCH["min_show"]:
        return "то же место"
    if inliers >= 22 and sim >= MATCH["like"]:
        return "вероятно то же"
    if sim >= MATCH["strong"] and (z is None or z >= 1.5):
        return "вероятно то же"
    if sim >= MATCH["like"]:
        return "похоже по виду"
    return "не подтверждено"


def _verdict(sim, inliers) -> str:
    """Решение по двум признакам. Одни лишь общие точки (SIFT) на мелких миниатюрах дают ложные срабатывания
    (чужой небоскрёб набирал 23 точки), поэтому «то же место» требует и совпадения по виду (CLIP), и точек.
    «похоже» — это только сходство вида: так выглядят и другие дома той же серии, это не доказательство места."""
    if inliers is None or inliers < 0:
        return "не проверено (нет OpenCV)"
    sim = sim if sim is not None and sim >= 0 else 0.0
    if inliers >= 40 and sim >= 0.5:
        return "то же место"
    if inliers >= 22 and sim >= 0.55:
        return "вероятно то же"
    if sim >= 0.6:
        return "похоже по виду"
    return "не подтверждено"


_RANK = {"то же место": 0, "вероятно то же": 1, "место похожее": 1, "похоже по виду": 2}



# ---------------------------------------------------------------- адрес по координатам
_rev_cache = {}


def _nominatim_reverse(lat: float, lon: float):
    key = (round(lat, 4), round(lon, 4))
    if key in _rev_cache:
        return _rev_cache[key]
    with _GEO_LOCK:
        wait = 1.1 - (time.time() - _geo_last[0])
        if wait > 0:
            time.sleep(wait)
        _geo_last[0] = time.time()
        r = requests.get("https://nominatim.openstreetmap.org/reverse",
                         params={"lat": lat, "lon": lon, "format": "jsonv2", "zoom": 18, "addressdetails": 1,
                                 "accept-language": "ru"},
                         headers={"User-Agent": "GRASINT/1.0 (personal research tool)"}, timeout=15)
    r.raise_for_status()
    j = r.json()
    a = j.get("address") or {}
    parts = [a.get("road"), a.get("house_number"), a.get("city") or a.get("town") or a.get("village"), a.get("state")]
    text = ", ".join(x for x in parts if x) or j.get("display_name", "")
    _rev_cache[key] = text
    return text


def _reverse_addresses(cands, say, limit=8):
    """Кандидатам с координатами (из EXIF, страницы или Wikimedia), но без адреса, добавляет адрес по координатам."""
    todo = [c for c in cands if c.get("gps") and not c.get("page_address") and not c.get("gps_address")][:limit]
    if not todo:
        return
    say(f"Определяю адреса по координатам ({len(todo)})…", 0.93)
    t_start = time.time()
    for c in todo:
        if time.time() - t_start > 40 or CANCEL.is_set():
            break
        try:
            addr = _nominatim_reverse(c["gps"]["lat"], c["gps"]["lon"])
            if addr:
                c["gps_address"] = addr
        except Exception as e:  # noqa: BLE001
            log.debug("адрес по координатам не определён: %s", (str(e).splitlines() or [""])[0][:100])
            break                      # сервис недоступен — не тратим время на остальных


# ---------------------------------------------------------------- несколько источников
ALL_ENGINES = (("google", "yandex", "duckduckgo", "wikipedia")
               if features.allow_scraping() else ("duckduckgo", "wikipedia"))


def _cand_sort_key(x):
    return (_RANK.get(x["verdict"], 3), -(x["sim"] or 0),
            -(x["inliers"] if (x["inliers"] is not None and x["inliers"] >= 0) else -1))


def _wiki_anchors(res1, hints):
    """Точки для поиска по координатам: найденные адреса похожих фото (точно, радиус 700 м) и гипотезы/точка на карте
    (город, радиус 2,5 км). Не более 4, не ближе 300 м друг к другу."""
    from .wiki_search import far_enough

    pts = []

    def add(lat, lon, label, radius):
        if all(far_enough((lat, lon), (q["lat"], q["lon"])) for q in pts):
            pts.append({"lat": lat, "lon": lon, "label": label, "radius": radius})

    if res1:
        good = [c for c in res1["candidates"] if c.get("gps") and (c.get("sim") or 0) >= 0.55]
        for c in sorted(good, key=lambda c: -(c["sim"] or 0))[:2]:
            add(c["gps"]["lat"], c["gps"]["lon"], c.get("page_address") or c.get("gps_address") or "найденный адрес", 700)
    for h in (hints or [])[:3]:
        try:
            add(float(h["lat"]), float(h["lon"]), h.get("label", ""), 2500)
        except (KeyError, TypeError, ValueError):
            continue
    return pts[:4]


def _ddg_queries(res1):
    """Текстовые запросы для DuckDuckGo: адреса, найденные у самых похожих фото."""
    qs = []
    for c in sorted((res1 or {}).get("candidates", []), key=lambda c: -(c.get("sim") or 0))[:15]:
        a = c.get("page_address") or c.get("gps_address")
        if a and len(a) > 6:
            q = f"{a} дом"
            if q not in qs:
                qs.append(q)
    return qs[:3]


_KEEP = ("не открыл", "не появил", "не ответил", "ошибк", "Ошибк", "не найден", "не получен", "Не выбран", "Города:",
         "Окно браузера", "не показал", "MegaLoc", "Знак сайта", "Надписи на фото", "Страницу сайта", "Страница «", "Нет связи", "не подошл", "Условия погоды", "не определен", "не применен", "Вне выбранной области", "не удалось")


def _important(notes):
    """Оставляет только заметки, которые что-то объясняют (сбой, пустой результат, итог по городам); счётчики и
    «скрыто N» в список результатов не попадают — они не помогают найти место."""
    out = []
    for n in notes:
        if any(k in n for k in _KEEP) and n not in out:
            out.append(n)
    return out


def _compare_urls_main(photo_path, urls, locator=None, on_progress=None, page=None, sun=None, area=None,
                       street_only=True, engines=None, hints=None, place=None):
    """Сравнивает исходное фото с найденным в нескольких источниках.

    Стадия 1 (поиск по фото): Google и Яндекс — в окне браузера (page=("auto", …)), либо сохранённая страница
    (page=("file", путь)), либо готовые URL.
    Стадия 2 (по тексту и координатам): Википедия/Commons — фото рядом с найденными адресами и гипотезами; DuckDuckGo —
    картинки по адресам, найденным на стадии 1. Всё идёт в общий список; у каждой находки — страница-источник и адрес
    (из ссылки, со страницы, из метаданных или по координатам), если их удалось получить.
    engines — какие источники включены (по умолчанию все); hints — [{lat, lon, label}] из текущего анализа.
    place — поиск по городу или области: {"resolve": f(say) -> (cities, notes), "per_city": N, "threshold": 0.7, "ddg": bool}.
    После поиска по фото берутся фото самих городов (Wikimedia Commons и Википедия, у них есть координаты и страница),
    и всё, что похоже на ваше фото не меньше чем на threshold, помечается «место похожее» — с адресом и сайтом."""
    _say0 = on_progress or (lambda m, f=None: None)

    def say(m, f=None):
        if CANCEL.is_set():
            raise WebSearchError("Остановлено")
        _say0(m, f)
    t0 = time.time()
    _SEARCH_NOTES.clear()
    _USER_CITY[0] = str((place or {}).get("city_name") or "").strip()
    if (place or {}).get("overpass_url"):
        _OVERPASS_URL[0] = place["overpass_url"]
    _HINT_CITIES[:] = [h["label"].split(",")[0].strip().lower() for h in (hints or [])
                       if h.get("label") and re.search(r"[А-Яа-яЁё]", h["label"])]
    eng = [e for e in (engines or ALL_ENGINES) if e in ALL_ENGINES]
    auto = bool(page and page[0] in ("lens", "auto"))
    stage3 = bool(place)                                                            # фото городов выбранной области
    if auto and not eng and not stage3:
        raise WebSearchError("Не выбран ни один источник поиска.")
    rev = [e for e in ("google", "yandex") if e in eng]
    stage2 = bool(page) and any(e in eng for e in ("duckduckgo", "wikipedia"))     # и после автопоиска, и после HTML-файла

    def sub(a, b):
        return lambda m, f=None: say(m, a + (b - a) * (f or 0))

    res1, err1 = None, None
    had_photo_search = bool(urls) or bool(page)
    if had_photo_search and (not auto or rev):
        try:
            res1 = _compare_core(photo_path, urls, locator, sub(0, 0.5) if (stage2 or stage3) else say, page, sun, area,
                                 street_only, engines=rev or None)
        except WebSearchError as e:
            if not (stage2 or stage3):
                raise
            err1 = str(e)
    if not (stage2 or stage3):
        if res1:
            res1["notes"] = _important(res1["notes"])
        return res1

    notes = list(res1["notes"]) if res1 else []
    if err1:
        notes.append("Поиск по фото (Google/Яндекс): " + err1)
    _SEARCH_NOTES.clear()
    urls2, sources2, gps2 = [], {}, {}

    city_of = {}
    if stage3:
        cities, cnotes = place["resolve"](sub(0.5, 0.55))
        notes += cnotes
        if cities:
            from . import city_search

            items3, city_of, pstats = city_search.photos(cities, per_city=place.get("per_city", 30),
                                                         say=sub(0.55, 0.7))
            place.setdefault("stats", {}).update(checked=pstats["checked"], with_photos=pstats["with_photos"])
            notes += pstats["notes"]
            for it in items3:
                urls2.append(it["img"])
                sources2[it["img"]] = it["page"]
                gps2[it["img"]] = {"lat": it["lat"], "lon": it["lon"], "title": "" if it.get("article") else it.get("title", "")}
        else:
            notes.append("Города для поиска не определены — проверьте название города или области.")
    if "wikipedia" in eng and stage2:
        anchors = _wiki_anchors(res1, hints)
        if anchors:
            from . import wiki_search

            items, wnotes = wiki_search.nearby(anchors, say=sub(0.6, 0.7))
            _SEARCH_NOTES.extend(wnotes)
            for it in items:
                urls2.append(it["img"])
                sources2[it["img"]] = it["page"]
                gps2[it["img"]] = {"lat": it["lat"], "lon": it["lon"], "title": "" if it.get("article") else it.get("title", "")}
        else:
            _SEARCH_NOTES.append("Википедия: нет точки для поиска — нужны адрес или координаты из результатов "
                                 "либо точка на карте / гипотеза GeoCLIP.")
    if "duckduckgo" in eng and stage2:
        qs = _ddg_queries(res1)
        if qs:
            from . import browser_fetch

            try:
                imgs, shots, srcmap, dnotes = browser_fetch.fetch_text_images(qs, sub(0.7, 0.8))
                _SHOTS.update(shots)
                _TITLES.update(getattr(browser_fetch, "TITLES", {}))
                _DOMAINS.update(getattr(browser_fetch, "DOMAINS", {}))
                _SEARCH_NOTES.extend(dnotes)
                urls2.extend(imgs)
                _browser_sources(srcmap, sources2)
            except browser_fetch.Stopped:
                raise
            except browser_fetch.BrowserError as e:
                _SEARCH_NOTES.append("DuckDuckGo: " + str(e))
        else:
            _SEARCH_NOTES.append("DuckDuckGo ищет по тексту, а не по фото; адресов для запроса пока нет — "
                                 "они появляются, когда у похожих фото найден адрес.")

    known = {c["url"] for c in (res1["candidates"] if res1 else [])}
    urls2 = [u for u in dict.fromkeys(urls2) if u not in known]
    res2 = None
    if urls2:
        try:
            res2 = _compare_core(photo_path, urls2, locator, sub(0.8, 1.0), None, sun, area, street_only,
                                 sources_in=sources2, gps_in=gps2)
            if place and res2:
                thr = float(place.get("threshold", 0.70))
                hit = 0
                for c in res2["candidates"]:
                    name = city_of.get(c.get("url"))
                    if name:
                        c["place"] = name
                        t_c = MATCH["place_thr"] if c.get("sim_name") == "MegaLoc" else thr
                        c["place_thr"] = t_c
                        if (c.get("sim") or 0) >= t_c and (c.get("z") is None or c["z"] >= 1.0):
                            c["verdict"], c["place_match"] = "место похожее", True
                            hit += 1
                place.setdefault("stats", {})["hits"] = hit
                place["stats"]["thr"] = MATCH["place_thr"] if any(c.get("sim_name") == "MegaLoc" for c in res2["candidates"]) else thr
                _reverse_addresses([c for c in res2["candidates"] if c.get("place_match")], say, limit=20)
        except WebSearchError as e:
            _SEARCH_NOTES.append("Сравнение найденного по тексту и координатам: " + str(e))
    notes += list(res2["notes"]) if res2 else list(_SEARCH_NOTES)
    if place and place.get("stats"):
        st_ = place["stats"]
        parts = [f"в области {st_['total']}"] if st_.get("total") else []
        if st_.get("relaxed"):
            parts.append("погода никому не подошла — проверены все")
        elif st_.get("after_weather") is not None and st_.get("after_weather") != st_.get("total"):
            parts.append(f"по погоде {st_['after_weather']}")
        if st_.get("capped"):
            parts.append(f"взято {st_['capped']} крупнейших")
        if "checked" in st_:
            parts.append(f"проверено {st_['checked']}, с фото на Commons/Википедии {st_.get('with_photos', 0)}")
        if "hits" in st_:
            parts.append(f"совпадений ≥{st_.get('thr', 0.7) * 100:.0f}%: {st_['hits']}")
        notes.append("Города: " + " → ".join(parts) + ".")
    notes = _important(notes)
    if not res1 and not res2:
        raise WebSearchError(" ".join(notes) or "Ничего не найдено.")
    cands = (res1["candidates"] if res1 else []) + (res2["candidates"] if res2 else [])
    cands.sort(key=_cand_sort_key)
    log.info("сравнение (несколько источников): кандидатов %d, за %.1f с", len(cands), time.time() - t0)
    say("Готово", 1.0)
    return {
        "candidates": cands,
        "urls_total": sum(r["urls_total"] for r in (res1, res2) if r),
        "urls_ok": sum(r["urls_ok"] for r in (res1, res2) if r),
        "notes": notes,
        "sun_used": bool(sun),
        "seconds": round(time.time() - t0, 1),
    }


# ---------------------------------------------------------------- водяные знаки сайтов объявлений
def _brand_pages(urls, sources, brand):
    """Страницы сайта-бренда среди найденного поиском по картинке: [(страница, адрес картинки)]."""
    from urllib.parse import urlparse

    from . import watermark

    doms = watermark.BRANDS[brand]["pages"]
    out = []
    for u in urls:
        pg = sources.get(u) or ""
        h = (urlparse(pg).hostname or "").lower()
        if pg and any(h == d or h.endswith("." + d) for d in doms):
            out.append((pg, u))
    return out


def _find_on_brand(c, say, engines):
    """Ищет это фото (картинку кандидата) поисковиком по картинке и берёт страницу того сайта, чей знак на фото.
    Возвращает True, если страница найдена и записана в c["source"]."""
    brand = c["watermark"]["brand"]
    src = {}
    try:
        urls = urls_from_page("auto", c["file"], say=say, sources=src, engines=engines)
    except WebSearchError as e:
        log.info("поиск %s по фото кандидата: %s", brand, str(e)[:120])
        return False
    pairs = _brand_pages(urls, src, brand)
    if not pairs:
        log.info("поиск %s по фото кандидата: страниц сайта среди результатов нет (всего картинок %d)", brand, len(urls))
        return False
    # из страниц сайта берём ту, чья миниатюра больше всех похожа на кандидата
    try:
        h0 = _dhash(c["file"])
    except Exception:  # noqa: BLE001
        h0 = None
    best, best_d = pairs[0][0], 99
    if h0 is not None:
        got = download_images([u for _p, u in pairs[:8]], base=_stage_base[0] + 500)
        _stage_base[0] += 1000
        by_url = {u: pth for pth, u, _g in got}
        for pg, u in pairs[:8]:
            if u in by_url:
                try:
                    d = bin(h0 ^ _dhash(by_url[u])).count("1")
                except Exception:  # noqa: BLE001
                    continue
                if d < best_d:
                    best, best_d = pg, d
    c["source"], c["source_approx"] = best, False
    c["source_verified"] = best_d <= 10
    c["watermark"]["found"] = True
    return True


def _watermark_pass(res, photo_path, say, eng, limit=3):
    """Знак сайта на фото (по адресу картинки или по тексту) → ищем страницу этого сайта и берём с неё адрес."""
    from . import watermark

    if not res or not res.get("candidates"):
        return res
    cands = res["candidates"]
    n, why = watermark.annotate(cands, say)
    notes = res.setdefault("notes", [])
    if why:
        notes.append(f"Надписи на фото не проверены: {why}.")
    marked = [c for c in cands if c.get("watermark")]
    if marked:
        notes.append("Знак сайта на фото: " + ", ".join(sorted({c["watermark"]["brand"] for c in marked})) +
                     f" (фото: {len(marked)}). Адрес берётся со страницы этого сайта.")
    need = [c for c in marked if not c.get("page_address") and not c.get("source_verified")
            and (c.get("sim") or 0) >= 0.6][:limit]
    if not need:
        return res
    engines = [e for e in ("google", "yandex") if e in eng]
    if not engines:
        notes.append("Страницу сайта с водяным знаком не искали: поиск по картинке (Google/Яндекс) выключен.")
        return res
    for i, c in enumerate(need):
        say(f"Ищу фото на сайте «{c['watermark']['brand']}» ({i + 1}/{len(need)})…", 0.5 + 0.4 * i / len(need))
        if _find_on_brand(c, say, engines):
            _locate_sources([c], say)
            _reverse_addresses([c], say)
        else:
            notes.append(f"Страница «{c['watermark']['brand']}» для одного из фото не найдена поиском по картинке.")
    return res


def compare_urls(photo_path, urls, locator=None, on_progress=None, page=None, sun=None, area=None, street_only=True,
                 engines=None, hints=None, place=None):
    """Сравнение (см. _compare_urls_main) + распознавание водяных знаков сайтов объявлений на найденных фото."""
    res = _compare_urls_main(photo_path, urls, locator, on_progress, page, sun, area, street_only, engines, hints, place)
    if CANCEL.is_set():
        raise WebSearchError("Остановлено")
    say = on_progress or (lambda m, f=None: None)
    eng = [e for e in (engines or ALL_ENGINES) if e in ALL_ENGINES]
    try:
        _watermark_pass(res, photo_path, say, eng)
    except Exception as e:  # noqa: BLE001      # знак — дополнение: сбой не должен терять основной результат
        log.warning("водяные знаки: %s", e)
    if res:
        res["notes"] = _important(res.get("notes") or [])
    return res
