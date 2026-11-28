"""Открытие страницы результатов поиска в настоящем браузере (Selenium).

Зачем: Google Lens / Google Images не отдают результаты обычному HTTP-клиенту — страница собирается JavaScript'ом
и привязана к cookie. Здесь страницу открывает настоящий Chrome / Edge / Firefox, мы ждём, пока она отрисуется,
прокручиваем (ленивая подгрузка) и забираем итоговый HTML и адреса всех картинок.

Особенности:
  * окно браузера ВИДИМОЕ: если Google покажет капчу или окно про cookie, вы проходите их сами — программа ждёт;
  * у браузера свой отдельный профиль (cache/browser_profile): ваши личные закладки, пароли и вход в аккаунты
    не используются, зато после первой проверки cookie запоминаются и капча появляется реже;
  * драйвер скачивает сам Selenium (Selenium Manager) — нужен установленный Chrome, Edge или Firefox;
  * прокси берётся из настроек программы (HTTPS_PROXY / «direct»).
Порядок браузеров можно сменить переменной окружения GRASINT_BROWSER = chrome | edge | firefox.
"""
import importlib.util
import re
import threading
from urllib.parse import parse_qs, urlparse
import os
import time

from . import logbus
from .paths import CACHE_DIR

log = logbus.get("browser")
PROFILE_DIR = CACHE_DIR / "browser_profile"
BROWSER = {"name": "auto", "headless": True}      # auto | chrome | edge | firefox — из Настроек

# адреса страниц-«проверок»: пока мы на них, ждём действий человека
_CHALLENGE = ("/sorry/", "consent.google.", "consent.youtube.", "showcaptcha", "captcha", "recaptcha")
_ORDER = {"chrome": ("chrome", "edge", "firefox"), "edge": ("edge", "chrome", "firefox"),
          "firefox": ("firefox", "chrome", "edge")}

_JS_IMAGES = """
function norm(h) {                       // внешний адрес из ссылки результата; обёртки Google раскрываем
  try {
    var u = new URL(h, location.href);
    if (!/^https?:$/.test(u.protocol)) return '';
    var host = u.hostname.toLowerCase();
    if (/(^|\\.)(yandex\\.[a-z.]+|ya\\.ru|yandex\\.net|yastatic\\.net|duckduckgo\\.com)$/.test(host)) return '';   // ссылки самого Яндекса — не источник
    if (/(^|\\.)(google\\.[a-z.]+|gstatic\\.com|googleusercontent\\.com)$/.test(host) || host.indexOf('google.') === 0) {
      var q = u.searchParams, t = '';
      if (u.pathname.indexOf('/imgres') === 0) t = q.get('imgrefurl') || '';
      else if (u.pathname === '/url') t = q.get('url') || q.get('q') || '';
      else return '';
      return t && !/google\\.|gstatic\\./.test(new URL(t).hostname) ? t : '';
    }
    return u.href;
  } catch (e) { return ''; }
}
function hrefsOf(root) {
  var out = [];
  if (root.tagName === 'A') out.push(root.getAttribute('href') || '');
  root.querySelectorAll('a[href]').forEach(function (a) { out.push(a.getAttribute('href') || ''); });
  ['data-href', 'data-url', 'data-action-url', 'data-link'].forEach(function (k) {
    if (root.getAttribute && root.getAttribute(k)) out.push(root.getAttribute(k));
  });
  return out.map(norm).filter(Boolean);
}
function bigCount(n) {                  // сколько в блоке «настоящих» картинок (значки сайтов и заглушки не считаем)
  var c = 0;
  n.querySelectorAll('img').forEach(function (i) {
    if ((i.clientWidth || i.naturalWidth) >= 80 && (i.clientHeight || i.naturalHeight) >= 60) c++;
  });
  return c;
}
function tileHrefs(img) {               // ссылка вокруг картинки, иначе ближайший блок-«плитка» с внешней ссылкой
  var a = img.closest('a[href]');
  if (a) { var h = norm(a.getAttribute('href') || ''); if (h) return [h]; }
  var n = img.parentElement;
  for (var k = 0; n && k < 14; k++, n = n.parentElement) {
    if (bigCount(n) > 1) break;                               // вышли за пределы плитки: в блоке уже несколько фото
    var hs = hrefsOf(n);
    if (hs.length) return hs;
  }
  return [];
}
function overlayHrefs(img) {            // ссылка может лежать НЕ вокруг картинки, а отдельным прозрачным слоем поверх неё:
  try {                                  // тогда смотрим, какие элементы стоят в центре картинки на самом деле
    img.scrollIntoView({block: 'center', inline: 'center'});
    var r = img.getBoundingClientRect();
    if (r.width < 20 || r.height < 20) return [];
    var pts = [[0.5, 0.5], [0.5, 0.15], [0.15, 0.5], [0.85, 0.85]], out = [];
    pts.forEach(function (p) {
      document.elementsFromPoint(r.left + r.width * p[0], r.top + r.height * p[1]).forEach(function (e) {
        var a = e.closest ? e.closest('a[href]') : null;
        if (a) { var h = norm(a.getAttribute('href') || ''); if (h && out.indexOf(h) < 0) out.push(h); }
        ['data-href', 'data-url', 'data-action-url', 'data-link'].forEach(function (k) {
          if (e.getAttribute && e.getAttribute(k)) { var h2 = norm(e.getAttribute(k)); if (h2 && out.indexOf(h2) < 0) out.push(h2); }
        });
      });
    });
    return out.slice(0, 3);
  } catch (e) { return []; }
}
function isBig(i) { return (i.clientWidth || i.naturalWidth) >= 80 && (i.clientHeight || i.naturalHeight) >= 60; }
var anchorTiles = (function () {         // от внешних ссылок к картинке рядом: так устроены плитки вкладок «совпадения»
  var map = new Map();                   // (ссылка с aria-label = заголовок страницы, рядом h3 и миниатюра)
  document.querySelectorAll('a[href]').forEach(function (a) {
    var h = norm(a.getAttribute('href') || ''); if (!h) return;
    var label = (a.getAttribute('aria-label') || '').trim(), n = a;
    for (var k = 0; n && k < 7; k++, n = n.parentElement) {
      var bigs = Array.from(n.querySelectorAll('img')).filter(isBig);
      if (bigs.length === 1) {
        var e = map.get(bigs[0]) || {hrefs: [], title: ''};
        if (e.hrefs.indexOf(h) < 0) e.hrefs.push(h);
        if (!e.title && label) e.title = label;
        map.set(bigs[0], e); return;
      }
      if (bigs.length > 1) return;       // в блоке уже несколько фото — это не плитка
    }
  });
  return map;
})();
function tileTitle(img) {                // заголовок страницы у плитки: aria-label ссылки, h3 или подпись рядом
  var e = anchorTiles.get(img); if (e && e.title) return e.title.slice(0, 200);
  var n = img.parentElement;
  for (var k = 0; n && k < 8; k++, n = n.parentElement) {
    if (bigCount(n) > 1) break;
    var h3 = n.querySelector('h3'); if (h3 && (h3.innerText || '').trim()) return h3.innerText.trim().slice(0, 200);
    var al = n.querySelector('a[aria-label]'); if (al && (al.getAttribute('aria-label') || '').trim()) return al.getAttribute('aria-label').trim().slice(0, 200);
  }
  // запасной путь: текст карточки целиком (подпись под миниатюрой) — самая длинная строка, не похожая на домен
  var card = null; n = img.parentElement;
  for (var j = 0; n && j < 10; j++, n = n.parentElement) {
    if (bigCount(n) > 1) break;
    if ((n.innerText || '').trim().length > 12) card = n;
  }
  if (card) {
    var best = '';
    (card.innerText || '').split('\\n').forEach(function (l) {
      l = l.trim();
      if (l.length >= 12 && l.length > best.length && !/^[\\w.-]+\\.[a-z]{2,}(\\/\\S*)?$/i.test(l) && !/^(Перейти|Поделиться|Сохранить|Visit|Share)/i.test(l)) best = l;
    });
    if (best) return best.slice(0, 200);
  }
  return '';
}
function hrefsFor(img) {
  var hs = tileHrefs(img);
  if (!hs.length) { var e = anchorTiles.get(img); if (e) hs = e.hrefs.slice(0, 3); }
  if (!hs.length && (img.clientWidth || 0) >= 80 && (img.clientHeight || 0) >= 60) hs = overlayHrefs(img);
  return hs;
}
var y0 = window.scrollY;
var res0 = Array.from(document.images).map(function (i, n) {
  i.setAttribute('data-gt', n);
  return {n: n, src: i.currentSrc || i.src || '', w: i.naturalWidth || 0, h: i.naturalHeight || 0,
          cw: i.clientWidth || 0, ch: i.clientHeight || 0, hrefs: hrefsFor(i), title: tileTitle(i), form: !!i.closest('form'), ctx: ''};
}); 
res0 = res0.filter(function (x) {
  if (!x.src) return false;
  if (x.cw > 0 || x.ch > 0) return x.cw >= 80 && x.ch >= 60;   // на странице видна как плитка, а не как значок
  return Math.max(x.w, x.h) >= 150;                            // скрытая — по собственному размеру
}).sort(function (a, b) { return (b.cw * b.ch) - (a.cw * a.ch); }).map(function (x) {
  if (!x.hrefs.length) {                 // для отчёта: как устроена плитка, у которой ссылки не нашлось
    var el = document.querySelector('img[data-gt="' + x.n + '"]'), p = el, k = 0;
    while (p && p.parentElement && k < 3) { p = p.parentElement; k++; }
    x.ctx = p ? p.outerHTML.replace(/(src|srcset|style)="[^"]{60,}"/g, '$1="…"').slice(0, 600) : '';
  }
  return x;
});
window.scrollTo(0, y0);
return res0;
"""
_i0, _i1 = _JS_IMAGES.index("function norm(h)"), _JS_IMAGES.index("function hrefsOf(root)")
_JS_NORM = _JS_IMAGES[_i0:_i1]           # та же функция «внешний адрес из ссылки», что в разборе плиток
_JS_EXT = _JS_NORM + ("return Array.from(document.querySelectorAll('a[href]')).map(function (a) {"
                      " return norm(a.getAttribute('href') || ''); }).filter(Boolean);")
