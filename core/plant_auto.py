"""Автоматическое определение растений на обычном фото: Grounding DINO + SAM 2 + уже подключённый PlantNet.

Как это работает
  1. Grounding DINO находит на фото растения по тексту («plant», «flower», «tree»…), в том числе мелкие и на сложном фоне.
  2. SAM 2 получает рамки и рисует точные маски растений.
  3. По маске делаются картинки для PlantNet: сначала растение на белом фоне с запасом вокруг, потом кадр с окружением.
     Растение не обрезается впритык: рамка расширяется на 18–35 %, чтобы остались листья, цветы, плоды и стебли.
  4. Каждое растение отправляется в PlantNet отдельно (vegetation.identify_by_photo — готовая интеграция, второго
     механизма нет). Нет результата — пробуется второй вариант кадра. Растений не нашлось — исходное фото целиком.

Модели грузятся один раз и живут в памяти (release() освобождает её). Всё бесплатно: модели с Hugging Face,
PlantNet по вашему ключу. Если SAM 2 недоступен (старый transformers, нет сети), маска строится OpenCV GrabCut по рамке,
если нет и Grounding DINO — вместо рамок берётся центральная часть фото, а потом всё фото целиком.

Единственная функция для интерфейса — run(...). Подключение в plants_page.py описано в инструкции.
"""
import importlib
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from . import logbus, vegetation
from .paths import CACHE_DIR

log = logbus.get("plant_auto")

DINO = "IDEA-Research/grounding-dino-tiny"          # ~690 МБ, 172 млн параметров
SAM = "facebook/sam2.1-hiera-tiny"                   # ~160 МБ, 39 млн параметров
PROMPT = "plant. flower. tree. bush. leaf. grass. fern. moss."
BOX_T, TEXT_T = 0.30, 0.25
MIN_SCORE = 0.15                                     # ниже этого оценка PlantNet считается «не распознано»
OUT_DIR = CACHE_DIR / "plants_auto"

_lock = threading.RLock()
_state = {"dino": None, "sam": None, "dev": None, "sam_failed": False, "dino_failed": False, "force_cpu": False}
MIN_VRAM_GB = 3.0                                    # Grounding DINO на видеокарте с меньшей памятью не помещается


class Cancelled(Exception):
    pass


# ------------------------------------------------------------ зависимости ----
def _ver(name):
    try:
        from importlib.metadata import version
        return tuple(int(x) for x in version(name).split(".")[:2] if x.isdigit())
    except Exception:  # noqa: BLE001
        return None


def ensure_deps(say=None):
    """Проверяет окружение и ставит только недостающее. Возвращает (ok, заметка).
    torch сам не ставится (он большой и нужен GeoCLIP; если его нет, программа и так не работает)."""
    say = say or (lambda m, f=None: None)
    try:
        import torch  # noqa: F401
    except Exception:  # noqa: BLE001
        return False, "Не найден torch (он нужен и GeoCLIP). Установите: pip install torch"
    note = ""
    tv = _ver("transformers")
    if tv is None or tv < (4, 56):
        # SAM 2 в transformers есть с 4.56; Grounding DINO — раньше. Обновляем один раз.
        with _lock:
            tv = _ver("transformers")
            if tv is None or tv < (4, 56):
                say("Обновляю пакет transformers (нужен для SAM 2, один раз)…", 0.02)
                err = ""
                for extra in ([], ["--break-system-packages"]):
                    r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                                        "-U", "transformers>=4.56"] + extra, capture_output=True, text=True, timeout=1500)
                    if r.returncode == 0:
                        break
                    err = ((r.stderr or r.stdout or "").strip().splitlines() or ["ошибка pip"])[-1][:160]
                    if "externally-managed" not in (r.stderr or "").lower():
                        break
                importlib.invalidate_caches()
                tv = _ver("transformers")
                if tv is None or tv < (4, 56):
                    note = f"transformers не обновился ({err}): вместо SAM 2 будет OpenCV GrabCut."
                    if tv is None:
                        return False, "Не установлен transformers. Установите: pip install -U transformers"
    return True, note


def _device(want):
    import torch
    if _state["force_cpu"]:
        return "cpu"
    if want == "cuda" and torch.cuda.is_available():
        try:
            free = torch.cuda.mem_get_info()[0] / 1e9
        except Exception:  # noqa: BLE001
            free = 99.0
        return "cuda" if free >= MIN_VRAM_GB else "cpu"
    if want == "mps" and getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _cache_root(model_dir):
    import os
    if model_dir:
        return Path(str(model_dir))
    return Path(os.environ.get("HF_HUB_CACHE") or (Path.home() / ".cache" / "huggingface" / "hub"))


