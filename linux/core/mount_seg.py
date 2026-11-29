"""Сегментация фото нейросетью SegFormer (ADE20K): горы, небо, вода, берег.

Горы: берётся верхняя граница класса «гора» там, где над ней небо. Строки зданий, деревьев и столбов в линию гор
не попадают. Граница уточняется по яркости (субпиксель), пропуски между точками заполняются, у каждой точки считается
вес — насколько контрастен край. Он используется при сравнении с рельефом, чтобы шумные столбцы меньше влияли на итог.

Вода: те же веса модели, классы water/sea/river/lake/waterfall. Нужны блоку «Вода и берег».
Пакет transformers и веса (~110 МБ) ставятся сами при первом запуске или кнопкой в Настройках.
"""
import threading

import numpy as np

from . import logbus, struct_detect

log = logbus.get("mount_seg")
MODEL = "nvidia/segformer-b2-finetuned-ade-512-512"
WATER_LABELS = ("water", "sea", "river", "lake", "waterfall")
MOUNT_LABELS = ("mountain", "hill")
_cache = {}
_lock = threading.Lock()
_infer_lock = threading.Lock()
_force_cpu = False       # после нехватки видеопамяти больше не пытаемся класть SegFormer на GPU


def _load(say, model_dir):
    from . import build_flags as features
    if not features.allow_noncommercial():
        raise RuntimeError("SegFormer отключён в коммерческой сборке: лицензия non-commercial")
    with _lock:
        if MODEL not in _cache:
            say("Загружаю нейросеть для гор и воды (один раз, ~110 МБ)…", 0.1)
            from transformers import SegformerForSemanticSegmentation, SegformerImageProcessor
            kw = {"cache_dir": str(model_dir)} if model_dir else {}
            _cache[MODEL] = (SegformerImageProcessor.from_pretrained(MODEL, **kw),
                             SegformerForSemanticSegmentation.from_pretrained(MODEL, **kw).eval())
    return _cache[MODEL]


def preload(device="cpu", model_dir=None, say=None):
    """Скачать SegFormer заранее (кнопка в Настройках). Возвращает (ok, сообщение)."""
    say = say or (lambda m, f=None: None)
    try:
        struct_detect.ensure_deps(say)
        _load(say, model_dir)
        return True, "SegFormer (горы и вода на фото) готов"
    except Exception as e:  # noqa: BLE001
        log.exception("SegFormer")
        return False, f"SegFormer не загрузился: {(str(e).splitlines() or [''])[0][:140]}"


def segment(im, say, device="cpu", model_dir=None):
    """Метки ADE20K для картинки: (label_map H×W, id2label).

    На маленькой видеокарте (2 ГБ) SegFormer может не поместиться рядом с GeoRSCLIP: тогда считаем на процессоре.
    Это медленнее, но поиск гор и воды работает, а не падает с OutOfMemoryError."""
    import torch
    global _force_cpu
    struct_detect.ensure_deps(say)
    proc, model = _load(say, model_dir)
    W, H = im.size
    s = 1024 / max(W, H)
    size = {"height": max(64, int(round(H * s / 32)) * 32), "width": max(64, int(round(W * s / 32)) * 32)}
    dev = device if device in ("cuda", "mps") and getattr(torch, device).is_available() else "cpu"
    if dev == "cuda" and not _force_cpu:
        try:
            torch.cuda.empty_cache()           # вернуть драйверу зарезервированное, но не занятое
            free, _total = torch.cuda.mem_get_info()
            if free < 1200 * 2 ** 20:          # активациям SegFormer на 1024 px нужно около гигабайта
                log.info("видеопамяти свободно %.0f МБ: SegFormer считаю на CPU", free / 2 ** 20)
                dev = "cpu"
        except Exception:  # noqa: BLE001
            pass
    if _force_cpu:
        dev = "cpu"
    say("Смотрю, что на фото (нейросеть)…", 0.5)

    def run(d):
        model.to(d)
        inp = proc(images=im, size=size, return_tensors="pt").to(d)
        with torch.no_grad():
            lg = model(**inp).logits
        lg = torch.nn.functional.interpolate(lg, size=(H, W), mode="bilinear", align_corners=False)
        return lg.argmax(1)[0].cpu().numpy(), model.config.id2label

    with _infer_lock:
        try:
            return run(dev)
        except Exception as e:  # noqa: BLE001
            if dev == "cpu" or "out of memory" not in str(e).lower():
                raise
            log.warning("SegFormer не поместился в видеопамять — перехожу на процессор")
            _force_cpu = True
            try:
                model.to("cpu")                 # сначала увести веса, потом вернуть память драйверу
                torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass
            say("Видеопамяти не хватило — считаю на процессоре, это медленнее…", 0.5)
            return run("cpu")