_JS_FIND = ("return (function (src) { var im = document.images;"
            " for (var i = 0; i < im.length; i++) { if ((im[i].currentSrc || im[i].src) === src) {"
            " im[i].scrollIntoView({block: 'center'}); return i; } } return -1; })(arguments[0]);")
_JS_DIAG = _JS_NORM + r"""
var as = Array.from(document.querySelectorAll('a[href]')), ext = [];
as.forEach(function (a) { var h = norm(a.getAttribute('href') || ''); if (h) ext.push([a, h]); });
function chain(img) {
  var out = [], n = img;
  for (var k = 0; n && k < 9; k++, n = n.parentElement) {
    var at = [];
    Array.from(n.attributes || []).forEach(function (x) {
      if (/^(data-|role$|jsaction$|tabindex$|aria-label$|href$)/.test(x.name)) at.push(x.name + '=' + String(x.value).slice(0, 40));
    });
    out.push(n.tagName.toLowerCase() + (n.className && n.className.slice ? '.' + n.className.slice(0, 30) : '') +
             (at.length ? ' [' + at.slice(0, 5).join(' | ') + ']' : ''));
  }
  return out;
}
var bigs = Array.from(document.images).filter(function (i) {
  return (i.clientWidth || i.naturalWidth) >= 80 && (i.clientHeight || i.naturalHeight) >= 60; });
return {title: document.title, url: location.href.slice(0, 120),
        text: ((document.body && document.body.innerText) || '').replace(/\s+/g, ' ').slice(0, 240),
        a_total: as.length, a_external: ext.length,
        a_aria: as.filter(function (a) { return a.getAttribute('aria-label'); }).length,
        h3: document.querySelectorAll('h3').length, big_imgs: bigs.length,
        sample: ext.slice(0, 12).map(function (e) { return {h: e[1].slice(0, 90), l: (e[0].getAttribute('aria-label') || '').slice(0, 70),
                img: !!e[0].querySelector('img'), t: (e[0].innerText || '').trim().slice(0, 60)}; }),
        h3s: Array.from(document.querySelectorAll('h3')).slice(0, 10).map(function (h) { return (h.innerText || '').slice(0, 70); }),
        chains: bigs.slice(0, 3).map(chain)};
"""
_JS_COUNT = "return Array.from(document.images).filter(function(i){return i.complete && i.naturalWidth >= 60;}).length;"


_JS_TILES = ("return Array.from(document.images).filter(function(i){return i.clientWidth>=80 && i.clientHeight>=60;}).length;")
TITLES = {}        # адрес картинки → заголовок плитки (то, что Google пишет под миниатюрой: часто содержит адрес)
LAST = {}          # что видел браузер в последний раз: url, заголовок, начало текста (для понятной ошибки)


class BrowserError(RuntimeError):
    pass


class BrowserClosed(BrowserError):
    """Окно браузера закрыли — дальше работать нельзя."""


class NeedUser(BrowserError):
    """В скрытом окне нужна помощь человека (капча, согласие на cookie, ручная загрузка фото): окно надо показать."""


def _require_scraping():
    """Raise unless the user explicitly opted into automated browser search."""
    from . import build_flags as features
    if not features.allow_scraping():
        raise BrowserError(
            "Automatic Google/Yandex/DuckDuckGo search is disabled by default: "
            "it violates their terms of use. Open the page yourself and save it "
            "(Ctrl+S), or set GRASINT_ALLOW_SCRAPING=1 at your own risk.")


class Stopped(BrowserClosed):
    """Пользователь нажал «Остановить»."""


STOP = threading.Event()


def _stop_check():
    if STOP.is_set():
        raise Stopped("Остановлено")


def _need_user(drv):
    """Если окно скрытое, а дальше без человека не обойтись — просим вызывающий код открыть видимое окно."""
    if getattr(drv, "_gt_headless", False):
        raise NeedUser("Нужна ваша помощь в окне браузера")


_DRIVERS = []                  # открытые сейчас окна браузера: кнопка «Остановить» закрывает их принудительно
_DRV_LOCK = threading.Lock()


def _register(drv):
    with _DRV_LOCK:
        _DRIVERS.append(drv)