def _with_progress(repo, model_dir, say, label, total_mb, frac0, frac1, fn):
    """Запускает fn() и пока она качает веса, показывает в статусе, сколько мегабайт уже скачано (Hugging Face пишет
    прогресс только в терминал)."""
    folder = _cache_root(model_dir) / ("models--" + repo.replace("/", "--"))
    stop = threading.Event()

    def size():
        try:
            return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) / 1e6
        except OSError:
            return 0.0

    def watch():
        while not stop.wait(1.0):
            mb = size()
            say(f"{label}: скачано {mb:.0f} из ~{total_mb} МБ…", frac0 + (frac1 - frac0) * min(1.0, mb / total_mb))
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        return fn()
    finally:
        stop.set()


def _load_dino(dev, model_dir, say):
    if _state["dino"] is not None:
        return _state["dino"]
    from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor
    say("Загружаю Grounding DINO (один раз, ~690 МБ)…", 0.1)
    kw = {"cache_dir": str(model_dir)} if model_dir else {}

    def load():
        return (AutoProcessor.from_pretrained(DINO, **kw),
                AutoModelForZeroShotObjectDetection.from_pretrained(DINO, **kw).eval().to(dev))
    _state["dino"] = _with_progress(DINO, model_dir, say, "Grounding DINO", 690, 0.1, 0.6, load)
    return _state["dino"]


def _load_sam(dev, model_dir, say):
    if _state["sam"] is not None:
        return _state["sam"]
    from transformers import Sam2Model, Sam2Processor
    say("Загружаю SAM 2 (один раз, ~160 МБ)…", 0.3)
    kw = {"cache_dir": str(model_dir)} if model_dir else {}

    def load():
        return (Sam2Processor.from_pretrained(SAM, **kw), Sam2Model.from_pretrained(SAM, **kw).eval().to(dev))
    _state["sam"] = _with_progress(SAM, model_dir, say, "SAM 2", 160, 0.6, 0.95, load)
    return _state["sam"]


def preload(device="cpu", model_dir=None, say=None):
    """Скачать и загрузить Grounding DINO и SAM 2 заранее (кнопка в Настройках). Возвращает (ok, сообщение)."""
    say = say or (lambda m, f=None: None)
    ok, note = ensure_deps(say)
    if not ok:
        return False, note
    dev = _device(device)
    with _lock:
        try:
            _load_dino(dev, model_dir, say)
        except Exception as e:  # noqa: BLE001
            log.exception("Grounding DINO")
            return False, f"Grounding DINO не загрузился: {(str(e).splitlines() or [''])[0][:140]}"
        try:
            _load_sam(dev, model_dir, say)
        except Exception as e:  # noqa: BLE001
            log.exception("SAM 2")
            _state["sam_failed"] = True
            return True, "Grounding DINO готов, SAM 2 не загрузился (маски будут строиться OpenCV GrabCut): " + \
                (str(e).splitlines() or [''])[0][:100]
        _state["dev"] = dev
    return True, f"Grounding DINO и SAM 2 готовы ({dev})"


def _is_oom(e):
    return "out of memory" in str(e).lower() or e.__class__.__name__ == "OutOfMemoryError"


def _gpu_safe(fn, want, notes):
    """fn(dev). Не хватило видеопамяти: модели выгружаются и вызов повторяется на процессоре (медленнее, но работает)."""
    dev = _device(want)
    try:
        return fn(dev)
    except Exception as e:  # noqa: BLE001
        if dev == "cpu" or not _is_oom(e):
            raise
        log.warning("не хватило видеопамяти, перехожу на процессор")
        _state["force_cpu"] = True
        notes.append("Видеопамяти не хватило (нужно около 3 ГБ): считаю на процессоре, это медленнее.")
        release()
        return fn("cpu")


def release():
    """Выгрузить модели из памяти (RAM/VRAM)."""
    with _lock:
        _state.update(dino=None, sam=None, sam_failed=False, dino_failed=False)
    try:
        import gc
        import torch
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------ обнаружение ----
def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    i = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i
    return i / u if u > 0 else 0.0


