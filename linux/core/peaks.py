"""Узнаёт известную вершину на фото (Эверест, Маттерхорн, Фудзи…) по сходству картинки с названием (CLIP, пакет transformers).

Зачем: линия гор сама по себе не говорит, где снято, а центр поиска, подставленный из другого места (например, из
анализа города), уводит поиск за тысячи километров. Если вершина узнана, центр ставится на неё. Модель openai/clip-vit-base-patch32
(~600 МБ) качается сама при первом использовании или кнопкой в Настройках."""
import threading

from . import logbus, struct_detect

log = logbus.get("peaks")
MODEL = "openai/clip-vit-base-patch32"
# (название, по-русски, широта, долгота)
PEAKS = [
    ("Mount Everest", "Эверест", 27.9881, 86.9250), ("Lhotse", "Лхоцзе", 27.9617, 86.9330),
    ("Island Peak Imja Tse", "Айленд-Пик (Имджа-Це)", 27.9222, 86.9383), ("Nuptse", "Нупцзе", 27.9667, 86.8833),
    ("Pumori", "Пумори", 28.0147, 86.8280), ("Lobuche peak", "Лобуче", 27.9608, 86.8100),
    ("Ama Dablam", "Ама-Даблам", 27.8617, 86.8614), ("K2", "К2 (Чогори)", 35.8825, 76.5133),
    ("Kangchenjunga", "Канченджанга", 27.7025, 88.1475), ("Makalu", "Макалу", 27.8897, 87.0886),
    ("Cho Oyu", "Чо-Ойю", 28.0942, 86.6608), ("Annapurna", "Аннапурна", 28.5961, 83.8203),
    ("Machapuchare", "Мачапучаре", 28.4947, 83.9489), ("Dhaulagiri", "Дхаулагири", 28.6967, 83.4875),
    ("Nanga Parbat", "Нангапарбат", 35.2375, 74.5892), ("Matterhorn", "Маттерхорн", 45.9763, 7.6586),
    ("Mont Blanc", "Монблан", 45.8326, 6.8652), ("Eiger", "Айгер", 46.5776, 8.0053),
    ("Jungfrau", "Юнгфрау", 46.5368, 7.9626), ("Mount Fuji", "Фудзи", 35.3606, 138.7274),
    ("Mount Kilimanjaro", "Килиманджаро", -3.0674, 37.3556), ("Mount Elbrus", "Эльбрус", 43.3499, 42.4453),
    ("Mount Kazbek", "Казбек", 42.6989, 44.5175), ("Mount Ararat", "Арарат", 39.7019, 44.2983),
    ("Belukha mountain Altai", "Белуха", 49.8069, 86.5936), ("Denali", "Денали", 63.0692, -151.0063),
    ("Aconcagua", "Аконкагуа", -32.6532, -70.0109), ("Fitz Roy", "Фицрой", -49.2714, -73.0431),
    ("Cuernos del Paine", "Торрес-дель-Пайне", -50.9496, -73.0603), ("Half Dome", "Хаф-Доум", 37.7459, -119.5332),
    ("Mount Rainier", "Рейнир", 46.8523, -121.7603), ("Mount Hood", "Худ", 45.3735, -121.6959),
    ("Mount Shasta", "Шаста", 41.4092, -122.1949), ("Grand Teton", "Гранд-Титон", 43.7412, -110.8024),
    ("Aoraki Mount Cook", "Аораки (Кука)", -43.5950, 170.1418), ("Mount Olympus", "Олимп", 40.0856, 22.3586),
    ("Mount Etna", "Этна", 37.7510, 14.9934), ("Mount Teide", "Тейде", 28.2723, -16.6425),
    ("Gerlach peak High Tatras", "Герлах", 49.1648, 20.1337), ("Triglav", "Триглав", 46.3783, 13.8367),
    ("Ushba", "Ушба", 43.1167, 42.6167), ("Klyuchevskaya Sopka volcano", "Ключевская сопка", 56.0564, 160.6381),
    ("Avachinsky volcano", "Авачинская сопка", 53.2558, 158.8314), ("Mount Kenya", "Кения", -0.1521, 37.3084),
    ("Huascaran", "Уаскаран", -9.1219, -77.6044), ("Chimborazo", "Чимборасо", -1.4693, -78.8175),
    ("Cotopaxi", "Котопахи", -0.6838, -78.4372), ("Mount Damavand", "Демавенд", 35.9558, 52.1097),
    ("Mount Kinabalu", "Кинабалу", 6.0753, 116.5581), ("Mount Kailash", "Кайлас", 31.0675, 81.3119),
    ("Namcha Barwa", "Намджагбарва", 29.6333, 95.0556), ("Minya Konka Gongga", "Гонгга", 29.5950, 101.8794),
    ("Pik Lenin", "пик Ленина", 39.3417, 72.8786), ("Khan Tengri", "Хан-Тенгри", 42.2167, 80.1667),
    ("Ismoil Somoni Peak", "пик Исмоила Сомони", 38.9419, 72.0128), ("Mount Sinai", "Синай", 28.5392, 33.9750),
    ("Mount Ushba", "Ушба", 43.1167, 42.6167), ("Mount Ruapehu", "Руапеху", -39.2810, 175.5640),
    ("Mount Rushmore skyline Black Hills", "Блэк-Хиллс", 43.8791, -103.4591),
    ("Dolomites Tre Cime di Lavaredo", "Тре-Чиме", 46.6188, 12.3027), ("Mount Pilatus", "Пилатус", 46.9786, 8.2517),
]
GENERIC = ["a photo of a mountain", "a photo of snowy mountains", "a photo of hills", "a photo of a rocky mountain range"]
_lock = threading.Lock()
_cache = {}


