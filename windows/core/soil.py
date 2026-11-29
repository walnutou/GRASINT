"""Очень приблизительная подсказка по земле/почве на фото.

Это не точная почвенная карта: CLIP сравнивает кроп земли с типовыми описаниями,
а регионы — примерные. Результат НЕ исключает регионы из других блоков.
"""
from __future__ import annotations

from .terrain import clip_feature

SOILS = {
    "chernozem": {
        "ru": "чернозём / тёмная плодородная земля",
        "prompt": "a close-up photo of dark black chernozem soil, rich black earth",
        "regions": "юг России (Воронеж, Курск, Оренбург), Украина, Казахстан, Венгрия, США (Айова, Иллинойс), Аргентина",
    },
    "sandy": {
        "ru": "песок / светлая песчаная земля",
        "prompt": "a close-up photo of light sandy soil, sand grains",
        "regions": "побережья и пустыни: Египет, ОАЭ, Сахара, Средняя Азия, Австралия, песчаные берега Балтики",
    },
    "clay": {
        "ru": "глина / плотная бурая земля",
        "prompt": "a close-up photo of brown clay soil, compact earthy ground",
        "regions": "умеренные и субтропические районы: Средиземноморье, юг Европы, Турция, Иран, Китай, США",
    },
    "red": {
        "ru": "краснозём / красная земля",
        "prompt": "a close-up photo of red soil, red earth, iron-rich ground",
        "regions": "тропики и субтропики: Бразилия, Индия, Китай, Африка, Средиземноморье, Куба",
    },
    "rocky": {
        "ru": "каменистая земля / щебень / скалы",
        "prompt": "a close-up photo of rocky ground, gravel, stones and scree",
        "regions": "горы: Кавказ, Алтай, Альпы, Анды, Гималаи, Скандинавия, Крым",
    },
    "peat": {
        "ru": "торф / тёмная влажная лесная земля",
        "prompt": "a close-up photo of dark peat soil, wet forest floor",
        "regions": "север: Скандинавия, Сибирь, Канада, Ирландия, Шотландия, север США",
    },
    "saline": {
        "ru": "солончак / светлая солёная корка",
        "prompt": "a close-up photo of salty soil, white salt crust on dry ground",
        "regions": "засушливые области: Прикаспий, Средняя Азия, Ближний Восток, Австралия, запад США",
    },
    "loess": {
        "ru": "лёсс / пылеватая светло-жёлтая земля",
        "prompt": "a close-up photo of loess soil, pale yellow dusty earth",
        "regions": "Лёссовое плато Китая, Украина, Центральная Европа, Средний Запад США, Аргентина",
    },
    "volcanic": {
        "ru": "вулканическая земля / тёмный вулканический пепел",
        "prompt": "a close-up photo of dark volcanic soil, volcanic ash and basalt",
        "regions": "Камчатка, Исландия, Япония, Индонезия, Италия, Гавайи, Новая Зеландия",
    },
    "grass": {
        "ru": "трава / дёрн, а не голая земля",
        "prompt": "a close-up photo of grass and turf, green ground cover",
        "regions": "луга, степи и газоны умеренного пояса — почти везде, где достаточно влаги",
    },
    "snow": {
        "ru": "снег / лёд",
        "prompt": "a close-up photo of snow and ice on the ground",
        "regions": "Арктика, Антарктика, высокогорья, север России, Канада, Скандинавия",
    },
    "urban": {
        "ru": "асфальт / бетон / городская поверхность",
        "prompt": "a close-up photo of asphalt or concrete pavement in a city",
        "regions": "города — это не природная почва; подсказка по региону почти не работает",
    },
}

SURE_P, SURE_GAP = 0.42, 0.10


def _fallback(rgb):
    r, g, b = [v / 255.0 for v in rgb[:3]]
    mx, mn = max(r, g, b), min(r, g, b)
    if mx < 0.22:
        key = "chernozem"
    elif mx > 0.82 and mn > 0.70:
        key = "snow" if b >= r else "saline"
    elif r > g * 1.2 and r > b * 1.25:
        key = "red"
    elif g > r * 1.08 and g > b * 1.05:
        key = "grass"
    elif mx > 0.62 and r >= g >= b:
        key = "sandy"
    elif mx < 0.45:
        key = "peat"
    else:
        key = "clay"
    return key


class Cancelled(Exception):
    pass


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def analyze(path, point, model_dir=None, cancel=None):
    """point — (x, y) в координатах уже развёрнутого фото."""
    from PIL import Image, ImageOps

    _check(cancel)
    with Image.open(path) as im0:
        im = ImageOps.exif_transpose(im0).convert("RGB")
    W, H = im.size
    x, y = point
    side = max(48, int(min(W, H) * 0.10))
    x0 = max(0, min(W - side, int(x - side / 2)))
    y0 = max(0, min(H - side, int(y - side / 2)))
    crop = im.crop((x0, y0, x0 + side, y0 + side))
    mean = crop.resize((1, 1)).getpixel((0, 0))

    _check(cancel)
    probs = {}
    try:
        import torch
        from core import terrain
        _check(cancel)
        model, proc = terrain._clip_model(model_dir)
        _check(cancel)
        names = list(SOILS)
        texts = [SOILS[n]["prompt"] for n in names]
        with torch.no_grad():
            tf = clip_feature(model.get_text_features(**proc(text=texts, return_tensors="pt", padding=True)))
            tf = tf / tf.norm(dim=-1, keepdim=True)
            f = clip_feature(model.get_image_features(**proc(images=crop, return_tensors="pt")))
            f = f / f.norm(dim=-1, keepdim=True)
        scores = (100.0 * f @ tf.T).reshape(-1).softmax(0)
        probs = {k: float(v) for k, v in zip(names, scores, strict=False)}
    except Exception:
        probs = {}

    _check(cancel)
    if not probs:
        key = _fallback(mean)
        probs = {key: 1.0}

    ordered = sorted(probs.items(), key=lambda kv: -kv[1])
    top, p = ordered[0]
    second, p2 = ordered[1] if len(ordered) > 1 else (None, 0.0)
    return {
        "class": top,
        "label": SOILS[top]["ru"],
        "p": p,
        "second": second,
        "p2": p2,
        "sure": p >= SURE_P and p - p2 >= SURE_GAP,
        "probs": probs,
        "regions": SOILS[top]["regions"],
        "alternatives": [(SOILS[k]["ru"], v) for k, v in ordered[1:4]],
        "crop": crop,
        "mean_rgb": mean,
    }