def _quit(drv, wait=6.0):
    """Закрывает браузер, но не зависает: drv.quit() на Wayland/Hyprland и при зависшем драйвере может не вернуться.
    Если за wait секунд не закрылся — убиваем процесс драйвера."""
    with _DRV_LOCK:
        if drv in _DRIVERS:
            _DRIVERS.remove(drv)

    def go():
        try:
            drv.quit()
        except Exception:  # noqa: BLE001
            pass

    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(wait)
    if t.is_alive():
        try:
            drv.service.process.kill()
        except Exception:  # noqa: BLE001
            pass


def kill_all():
    """«Остановить»: закрыть все окна браузера. Любой зависший вызов Selenium сразу падает с ошибкой,
    поток поиска выходит, а не ждёт таймаута."""
    with _DRV_LOCK:
        drvs = list(_DRIVERS)
    for d in drvs:
        threading.Thread(target=_quit, args=(d,), daemon=True).start()


def available() -> bool:
    """Установлен ли пакет selenium (сам браузер проверяется при запуске)."""
    return importlib.util.find_spec("selenium") is not None


def _proxy():
    if os.environ.get("GRASINT_DIRECT") == "1":
        return "direct"
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        if os.environ.get(k):
            return os.environ[k]
    return None


def _system_browser(name):
    """Путь к установленному в системе Chrome/Chromium/Edge (у него обычный отпечаток, капча реже), иначе None."""
    import shutil

    names = {"chrome": ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser"),
             "edge": ("microsoft-edge-stable", "microsoft-edge")}.get(name, ())
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def _make_driver(slot=0, visible=False):
    """slot — номер окна: у каждого одновременно работающего браузера свой профиль (в один профиль два Chrome не пускает)."""
    from selenium import webdriver

    headless = bool(BROWSER.get("headless", True)) and not visible and os.environ.get("GRASINT_VISIBLE") != "1"
    pick = (BROWSER.get("name") or "auto").lower()
    first = (os.environ.get("GRASINT_BROWSER") or "chrome").lower() if pick == "auto" else pick
    sfx = f"-{slot}" if slot else ""
    proxy = _proxy()
    errors = []
    for name in _ORDER.get(first, _ORDER["chrome"]):
        try:
            if name in ("chrome", "edge"):
                opts = webdriver.ChromeOptions() if name == "chrome" else webdriver.EdgeOptions()
                prof = PROFILE_DIR / (name + sfx)
                prof.mkdir(parents=True, exist_ok=True)
                for a in (f"--user-data-dir={prof}", "--no-first-run", "--no-default-browser-check",
                          "--window-size=1200,900", f"--window-position={40 * slot},{30 * slot}",
                          "--disable-notifications"):
                    opts.add_argument(a)
                if headless:
                    opts.add_argument("--headless=new")             # окно не показываем, пока не нужна капча или ручная загрузка
                if proxy == "direct":
                    opts.add_argument("--no-proxy-server")
                elif proxy:
                    opts.add_argument(f"--proxy-server={proxy}")
                opts.add_argument("--disable-blink-features=AutomationControlled")   # Google реже просит капчу
                real = _system_browser(name)
                if real:
                    opts.binary_location = real                     # ваш установленный браузер, а не «Chrome for Testing»
                opts.add_experimental_option("excludeSwitches", ["enable-automation"])
                opts.add_experimental_option("prefs", {"credentials_enable_service": False,
                                                       "profile.password_manager_enabled": False})
                try:
                    drv = (webdriver.Chrome if name == "chrome" else webdriver.Edge)(options=opts)
                except Exception:  # noqa: BLE001
                    if not real:
                        raise
                    log.info("установленный браузер не подошёл к драйверу — запускаю встроенный")
                    opts.binary_location = ""
                    drv = (webdriver.Chrome if name == "chrome" else webdriver.Edge)(options=opts)
                if headless:
                    try:                                            # в скрытом режиме браузер подписывается «HeadlessChrome» — Google это не любит
                        ua = drv.execute_script("return navigator.userAgent") or ""
                        drv.execute_cdp_cmd("Network.setUserAgentOverride", {"userAgent": ua.replace("HeadlessChrome", "Chrome")})
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    drv.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
                        "source": "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"})
                except Exception:  # noqa: BLE001
                    pass
            else:
                from selenium.webdriver.common.proxy import Proxy, ProxyType

                opts = webdriver.FirefoxOptions()
                fprof = PROFILE_DIR / ("firefox" + sfx)             # постоянный профиль: капча и вход в аккаунт запоминаются
                fprof.mkdir(parents=True, exist_ok=True)
                if headless:
                    opts.add_argument("-headless")
                opts.add_argument("-profile")
                opts.add_argument(str(fprof))
                opts.set_preference("dom.webdriver.enabled", False)
                opts.set_preference("useAutomationExtension", False)
                if proxy == "direct":
                    opts.proxy = Proxy({"proxyType": ProxyType.DIRECT})
                elif proxy:
                    hp = proxy.split("://", 1)[-1].rstrip("/")
                    opts.proxy = Proxy({"proxyType": ProxyType.MANUAL, "httpProxy": hp, "sslProxy": hp})
                drv = webdriver.Firefox(options=opts)
            log.info("браузер запущен: %s%s", name, " (скрытый)" if headless else "")
            drv._gt_headless = headless
            _register(drv)
            if STOP.is_set():                       # «Остановить» нажали, пока браузер запускался
                _quit(drv)
                raise Stopped("Остановлено")
            return drv
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {(str(e).strip().splitlines() or [e.__class__.__name__])[0][:150]}")
            log.warning("не удалось запустить %s: %s", name, errors[-1])
    raise BrowserError("Не удалось запустить браузер (нужен установленный Chrome, Edge или Firefox; драйвер "
                       "Selenium скачивает сам, ему нужен интернет). " + " | ".join(errors))


def _challenge(drv) -> bool:
    u = (drv.current_url or "").lower()
    return any(k in u for k in _CHALLENGE)


def _wait_challenge(drv, say, limit):
    t0 = time.time()
    while _challenge(drv):
        _stop_check()
        _need_user(drv)
        left = limit - (time.time() - t0)
        if left <= 0:
            raise BrowserError(f"Проверка в браузере не пройдена за {limit} с. Попробуйте ещё раз.")
        say(f"Пройдите проверку / подтвердите cookie в окне браузера (осталось {int(left)} с)…", 0.2)
        time.sleep(1)


def _wait_results(drv, say, limit=90, need=6, nudge=False):
    """Ждём, пока на странице появятся плитки с картинками. Если их нет (ссылка из другого сеанса, ещё одна проверка,
    Lens просит загрузить фото) — человек может сделать это прямо в окне: загрузить фото в Lens, пройти проверку."""
    t0, it, last, stable = time.time(), 0, -1, 0
    while True:
        _stop_check()
        it += 1
        try:
            n = drv.execute_script(_JS_TILES) or 0
        except Exception:  # noqa: BLE001
            n = 0
        if n >= need:
            return
        stable = stable + 1 if n == last else 0
        last = n
        if n == 0 and time.time() - t0 > 20:       # в скрытом окне за 20 с ничего — дальше может помочь только человек
            _need_user(drv)
        if n > 0 and stable >= 3:       # плитки есть и шесть секунд не прибавляются: больше их не будет, не ждём
            return
        left = limit - (time.time() - t0)
        if left <= 0:
            return
        say(f"Жду результаты в окне браузера (плиток: {n}). Если их нет — загрузите фото в Lens прямо там "
            f"или пройдите проверку; осталось {int(left)} с…", 0.25)
        time.sleep(2)
        _follow_new_tab(drv)
        if nudge and it % 3 == 0:
            _nudge(drv)
        if _challenge(drv):
            _wait_challenge(drv, say, 150)