def pick_boxes(dets, W, H, max_plants=6):
    """dets: [(score, (x0, y0, x1, y1))] → отдельные растения: без дублей, без рамок-крошек и без рамки на весь кадр,
    если внутри неё есть другие (тогда она описывает «всё сразу»)."""
    dets = sorted(dets, key=lambda d: -d[0])
    area = W * H
    keep = []
    for sc, b in dets:
        a = (b[2] - b[0]) * (b[3] - b[1])
        if a < 0.004 * area:
            continue
        if any(_iou(b, k[1]) > 0.5 for k in keep):
            continue
        keep.append((sc, b))
    # части растения (бутон, лист, цветок внутри куста) в отдельные «растения» не превращаются: если рамка почти целиком
    # лежит внутри другой, большей, она часть той. Отдельные растения (рамки не вложены) остаются раздельными.
    def inside(b, o):
        ix = max(0.0, min(b[2], o[2]) - max(b[0], o[0]))
        iy = max(0.0, min(b[3], o[3]) - max(b[1], o[1]))
        ab = (b[2] - b[0]) * (b[3] - b[1])
        ao = (o[2] - o[0]) * (o[3] - o[1])
        return ab > 0 and ix * iy / ab >= 0.8 and ao > ab * 1.3
    keep = [k for k in keep if not any(inside(k[1], o[1]) for o in keep if o is not k)]
    big = [k for k in keep if (k[1][2] - k[1][0]) * (k[1][3] - k[1][1]) > 0.8 * area]
    if big and len(keep) > len(big):
        keep = [k for k in keep if k not in big]
    return keep[:max_plants]


def detect(img, dev, model_dir, say, box_t=BOX_T, text_t=TEXT_T):
    """Рамки растений [(score, (x0, y0, x1, y1))] в пикселях img. Пустой список — не найдено."""
    import torch
    proc, model = _load_dino(dev, model_dir, say)
    W, H = img.size
    try:                                              # кадр поменьше: памяти нужно в разы меньше, растения всё равно видны
        inp = proc(images=img, text=PROMPT, size={"shortest_edge": 640, "longest_edge": 1000}, return_tensors="pt").to(dev)
    except (TypeError, ValueError):
        inp = proc(images=img, text=PROMPT, return_tensors="pt").to(dev)
    with torch.inference_mode():
        out = model(**inp)
    res = None
    for kw in ({"threshold": box_t, "text_threshold": text_t}, {"box_threshold": box_t, "text_threshold": text_t}):
        try:
            res = proc.post_process_grounded_object_detection(out, inp.input_ids, target_sizes=[(H, W)], **kw)[0]
            break
        except TypeError:
            continue
    if res is None:
        return []
    boxes = res["boxes"].cpu().numpy().tolist()
    scores = res["scores"].cpu().numpy().tolist()
    return [(float(s), tuple(float(v) for v in b)) for s, b in zip(scores, boxes, strict=False)]


# ----------------------------------------------------------------- маски ----
def segment_sam(img, boxes, dev, model_dir, say):
    """Маски SAM 2 по рамкам: список булевых массивов H×W."""
    import torch
    proc, model = _load_sam(dev, model_dir, say)
    inp = proc(images=img, input_boxes=[[list(b) for b in boxes]], return_tensors="pt").to(dev)
    with torch.inference_mode():
        out = model(**inp, multimask_output=False)
    masks = proc.post_process_masks(out.pred_masks.cpu(), inp["original_sizes"].cpu())[0]
    res = []
    for m in masks:
        m = m.float().numpy() if hasattr(m, "numpy") else np.asarray(m, float)
        while m.ndim > 2:
            m = m[0]
        res.append(m > 0.5)
    return res


def segment_grabcut(img, box):
    """Запасной вариант без SAM: OpenCV GrabCut по рамке."""
    import cv2
    a = np.asarray(img.convert("RGB"))[..., ::-1].copy()
    H, W = a.shape[:2]
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W - 1, x1), min(H - 1, y1)
    if x1 - x0 < 8 or y1 - y0 < 8:
        m = np.zeros((H, W), bool)
        m[y0:y1, x0:x1] = True
        return m
    mask = np.zeros((H, W), np.uint8)
    bg, fg = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(a, mask, (x0, y0, x1 - x0, y1 - y0), bg, fg, 4, cv2.GC_INIT_WITH_RECT)
    except cv2.error:
        m = np.zeros((H, W), bool)
        m[y0:y1, x0:x1] = True
        return m
    m = (mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)
    if m.sum() < 0.05 * (x1 - x0) * (y1 - y0):       # маска пустая: берём всю рамку
        m = np.zeros((H, W), bool)
        m[y0:y1, x0:x1] = True
    return m