def _ids(ids, names):
    """Точные названия классов ADE20K. Раньше сравнивали по началу строки, и «sea» цепляло «seat»
    (сиденье), а «water» — «waterfall»; из-за этого тип воды мог стать «морем» по стульям в кадре."""
    want = {str(n).strip().lower() for n in names}
    return [int(k) for k, v in ids.items() if str(v).strip().lower() in want]


def masks(im, say, device="cpu", model_dir=None):
    """(mountain, sky) — булевы маски размера картинки."""
    lab, ids = segment(im, say, device, model_dir)
    return np.isin(lab, _ids(ids, MOUNT_LABELS)), np.isin(lab, _ids(ids, ("sky",)))


def water_masks(im, say, device="cpu", model_dir=None):
    """(water, sky, classes) — вода (все водные классы), небо и доли классов воды в кадре.

    classes: {"water": доля, "sea": ..., "river": ..., "lake": ..., "waterfall": ...} — чтобы отличить море от реки/озера.
    """
    lab, ids = segment(im, say, device, model_dir)
    water = np.isin(lab, _ids(ids, WATER_LABELS))
    sky = np.isin(lab, _ids(ids, ("sky",)))
    total = float(water.sum()) or 1.0
    classes = {}
    for name in WATER_LABELS:
        m = np.isin(lab, _ids(ids, (name,)))
        classes[name] = float(m.sum()) / total
    return water, sky, classes