def _load(say, model_dir):
    with _lock:
        if MODEL in _cache:
            return _cache[MODEL]
        struct_detect.ensure_deps(say)
        from transformers import CLIPModel, CLIPProcessor
        say("Загружаю CLIP (узнаёт известные вершины, один раз ~600 МБ)…", 0.05)
        kw = {"cache_dir": str(model_dir)} if model_dir else {}
        _cache[MODEL] = (CLIPProcessor.from_pretrained(MODEL, **kw), CLIPModel.from_pretrained(MODEL, **kw).eval())
        return _cache[MODEL]


def preload(device="cpu", model_dir=None, say=None):
    say = say or (lambda m, f=None: None)
    try:
        _load(say, model_dir)
        return True, "CLIP (узнаёт известные вершины) готов"
    except Exception as e:  # noqa: BLE001
        log.exception("CLIP peaks")
        return False, f"CLIP не загрузился: {(str(e).splitlines() or [''])[0][:140]}"


def identify(photo, say=None, device="cpu", model_dir=None, top=3):
    """[{'name','ru','lat','lon','prob'}] по убыванию; prob — доля среди вершин и общих описаний «гора». Пусто, если не гора."""
    import torch
    from PIL import Image, ImageOps
    say = say or (lambda m, f=None: None)
    proc, model = _load(say, model_dir)
    say("Проверяю, не известная ли это вершина…", 0.1)
    im = ImageOps.exif_transpose(Image.open(photo)).convert("RGB")
    texts = [f"a photo of {p[0]}" for p in PEAKS] + GENERIC
    dev = device if device in ("cuda", "mps") and getattr(torch, device).is_available() else "cpu"
    model.to(dev)
    inp = proc(text=texts, images=im, return_tensors="pt", padding=True).to(dev)
    with torch.no_grad():
        p = model(**inp).logits_per_image.softmax(dim=1)[0].cpu().numpy()
    gen = float(p[len(PEAKS):].sum())
    order = sorted(range(len(PEAKS)), key=lambda i: -p[i])[:top]
    out = [{"name": PEAKS[i][0], "ru": PEAKS[i][1], "lat": PEAKS[i][2], "lon": PEAKS[i][3], "prob": float(p[i])} for i in order]
    log.info("вершины: %s; общих «гора»: %.2f", [(o["ru"], round(o["prob"], 2)) for o in out], gen)
    return out