# ------------------------------------------------------------ картинки ----
def _bbox(mask):
    ys, xs = np.nonzero(mask)
    if not len(xs):
        return None
    return float(xs.min()), float(ys.min()), float(xs.max()) + 1, float(ys.max()) + 1


def _grow(b, W, H, k):
    w, h = b[2] - b[0], b[3] - b[1]
    m = max(w, h) * k
    return (max(0, b[0] - m), max(0, b[1] - m), min(W, b[2] + m), min(H, b[3] + m))


def make_variants(img, box, mask):
    """Варианты кадра для PlantNet: [(название, PIL.Image)].
    1. «с окружением»: исходные пиксели в рамке с запасом 35 %. PlantNet обучен на обычных фото, поэтому это основной.
    2. «на белом фоне»: маска чуть расширена, рамка с запасом 18 %. Запасной, для сложного фона: на белых цветах маска
       бывает неточной и белый фон съедает лепестки, поэтому по умолчанию он не первый."""
    from PIL import Image
    import cv2
    W, H = img.size
    a = np.asarray(img.convert("RGB"))
    vs = []
    x0, y0, x1, y1 = [int(v) for v in _grow(tuple(box), W, H, 0.35)]
    vs.append(("с окружением", img.convert("RGB").crop((x0, y0, x1, y1))))
    b = _bbox(mask) if mask is not None else None
    b = b or tuple(box)
    if mask is not None and mask.any():
        k = max(3, int(max(b[2] - b[0], b[3] - b[1]) * 0.03)) | 1
        md = cv2.dilate(mask.astype(np.uint8), np.ones((k, k), np.uint8)) > 0
        out = np.full_like(a, 255)
        out[md] = a[md]
        x0, y0, x1, y1 = [int(v) for v in _grow(b, W, H, 0.18)]
        vs.append(("на белом фоне", Image.fromarray(out[y0:y1, x0:x1])))
    return vs


def _save(im, name):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    side = max(im.size)
    if side > 1280:                                    # PlantNet хватает; быстрее отправка
        k = 1280 / side
        im = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))))
    p = OUT_DIR / name
    im.convert("RGB").save(p, quality=92)
    return str(p)