def _follow_new_tab(drv):
    """Lens иногда открывает результаты в новой вкладке — переключаемся на последнюю."""
    try:
        hs = drv.window_handles
        if len(hs) > 1 and drv.current_window_handle != hs[-1]:
            drv.switch_to.window(hs[-1])
    except Exception:  # noqa: BLE001
        pass


_CAMERA = ('[class*="CbirButton"]', '[class*="cbir-button"]', 'button[class*="Cbir"]', '[aria-label*="по картинке"]', '[aria-label*="по изображению"]', '[aria-label*="Search by image"]',
           '[aria-label*="Google Lens"]', '[aria-label*="Lens"]', '[aria-label*="Поиск по фото"]')
_TAB_WORDS = ("Похожие изображения", "Совпадения", "Visual matches", "Similar images", "Визуальные совпадения")
_NUDGE = {"enter": False, "tabs": 0}


def _open_upload_dialog(drv) -> bool:
    """На странице «Картинки» нажимает значок камеры (Lens): появляется окно с полем загрузки файла."""
    from selenium.webdriver.common.by import By

    for sel in _CAMERA:
        try:
            for el in drv.find_elements(By.CSS_SELECTOR, sel):
                try:
                    el.click()
                    log.info("нажат значок поиска по картинке: %s", sel)
                    return True
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            continue
    return False


def _upload(drv, path, say, limit=45) -> bool:
    """Загружает фото в Google Lens через страницу «Картинки» (значок камеры → поле выбора файла). Фото уходит в Google
    так же, как при ручной загрузке."""
    from selenium.webdriver.common.by import By

    _NUDGE.update(enter=False, tabs=0)
    end, last_click = time.time() + limit, 0.0
    while time.time() < end:
        _stop_check()
        if _challenge(drv):
            _wait_challenge(drv, say, 150)
        try:
            els = drv.find_elements(By.CSS_SELECTOR, 'input[type="file"]')
        except Exception:  # noqa: BLE001
            els = []
        if els:
            try:
                els[0].send_keys(os.path.abspath(path))
                say("Фото загружено, жду результаты…", 0.2)
                log.info("фото отправлено в Google: %s", os.path.basename(path))
                return True
            except Exception as e:  # noqa: BLE001
                log.warning("автозагрузка фото не удалась: %s", (str(e).splitlines() or [""])[0][:120])
        elif time.time() - last_click > 4:
            last_click = time.time()
            _open_upload_dialog(drv)
        time.sleep(1)
    say("Не удалось загрузить фото автоматически: на странице «Картинки» нажмите значок камеры и загрузите фото "
        "вручную — я подожду…", 0.2)
    return False


def _nudge(drv):
    """Если после загрузки открылось не то (поле «Спросите Google» с фото или вкладка с ИИ), аккуратно подталкиваем:
    один раз Enter в пустом запросе (запускает поиск по картинке) и клик по вкладке визуальных совпадений."""
    from selenium.webdriver.common.by import By

    try:
        u = (drv.current_url or "").lower()
        if not _NUDGE["enter"] and ("olud" in u or u.rstrip("/").endswith("google.com")):
            from selenium.webdriver.common.keys import Keys

            _NUDGE["enter"] = True
            drv.switch_to.active_element.send_keys(Keys.ENTER)
            log.info("отправлен Enter в поле запроса с фото")
            return
        if _NUDGE["tabs"] < 3:
            cond = " or ".join(f'contains(normalize-space(.), "{w}")' for w in _TAB_WORDS)
            for el in drv.find_elements(By.XPATH, f'//*[(self::a or self::button or @role="tab" or @role="link") and ({cond})]'):
                try:
                    el.click()
                    _NUDGE["tabs"] += 1
                    log.info("нажата вкладка визуальных совпадений")
                    return
                except Exception:  # noqa: BLE001
                    continue
    except Exception as e:  # noqa: BLE001
        log.debug("подталкивание не удалось: %s", (str(e).splitlines() or [""])[0][:100])


def _remember(drv, tag=""):
    """Запоминает, на чём остановился браузер, и сохраняет снимок окна (cache/compare/browser_last.png)."""
    try:
        d = CACHE_DIR / "compare"
        d.mkdir(parents=True, exist_ok=True)
        try:
            drv.save_screenshot(str(d / f"browser_last{tag}.png"))
        except Exception:  # noqa: BLE001
            pass
        txt = drv.execute_script("return (document.body && document.body.innerText || '').slice(0, 300);") or ""
        LAST.clear()
        LAST.update(url=drv.current_url, title=drv.title, text=" ".join(txt.split())[:200])
    except Exception:  # noqa: BLE001
        pass


def _settle(drv, say, limit=20):
    """Ждём, пока страница дорисуется: прокручиваем вниз, пока число загруженных картинок не перестанет расти."""
    end, last, stable = time.time() + limit, -1, 0
    while time.time() < end:
        _stop_check()
        drv.execute_script("window.scrollBy(0, Math.max(600, window.innerHeight * 0.8));")
        time.sleep(0.8)
        n = drv.execute_script(_JS_COUNT)
        say(f"Страница загружается, картинок: {n}…", 0.3)
        stable = stable + 1 if n == last else 0
        last = n
        if stable >= 3 and n > 0:
            break
    drv.execute_script("window.scrollTo(0, 0);")


def _shoot(drv, items, say, limit=100):
    """Снимает плитки с картинками прямо в браузере. Python часто не достаёт до серверов миниатюр Google
    (браузер достаёт — у него свой прокси/VPN), а скриншот элемента от CORS не зависит.
    Возвращает {адрес_картинки: PNG-байты} для http(s)-адресов."""
    from selenium.webdriver.common.by import By

    todo = [x for x in items if x["src"].startswith(("http://", "https://"))][:limit]
    out = {}
    for k, x in enumerate(todo):
        _stop_check()
        if k % 5 == 0:
            say(f"Снимаю плитки в браузере: {k}/{len(todo)}…", 0.35)
        try:
            el = drv.find_element(By.CSS_SELECTOR, f'img[data-gt="{x["n"]}"]')
            out.setdefault(x["src"], el.screenshot_as_png)
        except Exception as e:  # noqa: BLE001
            log.debug("плитка не снята: %s", (str(e).splitlines() or [""])[0][:80])
    return out


_IMG_URL = re.compile(r"\.(?:jpe?g|png|webp|gif|avif|bmp)(?:[?#]|$)", re.I)


def _is_image_url(u: str) -> bool:
    return bool(_IMG_URL.search(u or ""))


def _google_like(u: str) -> bool:
    h = (urlparse(u or "").hostname or "").lower()
    return (not h) or "google." in h or h.endswith("gstatic.com") or u.startswith(("about:", "chrome:", "data:"))