def edge_from_masks(mount, sky, n_cols=200):
    """Верхняя граница гор там, где над ними небо: [[x, y]...] в координатах маски."""
    H, W = mount.shape
    need = max(5, H // 90)
    pts = []
    halfw = max(1, W // 300)
    for x in np.linspace(halfw, W - 1 - halfw, n_cols).astype(int):
        m = mount[:, x - halfw:x + halfw + 1].mean(axis=1) > 0.5
        s = sky[:, x - halfw:x + halfw + 1].mean(axis=1) > 0.5
        ys = np.flatnonzero(m)
        if not len(ys):
            continue
        y = None
        for cand in ys:
            if cand + need <= H and m[cand:cand + need].all():
                y = int(cand)
                break
        if y is None:
            continue
        above = s[max(0, y - need * 2):y]
        if len(above) and above.mean() >= 0.6:
            pts.append([int(x), y])
    return pts


def _subpixel(L, x, y, halfw=2, span=4):
    """Уточняет строку края по максимуму перепада яркости (небо светлее горы). Возвращает (y, контраст)."""
    H, W = L.shape
    x0, x1 = max(0, x - halfw), min(W, x + halfw + 1)
    y0, y1 = max(span, y - span), min(H - span, y + span + 1)
    if y1 - y0 < 2:
        return float(y), 0.0
    col = L[y0:y1, x0:x1].mean(axis=1)
    if col.size < 2 * span + 1:
        return float(y), 0.0
    # перепад «сверху вниз»: положительный, если сверху светлее
    g = np.convolve(col, np.ones(span) / span, mode="same")[:-span] - \
        np.convolve(col, np.ones(span) / span, mode="same")[span:]
    k = int(np.argmax(g))
    contrast = float(g[k])
    yy = y0 + k + span / 2.0
    return float(np.clip(yy, 0, H - 1)), contrast


def ridge_points(mount, sky, L, n_cols=220):
    """Точки верхней границы гор + веса 0..1. Субпиксель по яркости, пропуски заполняются, выбросы убираются."""
    H, W = mount.shape
    need = max(5, H // 90)
    halfw = max(1, W // 300)
    raw = []
    for x in np.linspace(halfw, W - 1 - halfw, n_cols).astype(int):
        m = mount[:, max(0, x - halfw):x + halfw + 1].mean(axis=1) > 0.5
        s = sky[:, max(0, x - halfw):x + halfw + 1].mean(axis=1) > 0.5
        ys = np.flatnonzero(m)
        if not len(ys):
            continue
        y = None
        for cand in ys:
            if cand + need <= H and m[cand:cand + need].all():
                y = int(cand)
                break
        if y is None:
            continue
        above = s[max(0, y - need * 2):y]
        if not len(above) or above.mean() < 0.6:
            continue
        yy, contrast = _subpixel(L, x, y, span=max(2, H // 300))
        raw.append((int(x), yy, contrast))
    if not raw:
        return [], []
    # выбросы: одиночные верхушки деревьев/столбов
    ys = np.array([p[1] for p in raw], float)
    med = np.array([np.median(ys[max(0, i - 2):i + 3]) for i in range(len(ys))])
    keep = [p for p, m in zip(raw, med, strict=False) if abs(p[1] - m) <= H * 0.07]
    if len(keep) < 5:
        keep = raw
    xs = np.array([p[0] for p in keep], float)
    ys = np.array([p[1] for p in keep], float)
    cs = np.array([max(0.0, p[2]) for p in keep], float)
    # заполняем разрывы (облако/дерево/здание закрыли гору), но не больше 12 % ширины
    step = W / max(1, n_cols - 1)
    max_gap = W * 0.12
    fx, fy, fc = [], [], []
    for i in range(len(xs)):
        fx.append(xs[i])
        fy.append(ys[i])
        fc.append(cs[i])
        if i + 1 < len(xs):
            gap = xs[i + 1] - xs[i]
            if step * 1.8 < gap <= max_gap:
                n = int(gap / step)
                for k in range(1, n):
                    t = k / n
                    fx.append(xs[i] + gap * t)
                    fy.append(ys[i] + (ys[i + 1] - ys[i]) * t)
                    fc.append(min(cs[i], cs[i + 1]) * 0.6)
    fx, fy, fc = np.array(fx, float), np.array(fy, float), np.array(fc, float)
    order = np.argsort(fx)
    fx, fy, fc = fx[order], fy[order], fc[order]
    # сглаживание
    k = 2
    med = np.array([np.median(fy[max(0, i - k):i + k + 1]) for i in range(len(fy))])
    sm = np.array([med[max(0, i - k):i + k + 1].mean() for i in range(len(med))])
    scale = max(8.0, float(np.percentile(fc, 75)) if len(fc) else 8.0)
    wt = np.clip(fc / scale, 0.25, 1.0)
    return [[float(x), float(y)] for x, y in zip(fx, sm, strict=False)], [float(v) for v in wt]


def upper_from_mask(sky, n_cols=60):
    """Нижняя граница неба в каждом столбце (первая сверху строка не неба): весь видимый горизонт, вместе с домами."""
    H, W = sky.shape
    pts = []
    halfw = max(1, W // 300)
    for x in np.linspace(halfw, W - 1 - halfw, n_cols).astype(int):
        s = sky[:, x - halfw:x + halfw + 1].mean(axis=1) > 0.5
        run = 0
        while run < H and s[run]:
            run += 1
        if run >= max(4, H // 60):            # в этом столбце сверху есть небо
            pts.append([int(x), int(min(run, H - 1))])
    return pts


def _smooth(pts, W):
    """Линия гор должна быть гладкой: пиксельные зубцы маски убираются медианой и скользящим средним по соседним точкам."""
    if len(pts) < 5:
        return pts
    pts = sorted(pts)
    xs = np.array([p[0] for p in pts], float)
    ys = np.array([p[1] for p in pts], float)
    k = 2
    med = np.array([np.median(ys[max(0, i - k):i + k + 1]) for i in range(len(ys))])
    out = np.array([med[max(0, i - k):i + k + 1].mean() for i in range(len(med))])
    return [[int(x), float(y)] for x, y in zip(xs, out, strict=False)]


def ridge(path, say, device="cpu", model_dir=None, max_w=1000):
    """(точки, W, H, f35, доля ширины, граница неба, веса точек). Координаты — на копии шириной до max_w."""
    from PIL import Image, ImageOps
    from . import structure_fit
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    f35 = structure_fit.exif_f35(path)
    if im.width > max_w:
        im = im.resize((max_w, int(im.height * max_w / im.width)))
    lab, ids = segment(im, say, device, model_dir)
    mount = np.isin(lab, _ids(ids, MOUNT_LABELS))
    sky = np.isin(lab, _ids(ids, ("sky",)))
    a = np.asarray(im, dtype=np.float32)
    L = a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114
    pts, wts = ridge_points(mount, sky, L)
    if len(pts) >= 5:
        ys = np.array([p[1] for p in pts], float)
        med = np.array([np.median(ys[max(0, i - 3):i + 4]) for i in range(len(ys))])
        keep = [i for i, m in enumerate(med) if abs(ys[i] - m) <= im.height * 0.06]
        pts = [pts[i] for i in keep]
        wts = [wts[i] for i in keep]
    pts = _smooth(pts, im.width)
    share = (max(p[0] for p in pts) - min(p[0] for p in pts)) / im.width if len(pts) > 1 else 0.0
    log.info("горы: точек %d, доля ширины %.2f, средний вес %.2f", len(pts), share,
             float(np.mean(wts)) if wts else 0.0)
    return pts, im.width, im.height, f35, share, upper_from_mask(sky), wts