# ------------------------------------------------------------------ главное ----
def run(path, api_key, say=None, cancel=None, device="cpu", model_dir=None, max_plants=6, identify=None):
    """Полный цикл. Возвращает:
      {"plants": [{"index", "score_det", "box", "crop": путь, "variant": название, "species": [...PlantNet...],
                   "top": {...} или None, "local": {...} или None, "tried": [названия вариантов]}],
       "mode": "auto" | "whole" ,  "notes": [строки], "secs": число}
    species: список {'scientificName','score','family'} из vegetation.identify_by_photo (та же интеграция PlantNet).
    Если ключа PlantNet нет, поле species пустое, но crop готов (его можно отправить вручную).
    identify — функция (путь, ключ) → список/None; по умолчанию vegetation.identify_by_photo (подмена нужна для тестов)."""
    from PIL import Image, ImageOps
    say = say or (lambda m, f=None: None)
    identify = identify or vegetation.identify_by_photo
    t0 = time.time()
    notes = []
    stamp = int(time.time() * 1000)

    def check():
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    with Image.open(path) as im0:
        img = ImageOps.exif_transpose(im0).convert("RGB")
    if max(img.size) > 2200:                           # для обнаружения и масок хватает, экономит RAM/VRAM
        k = 2200 / max(img.size)
        img = img.resize((int(img.width * k), int(img.height * k)))
    W, H = img.size

    boxes, masks = [], []
    ok, note = ensure_deps(say)
    if note:
        notes.append(note)
    if ok and not _state["dino_failed"]:
        try:
            def go(dev):
                _state["dev"] = dev
                say("Ищу растения на фото (Grounding DINO)…", 0.2)
                dets = detect(img, dev, model_dir, say)
                check()
                bx = pick_boxes(dets, W, H, max_plants)
                if not bx:
                    # второй заход с мягким порогом: мелкие растения на сложном фоне
                    dets = detect(img, dev, model_dir, say, box_t=0.2, text_t=0.18)
                    bx = pick_boxes(dets, W, H, max_plants)
                return bx
            with _lock:
                boxes = _gpu_safe(go, device, notes)
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("Grounding DINO")
            _state["dino_failed"] = True
            notes.append(f"Grounding DINO недоступен ({str(e).splitlines()[0][:120] if str(e) else e.__class__.__name__}).")
    elif not ok:
        notes.append(note)
    check()

    if boxes:
        sam_ok = ok and not _state["sam_failed"] and not _state["dino_failed"]
        if sam_ok:
            try:
                def go_sam(dev):
                    _state["dev"] = dev
                    say("Выделяю растения (SAM 2)…", 0.5)
                    return segment_sam(img, [b for _, b in boxes], dev, model_dir, say)
                with _lock:
                    masks = _gpu_safe(go_sam, device, notes)
            except Exception:  # noqa: BLE001
                log.exception("SAM 2")
                _state["sam_failed"] = True
                notes.append("SAM 2 не загрузился: маски построены OpenCV GrabCut (чуть грубее).")
                masks = []
        if len(masks) != len(boxes):
            masks = [segment_grabcut(img, b) for _, b in boxes]
    check()

    targets = []                                       # (индекс, оценка, рамка, маска)
    mode = "auto"
    for i, ((sc, b), m) in enumerate(zip(boxes, masks, strict=False), 1):
        targets.append((i, sc, b, m))
    if not targets:
        mode = "whole"
        notes.append("Растения на фото не найдены автоматически: отправляю исходное фото целиком.")
        targets.append((1, 0.0, (0.0, 0.0, float(W), float(H)), None))

    plants = []
    for n, (i, sc, b, m) in enumerate(targets):
        check()
        say(f"PlantNet: растение {n + 1} из {len(targets)}…", 0.6 + 0.38 * n / max(1, len(targets)))
        if mode == "whole":
            variants = [("исходное фото", img)]
        else:
            variants = make_variants(img, b, m)
        rec = {"index": i, "score_det": round(sc, 2), "box": [round(v) for v in b], "crop": None, "variant": "",
               "species": [], "top": None, "local": None, "tried": []}
        best = None
        for vname, vim in variants[:2]:                # не больше двух попыток на растение
            if vname == "на белом фоне" and best is not None and best[1] and best[1][0]["score"] >= MIN_SCORE:
                break                                  # вариант на белом фоне — только если обычный кадр ничего не дал:
                                                       # на пятнах без лепестков PlantNet выдаёт ложную высокую оценку
            p = _save(vim, f"p_{stamp}_{i}_{len(rec['tried'])}.jpg")
            rec["tried"].append(vname)
            if rec["crop"] is None:
                rec["crop"], rec["variant"] = p, vname
            if not api_key:
                break
            res = identify(p, api_key)
            if res is None:
                notes.append("PlantNet не ответил: проверьте ключ и интернет.")
                best = None
                break
            if res and (best is None or not best[1] or res[0]["score"] > best[1][0]["score"]):
                best = (p, res, vname)
        if best:
            rec["crop"], rec["species"], rec["variant"] = best[0], best[1], best[2]
            rec["top"] = best[1][0]
            rec["local"] = vegetation.match_local(best[1][0]["scientificName"])
        plants.append(rec)
    if mode == "auto" and api_key and max([p["top"]["score"] for p in plants if p["top"]] or [0.0]) < 0.7:
        # вырезки не дали уверенного ответа: PlantNet смотрит и на исходное фото целиком (там виден весь вид растения)
        p = _save(img, f"p_{stamp}_whole.jpg")
        res = identify(p, api_key)
        same = res and any(q["top"] and q["top"]["scientificName"] == res[0]["scientificName"] for q in plants)
        if res and res[0]["score"] >= MIN_SCORE and not same:
            plants.append({"index": len(plants) + 1, "score_det": 0.0, "box": [0, 0, W, H], "crop": p,
                           "variant": "исходное фото", "species": res, "top": res[0],
                           "local": vegetation.match_local(res[0]["scientificName"]), "tried": ["исходное фото"]})
            notes.append("По вырезкам PlantNet не был уверен: добавлен результат по всему фото.")
    plants.sort(key=lambda p: -(p["top"]["score"] if p["top"] else -1))      # лучший ответ первым
    if not api_key:
        notes.append("Нет ключа PlantNet (Настройки → Токены и ключи API): растения найдены и вырезаны, но вид не определён.")
    say("Готово", 1.0)
    return {"plants": plants, "mode": mode, "notes": [n for n in notes if n], "secs": time.time() - t0}