def _unwrap(u: str) -> str:
    """Редирект Google /url?q=… → конечный адрес."""
    try:
        p = urlparse(u)
        if "google." in (p.hostname or "") and p.path == "/url":
            q = parse_qs(p.query)
            return (q.get("url") or q.get("q") or [u])[0]
    except Exception:  # noqa: BLE001
        pass
    return u


def _diag(drv, tag):
    """Компактный отчёт об устройстве страницы (cache/compare/diag_<tag>.json): сколько ссылок, как устроены плитки."""
    import json

    try:
        d = CACHE_DIR / "compare"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"diag_{tag}.json").write_text(json.dumps(drv.execute_script(_JS_DIAG), ensure_ascii=False, indent=1),
                                            encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log.debug("диагностика страницы %s не собрана: %s", tag, (str(e).splitlines() or [""])[0][:80])


def _dump_tiles(items, tag=""):
    """Короткий отчёт о плитках (cache/compare/last_tiles.json) — чтобы разбирать «почему у плитки нет ссылки»."""
    import json

    try:
        d = CACHE_DIR / "compare"
        d.mkdir(parents=True, exist_ok=True)
        rows = [{"src": x["src"][:100], "size": f'{x.get("cw")}x{x.get("ch")}', "hrefs": (x.get("hrefs") or [])[:3],
                 "ctx": x.get("ctx", "")} for x in items[:80]]
        (d / f"last_tiles{tag}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


_tls = threading.local()


class _ThreadState:
    """Плитки страницы у каждого браузера (потока) свои: два браузера работают одновременно."""

    def __getitem__(self, k):
        return getattr(_tls, k, [])

    def __setitem__(self, k, v):
        setattr(_tls, k, v)


_STATE = _ThreadState()


def _collect(drv, say, tag=""):
    """Забирает со страницы результатов: html, итоговый адрес, адреса картинок, снимки плиток, ссылки плиток."""
    items = [x for x in (drv.execute_script(_JS_IMAGES) or []) if x.get("src")]
    imgs = [x["src"] for x in items]
    shots = _shoot(drv, items, say)
    html, final = drv.page_source, drv.current_url
    log.info("браузер: %s, картинок на странице: %d, снимков плиток: %d, html %d КБ",
             final[:80], len(imgs), len(shots), len(html) // 1024)
    srcmap = {x["src"]: x.get("hrefs") or [] for x in items if x.get("hrefs")}
    for x in items:
        if x.get("title"):
            TITLES.setdefault(x["src"], x["title"])
    _dump_tiles(items, tag)
    _STATE["items"] = items
    log.info("плиток со ссылкой на источник: %d из %d", len(srcmap), len(items))
    return html, final, imgs, shots, srcmap


def _ext_set(drv):
    try:
        return set(drv.execute_script(_JS_EXT) or [])
    except Exception:  # noqa: BLE001
        return set()


_JS_LINES = r"""
return Array.from(new Set((document.body.innerText || '').split('\n').map(function (x) { return x.trim(); })
  .filter(function (x) { return x.length >= 8 && x.length <= 240; }))).slice(0, 800);
"""
_JS_PROBE_DIAG = r"""
var vis = function (e) { var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight; };
var dlg = Array.from(document.querySelectorAll('[role=dialog],[aria-modal=true],[role=complementary],aside')).filter(vis)
  .slice(0, 4).map(function (e) {
    return {tag: e.tagName, role: e.getAttribute('role'), text: (e.innerText || '').slice(0, 500),
            links: Array.from(e.querySelectorAll('a[href]')).slice(0, 8).map(function (a) {
              return [(a.getAttribute('href') || '').slice(0, 140), (a.innerText || a.getAttribute('aria-label') || '').slice(0, 60)]; }),
            buttons: Array.from(e.querySelectorAll('button,[role=button]')).slice(0, 10).map(function (b) {
              return (b.innerText || b.getAttribute('aria-label') || '').slice(0, 40); })};
  });
return {url: location.href.slice(0, 160), title: document.title, dialogs: dlg,
        active: document.activeElement ? document.activeElement.outerHTML.slice(0, 300) : ''};
"""
_PROBE_DIAGS = [0]


def _dismiss_alert(drv):
    """Закрывает окно-предупреждение страницы (оно блокирует все команды браузера). Возвращает его текст или ''."""
    try:
        a = drv.switch_to.alert
        txt = a.text or ""
        try:
            a.dismiss()
        except Exception:  # noqa: BLE001
            a.accept()
        return txt
    except Exception:  # noqa: BLE001
        return ""


def _probe_dump(drv, x, lines0, ext0, handles0, url0, tag):
    """Первые пустые клики: что осталось на странице после клика (для разбора разметки)."""
    import json

    if _PROBE_DIAGS[0] >= 3:
        return
    _PROBE_DIAGS[0] += 1
    try:
        d = drv.execute_script(_JS_PROBE_DIAG)
        lines1 = drv.execute_script(_JS_LINES) or []
        d.update({"tile": x["src"][:100], "tag": tag, "url0": url0[:120], "handles": (len(handles0), len(drv.window_handles)),
                  "new_lines": [l for l in lines1 if l not in lines0][:40],
                  "new_ext": sorted(_ext_set(drv) - ext0)[:10]})
        out = CACHE_DIR / "compare"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"probe_fail_{_PROBE_DIAGS[0]}.json").write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log.debug("разбор клика не сохранён: %s", (str(e).splitlines() or [""])[0][:80])


_JS_GO_FIND = r"""
var re = /^(Перейти|Посетить сайт|Посетить|Открыть страницу|Visit|Go to site|Visit page)$/i;
var els = Array.from(document.querySelectorAll('a, button, [role=button], [role=link]')).filter(function (e) {
  var t = (((e.innerText || '') + '').trim()) || (e.getAttribute('aria-label') || '').trim();
  var r = e.getBoundingClientRect();
  return re.test(t) && r.width > 0 && r.height > 0;
});
"""
# панель просмотра справа: домен сайта, заголовок страницы и кнопка «Перейти» (у плиток Google ссылок в разметке нет)
_JS_PANEL = _JS_NORM + _JS_GO_FIND + r"""
if (!els.length) return null;
var go = els[0], a = go.closest('a[href]') || (go.tagName === 'A' ? go : null);
var href = a ? norm(a.getAttribute('href') || '') : '';
var box = go.parentElement;
for (var k = 0; box && k < 10; k++, box = box.parentElement) {
  if (((box.innerText || '').length > 40) && box.querySelector('img')) break;
}
var lines = ((box && box.innerText) || '').split('\n').map(function (x) { return x.trim(); }).filter(Boolean);
return {href: href, lines: lines.slice(0, 14)};
"""
_JS_GO = _JS_GO_FIND + "return els.length ? els[0] : null;"

DOMAINS = {}       # адрес картинки → домен сайта из панели просмотра («blagoveshhensk.domclick.ru»)
_SKIP_LINE = re.compile(r"^(Перейти|Посетить.*|Visit.*|Поделиться|Сохранить|Ещё|Больше|\d+\s*(?:из|of)\s*\d+)$", re.I)
_DOMAIN_LINE = re.compile(r"^[a-z0-9][a-z0-9.\-]*\.[a-z]{2,}$", re.I)


def _panel_fields(lines):
    """Из строк панели: (заголовок страницы, домен). Заголовок — самая длинная строка, не похожая на кнопку и домен."""
    dom = next((x for x in lines if _DOMAIN_LINE.match(x)), "")
    cand = [x for x in lines if x != dom and not _SKIP_LINE.match(x) and len(x) >= 10]
    return (max(cand, key=len) if cand else ""), dom


def _nav_check(drv, handles0, url0):
    """Что произошло после клика: (адрес, 'new_tab' | 'same_tab' | ''). Возвращает окно в исходное состояние."""
    from selenium.common.exceptions import TimeoutException

    hs = drv.window_handles
    if len(hs) > len(handles0):                                         # новая вкладка
        new = [h for h in hs if h not in handles0][0]
        drv.switch_to.window(new)
        time.sleep(0.7)
        url = drv.current_url
        if url.startswith("about:"):
            time.sleep(1.2)
            url = drv.current_url
        drv.close()
        drv.switch_to.window(handles0[0] if handles0[0] in drv.window_handles else drv.window_handles[0])
        return url, "new_tab"
    try:
        cur = drv.current_url
    except TimeoutException:
        cur = ""
    if cur and cur != url0:                                              # переход в этой же вкладке
        try:
            drv.back()
        except TimeoutException:
            pass
        time.sleep(1.5)
        if drv.current_url != url0:
            try:
                drv.get(url0)
            except TimeoutException:
                pass
            time.sleep(1.5)
        return cur, "same_tab"
    return "", ""


def _probe_links(drv, say, items, limit=10, budget=70.0, tag=""):
    """Данные плитки кликом. У плиток Google нет ссылок в разметке: это кнопки, по клику справа открывается панель с доменом
    сайта, заголовком страницы и кнопкой «Перейти». Кликаем, как человек, читаем панель (домен, описание) и берём адрес
    страницы: из кнопки «Перейти», а если ссылки в ней нет — нажимаем её и смотрим, куда привело (вкладка / переход).
    Возвращает {адрес картинки: {"url", "title", "domain"}}."""
    from selenium.common.exceptions import (StaleElementReferenceException, UnexpectedAlertPresentException, WebDriverException)
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.common.keys import Keys

    pick, seen = [], set()
    for x in items:
        hs = x.get("hrefs") or []
        if x["src"] in seen or x.get("form") or "get-images-cbir" in x["src"] or (hs and any(not _is_image_url(h) for h in hs)):
            continue          # страница у плитки уже есть; «get-images-cbir» — ваше собственное фото в окне Яндекса
        seen.add(x["src"])
        pick.append(x)
        if len(pick) >= limit:
            break
    out, st, t0 = {}, {"url": 0, "title": 0, "none": 0}, time.time()
    try:
        drv.set_page_load_timeout(12)                          # переход на чужой сайт не должен висеть
    except Exception:  # noqa: BLE001
        pass
    fails = 0
    try:
        for k, x in enumerate(pick):
            _stop_check()
            if time.time() - t0 > budget:
                break
            if fails >= 12 and not out:                         # двенадцать подряд пустых кликов — здесь это не работает, не тратим время
                log.info("плитки кликом (%s): двенадцать пустых подряд — останавливаюсь", tag)
                break
            say(f"Читаю описание и страницу плитки {k + 1}/{len(pick)}…", 0.3)
            rec = {"url": "", "title": "", "domain": ""}
            _dismiss_alert(drv)
            try:
                el = None
                for _try in range(2):                               # «stale element»: страница перерисовалась — ищем плитку заново
                    idx = drv.execute_script(_JS_FIND, x["src"])
                    if idx is None or idx < 0:
                        break
                    el = drv.execute_script("return document.images[arguments[0]];", idx)
                    if el is not None:
                        break
                    time.sleep(0.5)
                if el is None:
                    st["none"] += 1
                    continue
                handles0, url0, ext0 = list(drv.window_handles), drv.current_url, _ext_set(drv)
                try:
                    lines0 = set(drv.execute_script(_JS_LINES) or [])
                except Exception:  # noqa: BLE001
                    lines0 = set()
                try:
                    el.click()
                except UnexpectedAlertPresentException as ue:
                    at = _dismiss_alert(drv) or (getattr(ue, "alert_text", "") or "")
                    if at.strip().startswith(("http://", "https://")):
                        rec["url"] = at.strip().split()[0]            # окно-предупреждение несло адрес страницы
                except Exception:  # noqa: BLE001
                    try:
                        drv.execute_script("arguments[0].click();", el)
                    except StaleElementReferenceException:
                        idx = drv.execute_script(_JS_FIND, x["src"])
                        if idx is None or idx < 0:
                            st["none"] += 1
                            continue
                        drv.execute_script("document.images[arguments[0]].click();", idx)
                t_end = time.time() + 4.5
                while time.time() < t_end:
                    time.sleep(0.6)
                    url, how = _nav_check(drv, handles0, url0)
                    if url:                                         # клик сам привёл на сайт
                        rec["url"] = url
                        break
                    info = drv.execute_script(_JS_PANEL)
                    if info:                                        # открылась панель просмотра
                        rec["title"], rec["domain"] = _panel_fields(info.get("lines") or [])
                        if info.get("href"):
                            rec["url"] = info["href"]
                        else:                                       # кнопка без ссылки: нажимаем «Перейти»
                            go = drv.execute_script(_JS_GO)
                            if go is not None:
                                handles1, url1 = list(drv.window_handles), drv.current_url
                                try:
                                    go.click()
                                except Exception:  # noqa: BLE001
                                    drv.execute_script("arguments[0].click();", go)
                                time.sleep(1.5)
                                rec["url"], _how = _nav_check(drv, handles1, url1)
                        break
                at2 = _dismiss_alert(drv)
                if not rec["url"] and at2.strip().startswith(("http://", "https://")):
                    rec["url"] = at2.strip().split()[0]
                if not rec["url"]:                                  # запасной путь: появились новые внешние ссылки
                    new = [h for h in (_ext_set(drv) - ext0) if not _is_image_url(h)]
                    if new:
                        rec["url"] = new[0]
                if not rec["title"]:                                # панель не опознана: описание — новый текст на странице
                    try:
                        fresh = [l for l in (drv.execute_script(_JS_LINES) or []) if l not in lines0]
                    except Exception:  # noqa: BLE001
                        fresh = []
                    dom = next((l for l in fresh if _DOMAIN_LINE.match(l)), "")
                    cand = [l for l in fresh if l != dom and not _SKIP_LINE.match(l) and not _DOMAIN_LINE.match(l)
                            and len(l) >= 12 and re.search(r"[A-Za-zА-Яа-яЁё]{3}", l)]
                    if cand:
                        rec["title"] = max(cand[:12], key=len)[:200]
                        rec["domain"] = rec["domain"] or dom
                if not (rec["url"] or rec["title"]):
                    _probe_dump(drv, x, lines0, ext0, handles0, url0, tag)
                try:
                    ActionChains(drv).send_keys(Keys.ESCAPE).perform()
                except Exception:  # noqa: BLE001
                    pass
                rec["url"] = _unwrap(rec["url"])
                if rec["url"] and (_google_like(rec["url"]) or _is_image_url(rec["url"])):
                    rec["url"] = ""
                if rec["url"] or rec["title"]:
                    out[x["src"]] = rec
                    st["url" if rec["url"] else "title"] += 1
                    fails = 0
                else:
                    st["none"] += 1
                    fails += 1
            except WebDriverException as e:
                err = _convert(e)
                if isinstance(err, BrowserClosed):
                    raise err from e
                st["none"] += 1
                fails += 1
                _dismiss_alert(drv)
                log.debug("клик по плитке: %s", (str(e).splitlines() or [""])[0][:90])
    finally:
        try:
            drv.set_page_load_timeout(45)
        except Exception:  # noqa: BLE001
            pass
    log.info("плитки кликом (%s): проверено %d — страница и описание %d, только описание %d, ничего %d",
             tag, len(pick), st["url"], st["title"], st["none"])
    return out


def _merge_probe(sm, probed):
    """Результат клика → srcmap (страница первой, прямая ссылка на файл остаётся второй) + заголовки и домены."""
    for src, rec in probed.items():
        if rec.get("url"):
            sm[src] = [rec["url"]] + [h for h in sm.get(src, []) if _is_image_url(h)]
        if rec.get("title"):
            TITLES[src] = rec["title"]                      # заголовок из панели точнее, чем h3 рядом с плиткой
        if rec.get("domain"):
            DOMAINS[src] = rec["domain"]
    return sm


def _convert(e):
    """WebDriverException → понятная BrowserError (BrowserClosed, если окно закрыли)."""
    if STOP.is_set():
        return Stopped("Остановлено")
    low = str(e).lower()
    if any(k in low for k in ("no such window", "target window already closed", "invalid session",
                              "disconnected", "not reachable", "chrome not reachable")):
        return BrowserClosed("Окно браузера закрыли до завершения загрузки страницы.")
    return BrowserError("Ошибка браузера: " + (str(e).strip().splitlines() or [""])[0][:200])


def _precheck():
    if not available():
        raise BrowserError("Не установлен пакет selenium. Выполните: pip install selenium "
                           "(или заново запустите install.py), затем перезапустите программу.")


def _fetch_page(url: str, say=None, challenge_wait: int = 150, upload=None, visible=False):
    """Открывает url в браузере. Возвращает (html, итоговый_url, [адреса_картинок], {адрес: PNG-снимок плитки}, {адрес картинки: [ссылки плитки]}).
    upload — путь к фото: тогда оно автоматически загружается (url — страница загрузки)."""
    say = say or (lambda m, f=None: None)
    _precheck()
    from selenium.common.exceptions import TimeoutException, WebDriverException

    say("Запускаю браузер…", 0.1)
    drv = _make_driver(visible=visible)
    try:
        drv.set_page_load_timeout(45)
        say("Открываю страницу результатов…", 0.15)
        try:
            drv.get(url)
        except TimeoutException:
            log.warning("страница не догрузилась за 45 с — беру то, что есть")
        _wait_challenge(drv, say, challenge_wait)
        if upload:
            if not _upload(drv, upload, say):
                _need_user(drv)
            _follow_new_tab(drv)
        _wait_results(drv, say, nudge=bool(upload))
        _settle(drv, say)
        _remember(drv)
        return _collect(drv, say)
    except BrowserError:
        raise
    except WebDriverException as e:
        raise _convert(e) from e
    finally:
        _quit(drv)


def fetch_page(url: str, say=None, challenge_wait: int = 150, upload=None):
    """Open url in a real browser (opt-in only)."""
    _require_scraping()
    say = say or (lambda m, f=None: None)
    try:
        return _fetch_page(url, say, challenge_wait, upload, visible=False)
    except NeedUser:
        say("Нужна ваша помощь — открываю окно браузера…", 0.1)
        return _fetch_page(url, say, challenge_wait, upload, visible=True)


_ENGINES = (("google", "Google", "https://www.google.com/imghp?hl=ru"),
            ("yandex", "Яндекс", "https://yandex.ru/images/"))


def _reset_tabs(drv):
    """Закрывает лишние вкладки (после Google) и возвращается на первую."""
    try:
        hs = drv.window_handles
        for h in hs[1:]:
            drv.switch_to.window(h)
            drv.close()
        drv.switch_to.window(hs[0])
    except Exception:  # noqa: BLE001
        pass


def _interleave(lists):
    out, seen = [], set()
    for i in range(max((len(x) for x in lists), default=0)):
        for x in lists:
            if i < len(x) and x[i] not in seen:
                seen.add(x[i])
                out.append(x[i])
    return out


def _with_udm(url: str, udm: int) -> str:
    """Адрес той же выдачи Lens, но на вкладке: 48 — точные совпадения, 44 — визуальные (на вкладке по умолчанию у плиток
    нет ссылок на страницы: там ИИ-режим)."""
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    u = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != "udm"] + [("udm", str(udm))]
    return urlunparse(u._replace(query=urlencode(q)))


_GOOGLE_TABS = ((48, "точные совпадения"), (44, "визуальные совпадения"))


def _google_tabs(drv, say, challenge_wait):
    """После загрузки фото открывает вкладки совпадений и собирает их плитки (у них есть ссылки на страницы).
    Возвращает [(html, imgs, shots, srcmap)] — сбой одной вкладки не ломает остальные."""
    from selenium.common.exceptions import TimeoutException, WebDriverException

    base = drv.current_url
    if "vsrid=" not in base:
        return []
    out = []
    for udm, name in _GOOGLE_TABS:
        try:
            say(f"Google: вкладка «{name}»…", 0.2)
            try:
                drv.get(_with_udm(base, udm))
            except TimeoutException:
                log.warning("Google: вкладка «%s» не догрузилась — беру то, что есть", name)
            _wait_challenge(drv, say, challenge_wait)
            _wait_results(drv, say, limit=25, need=4)
            _settle(drv, say, limit=15)
            _remember(drv, f"_google_{udm}")
            _diag(drv, f"google_{udm}")
            html, _fin, imgs, sh, sm = _collect(drv, say, f"_google_{udm}")
            log.info("Google, вкладка «%s»: картинок %d, со ссылкой %d", name, len(imgs), len(sm))
            if imgs and len(sm) < max(1, 0.3 * len(imgs)):               # ссылок в разметке нет — пробуем кликом
                sm = _merge_probe(sm, _probe_links(drv, say, _STATE["items"], limit=40, budget=200.0, tag=f"google_{udm}"))
            out.append((html, imgs, sh, sm))
        except BrowserClosed:
            raise
        except BrowserError as e:
            log.warning("Google, вкладка «%s»: %s", name, e)
        except WebDriverException as e:
            err = _convert(e)
            if isinstance(err, BrowserClosed):
                raise err from e
            log.warning("Google, вкладка «%s»: %s", name, err)
    return out


def _run_engine(drv, key, title, url, photo, say, challenge_wait):
    """Один поисковик: открыть страницу, загрузить фото, дождаться и собрать результаты.
    Возвращает (html, итоговый_url, картинки, снимки, ссылки, вкладки). В скрытом окне при капче бросает NeedUser."""
    from selenium.common.exceptions import TimeoutException

    _reset_tabs(drv)
    say(f"{title}: открываю поиск по картинке…", 0.1)
    try:
        drv.get(url)
    except TimeoutException:
        log.warning("%s: страница не догрузилась за 45 с — беру то, что есть", title)
    _wait_challenge(drv, say, challenge_wait)
    if not _upload(drv, photo, say):
        _need_user(drv)                                           # загрузить фото сама не смогла — пусть загрузит человек
    _follow_new_tab(drv)
    _wait_results(drv, say, nudge=(key == "google"))
    _settle(drv, say)
    _remember(drv, "_" + key)
    _diag(drv, key)
    html, fin, imgs, sh, sm = _collect(drv, say, "_" + key)
    if key == "yandex" and imgs:                                  # у плиток Яндекса ссылки ведут на файлы: ищем страницы
        sm = _merge_probe(sm, _probe_links(drv, say, _STATE["items"], limit=8, tag="yandex"))
    if key == "google" and imgs and len(sm) < max(1, 0.3 * len(imgs)):    # на вкладке «Все» тоже читаем плитки кликом
        sm = _merge_probe(sm, _probe_links(drv, say, _STATE["items"], limit=40, budget=200.0, tag="google"))
    tabs = _google_tabs(drv, say, challenge_wait) if (key == "google" and imgs) else []
    return html, fin, imgs, sh, sm, tabs


def fetch_search(photo: str, say=None, engines=(), challenge_wait: int = 150, slot: int = 0):
    """Загружает фото в Google и Яндекс (поиск по картинке) в одном окне браузера и собирает результаты обоих.
    Возвращает (html, итоговый_url, [адреса_картинок], {адрес: PNG-снимок}, {адрес: [ссылки плитки]}, [заметки]).
    Если один из поисковиков ничего не показал (капча не пройдена, нет результатов), он пропускается с заметкой."""
    say = say or (lambda m, f=None: None)
    from . import build_flags as features
    if not features.allow_scraping():
        raise BrowserError("Автоматический поиск Google/Яндекс отключён. "
                           "Для личного использования: GRASINT_ALLOW_SCRAPING=1")
    _precheck()
    from selenium.common.exceptions import WebDriverException

    say("Запускаю браузер…", 0.05)
    drv = _make_driver(slot)
    htmls, lists, shots, srcmap, notes, final = [], [], {}, {}, [], ""
    try:
        drv.set_page_load_timeout(45)
        for key, title, url in [e for e in _ENGINES if e[0] in engines]:
            try:
                try:
                    html, fin, imgs, sh, sm, tabs = _run_engine(drv, key, title, url, photo, say, challenge_wait)
                except NeedUser:                                  # капча / ручная загрузка: показываем окно и повторяем
                    say(f"{title}: нужна ваша помощь — открываю окно браузера…", 0.1)
                    log.info("%s: скрытое окно не справилось — открываю видимое", title)
                    _quit(drv)
                    drv = _make_driver(slot, visible=True)
                    drv.set_page_load_timeout(45)
                    html, fin, imgs, sh, sm, tabs = _run_engine(drv, key, title, url, photo, say, challenge_wait)
            except BrowserClosed:
                raise
            except BrowserError as e:
                notes.append(f"{title}: {e}")
                log.warning("%s: %s", title, e)
                continue
            except WebDriverException as e:
                err = _convert(e)
                if isinstance(err, BrowserClosed):
                    raise err from e
                notes.append(f"{title}: {err}")
                continue
            if not imgs:
                notes.append(f"{title}: результатов не появилось (браузер остановился на {fin[:80]}).")
                continue
            for t_html, t_imgs, t_sh, t_sm in tabs:           # вкладки совпадений — первыми: у них есть ссылки
                htmls.append(t_html)
                lists.append(t_imgs)
                for k, v in t_sh.items():
                    shots.setdefault(k, v)
                for k, v in t_sm.items():
                    srcmap.setdefault(k, v)
            htmls.append(html)
            lists.append(imgs)
            final = final or fin
            for k, v in sh.items():
                shots.setdefault(k, v)
            for k, v in sm.items():
                srcmap.setdefault(k, v)
            notes.append(f"{title}: найдено картинок {len(imgs)}.")
        if not htmls:
            raise BrowserError("Ни Google, ни Яндекс не показали результатов. " + " ".join(notes))
        return "\n".join(htmls), final, _interleave(lists), shots, srcmap, notes
    except BrowserError:
        raise
    except WebDriverException as e:
        raise _convert(e) from e
    finally:
        _quit(drv)



def _fetch_text_images(queries, say=None, challenge_wait: int = 120, visible=False):
    """Картинки по ТЕКСТОВЫМ запросам (DuckDuckGo, у него нет поиска по фото) — в том же безопасном окне браузера.
    Возвращает (адреса_картинок, {адрес: PNG-снимок}, {адрес: [ссылки плитки]}, [заметки])."""
    from urllib.parse import quote

    say = say or (lambda m, f=None: None)
    _precheck()
    from selenium.common.exceptions import TimeoutException, WebDriverException

    say("DuckDuckGo: запускаю браузер…", 0.1)
    drv = _make_driver(visible=visible)
    lists, shots, srcmap, notes = [], {}, {}, []
    try:
        drv.set_page_load_timeout(45)
        for q in queries:
            try:
                say(f"DuckDuckGo: «{q[:50]}»…", 0.2)
                try:
                    drv.get(f"https://duckduckgo.com/?q={quote(q)}&iax=images&ia=images")
                except TimeoutException:
                    log.warning("DuckDuckGo: страница не догрузилась — беру то, что есть")
                _wait_challenge(drv, say, challenge_wait)
                _wait_results(drv, say, limit=40)
                _settle(drv, say, limit=12)
                _remember(drv, "_ddg")
                _html, fin, imgs, sh, sm = _collect(drv, say)
            except BrowserClosed:
                raise
            except NeedUser:
                if _challenge(drv):                       # настоящая проверка — пусть человек пройдёт её в видимом окне
                    raise
                notes.append(f"DuckDuckGo «{q[:40]}»: результатов не появилось.")
                continue
            except BrowserError as e:
                notes.append(f"DuckDuckGo «{q[:40]}»: {e}")
                continue
            except WebDriverException as e:
                err = _convert(e)
                if isinstance(err, BrowserClosed):
                    raise err from e
                notes.append(f"DuckDuckGo «{q[:40]}»: {err}")
                continue
            lists.append(imgs)
            for k, v in sh.items():
                shots.setdefault(k, v)
            for k, v in sm.items():
                srcmap.setdefault(k, v)
            notes.append(f"DuckDuckGo «{q[:40]}»: найдено картинок {len(imgs)}.")
        return _interleave(lists), shots, srcmap, notes
    except BrowserError:
        raise
    except WebDriverException as e:
        raise _convert(e) from e
    finally:
        _quit(drv)


def fetch_text_images(queries, say=None, challenge_wait: int = 120):
    """Images for text queries via a real browser (opt-in only)."""
    _require_scraping()
    say = say or (lambda m, f=None: None)
    try:
        return _fetch_text_images(queries, say, challenge_wait, visible=False)
    except NeedUser:
        say("Нужна ваша помощь — открываю окно браузера…", 0.1)
        return _fetch_text_images(queries, say, challenge_wait, visible=True)
