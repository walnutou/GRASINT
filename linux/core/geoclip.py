"""Шаг 1: GeoCLIP — координаты по изображению.

Модель geoclip (VicenteVivan/geo-clip) возвращает top_k координат и вероятностей.
Работает с изображениями ~224×224, влезает на GTX 1050 (2 ГБ).
Метод predict(image_path, top_k=N) возвращает (gps_tensor, probs_tensor).
"""
import time

import numpy as np

from . import logbus

log = logbus.get("geoclip")

DEFAULT_TOP_K = 10


class ModelMissing(RuntimeError):
    pass


def softmax(x):
    """Стандартный softmax для numpy-массива. Оставлен для совместимости с
    landmarks.py и terrain.py, которые раньше брали его из streetclip.py."""
    x = np.asarray(x, dtype=np.float32)
    x = x - x.max()
    e = np.exp(x)
    return e / e.sum()


def _local_clip_path():
    """Путь к уже скачанному CLIP ViT-L/14 или None, если его нет в кэше."""
    try:
        from huggingface_hub import snapshot_download
        return snapshot_download("openai/clip-vit-large-patch14",
                                local_files_only=True)
    except Exception:  # noqa: BLE001 — нет кэша/старая версия hub
        return None


class GeoCLIPLocator:
    """Совместимый интерфейс со StreetCLIP: predict() возвращает тот же формат словаря,
    чтобы pipeline.py и analyze.py почти не пришлось переделывать."""

    def __init__(self, gaz=None, device="cpu", model_id="geoclip", threads=0, model_dir=None, **_):
        self.gaz = gaz
        self.device = device
        self.model_id = model_id
        self.threads = threads
        self.model = None
        self.actual_device = "cpu"
        self._gal = None                  # для точек галереи GeoCLIP: страна и область ближайшего города (считается один раз)

    @property
    def loaded(self) -> bool:
        return self.model is not None

    def load(self):
        t0 = time.time()
        try:
            import torch
            from geoclip import GeoCLIP
        except ImportError as e:
            raise ModelMissing("GeoCLIP не установлен: pip install geoclip") from e

        if self.threads and self.threads > 0:
            torch.set_num_threads(self.threads)

        dev = self.device
        if dev == "cuda" and not torch.cuda.is_available():
            log.warning("CUDA недоступна — использую CPU")
            dev = "cpu"

        if dev == "cuda":
            try:
                total = torch.cuda.get_device_properties(0).total_memory / 2**30
            except Exception:  # noqa: BLE001
                total = 0
            if total < 3.5:                                   # GeoCLIP ~1,7 ГБ: на 2 ГБ не остаётся места для MegaLoc
                log.info("видеопамяти %.1f ГБ мало: GeoCLIP считаю на CPU, видеокарту оставляю MegaLoc и отбору снимков", total)
                dev = "cpu"
        log.info("Загрузка GeoCLIP (устройство: %s)…", dev)
        # CLIP ViT-L/14 (~1,7 ГБ) уже лежит в кэше Hugging Face. Если передать
        # локальный путь, transformers не ходит в сеть за проверкой версии:
        # иначе на медленном/заблокированном канале загрузка висит минутами.
        clip_path = _local_clip_path()
        if clip_path:
            log.info("CLIP ViT-L/14 найден локально, сеть не нужна")
            self.model = GeoCLIP(clip_path=str(clip_path))
        else:
            log.info("CLIP ViT-L/14 в кэше не найден — будет скачан")
            self.model = GeoCLIP()
        if hasattr(self.model, "to"):
            try:
                self.model.to(dev)
            except RuntimeError as e:                          # 2 ГБ видеопамяти могут не хватить
                if "out of memory" not in str(e).lower():
                    raise
                log.warning("GeoCLIP не поместился в видеопамять — считаю на CPU")
                torch.cuda.empty_cache()
                dev = "cpu"
                self.model.to(dev)
        if hasattr(self.model, "eval"):
            self.model.eval()
        self.actual_device = dev
        log.info("GeoCLIP готов за %.1f с", time.time() - t0)


    # ---- ограничение области поиска («Где искать», страна, город) ----
    def _gallery_meta(self):
        """Галерея GeoCLIP — 100 тысяч координат мира. Каждой точке ставим страну и область ближайшего города справочника:
        так же определяется область у гипотез, поэтому фильтр и список гипотез согласованы."""
        if self._gal is not None:
            return self._gal
        gaz = self.gaz
        if gaz is None:
            raise RuntimeError("нет справочника городов")
        gal = self.model.gps_gallery.detach().cpu().numpy().astype(np.float32)          # (N, 2): широта, долгота

        def unit(lat_deg, lon_deg):
            la, lo = np.radians(lat_deg), np.radians(lon_deg)
            return np.stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)], axis=1).astype(np.float32)

        cv = unit(np.degrees(gaz._lat), np.degrees(gaz._lon))
        gv = unit(gal[:, 0], gal[:, 1])
        idx = np.empty(len(gal), dtype=np.int32)
        for s in range(0, len(gal), 600):
            idx[s:s + 600] = np.argmax(gv[s:s + 600] @ cv.T, axis=1)
        iso = np.array([c["iso"] for c in gaz._all])[idx]
        adm = np.array([c.get("admin1", "") for c in gaz._all])[idx]
        self._gal = (gal, iso, adm)
        return self._gal

    @staticmethod
    def _km(lat, lon, lat0, lon0):
        p1, p2 = np.radians(lat), np.radians(lat0)
        a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lon0 - lon) / 2) ** 2
        return 6371 * 2 * np.arcsin(np.sqrt(a))

    def _mask(self, rs, fallback=True):
        gal, iso, adm = self._gallery_meta()
        m = np.ones(len(gal), dtype=bool)
        if rs.get("iso"):
            m &= iso == rs["iso"]
        if rs.get("regions"):
            m &= (iso == (rs.get("iso") or "RU")) & np.isin(adm, list(rs["regions"]))
        for circ in (rs.get("area"), rs.get("city")):
            if circ:
                m &= self._km(gal[:, 0], gal[:, 1], circ["lat"], circ["lon"]) <= circ["km"]
        if fallback and not m.any() and rs.get("center"):
            # область меньше шага сетки галереи: берём ближайшие к её центру точки сетки
            d = self._km(gal[:, 0], gal[:, 1], rs["center"][0], rs["center"][1])
            m[np.argsort(d)[:30]] = True
            log.info("в выбранной области нет точек галереи — беру 30 ближайших к её центру")
        return m

    def _region_cities(self, rs):
        """Города справочника в выбранных областях (и в круге/городе, если они заданы): (N, 2) широта, долгота.
        Нужны, когда сетка галереи GeoCLIP (100 тысяч точек на весь мир) не попала в небольшую область — тогда лучше оценить
        сами города области, чем брать «ближайшие точки сетки» (они уезжают за границу, например в Китай)."""
        gaz = self.gaz
        regions = set(rs.get("regions") or [])
        if gaz is None or not regions:
            return None
        riso = rs.get("iso") or "RU"
        pts = [c for c in gaz._all if c["iso"] == riso and c.get("admin1") in regions]
        for circ in (rs.get("area"), rs.get("city")):
            if circ:
                pts = [c for c in pts if float(self._km(c["lat"], c["lon"], circ["lat"], circ["lon"])) <= circ["km"]]
        if not pts:
            return None
        pts.sort(key=lambda c: -c.get("pop", 0))
        return np.array([[c["lat"], c["lon"]] for c in pts[:600]], dtype=np.float32)

    def _predict_restricted(self, path, k, rs):
        """То же, что model.predict, но вероятности считаются только среди точек выбранной области."""
        import torch
        from PIL import Image

        m = self.model
        mask = self._mask(rs, fallback=False)
        cities = None
        if not mask.any():                              # в галерее нет точек области: оцениваем сами города области
            cities = self._region_cities(rs)
            if cities is not None:
                log.info("в галерее GeoCLIP нет точек выбранной области — оцениваю её города (%d)", len(cities))
            else:
                mask = self._mask(rs)                   # круг меньше шага сетки: ближайшие к центру точки галереи
        with torch.no_grad():
            with Image.open(path) as im:
                image = m.image_encoder.preprocess_image(im.convert("RGB"))
            image = image.to(m.logit_scale.device)
            if cities is not None:
                gal = torch.from_numpy(cities).to(m.logit_scale.device)
                probs = m.forward(image, gal)[0].softmax(dim=-1)
                top = torch.topk(probs, min(int(k), len(cities)))
                return gal.index_select(0, top.indices).cpu(), top.values.cpu()
            n = int(mask.sum())
            if n == 0:
                raise ValueError("в выбранной области нет ни одной точки")
            gal = m.gps_gallery
            logits = m.forward(image, gal)[0]
            tmask = torch.from_numpy(mask).to(logits.device)
            probs = logits.masked_fill(~tmask, float("-inf")).softmax(dim=-1)
            top = torch.topk(probs, min(int(k), n))
            return gal.index_select(0, top.indices).cpu(), top.values.cpu()

    # ---- заглушки для совместимости ----
    def image_embedding(self, path):
        """У GeoCLIP нет публичного метода эмбеддингов."""
        return np.zeros(1, dtype=np.float32)

    def _encode_image(self, path):
        return self.image_embedding(path)

    # ---- основной метод ----
    def predict(self, path, n_countries=None, n_cities=None, top_k=10, weights=None,
                force_iso=None, keep=40, city_filter=None, city_weight=None, restrict=None, **_):
        """Возвращает dict в формате StreetCLIP. Лишние аргументы принимаются и игнорируются,
        чтобы pipeline.py не переделывать."""
        t0 = time.time()
        if not self.loaded:
            self.load()

        k = int(top_k or DEFAULT_TOP_K)
        restrict_note = ""

        def run():
            nonlocal restrict_note
            if restrict:
                try:
                    out = self._predict_restricted(path, k, restrict)
                    restrict_note = restrict.get("label", "")
                    return out
                except RuntimeError as e:
                    if "out of memory" in str(e).lower():
                        raise
                    log.exception("GeoCLIP: ограничение области не применилось")
                    restrict_note = "ограничение не применено (см. логи)"
                except Exception as e:  # noqa: BLE001
                    log.exception("GeoCLIP: ограничение области не применилось")
                    restrict_note = f"ограничение не применено: {str(e)[:80]}"
            return self.model.predict(str(path), top_k=k)

        try:
            gps, probs = run()
        except RuntimeError as e:
            if "out of memory" not in str(e).lower() or self.actual_device == "cpu":
                log.exception("GeoCLIP: ошибка предсказания")
                raise
            import torch                                       # не хватило видеопамяти: переезжаем на CPU и повторяем
            log.warning("GeoCLIP: не хватило видеопамяти — перехожу на CPU")
            torch.cuda.empty_cache()
            self.model.to("cpu")
            self.actual_device = "cpu"
            gps, probs = run()
        except Exception:
            log.exception("GeoCLIP: ошибка предсказания")
            raise

        gps_list = gps.cpu().numpy().tolist() if hasattr(gps, "cpu") else list(gps)
        probs_list = probs.cpu().numpy().tolist() if hasattr(probs, "cpu") else list(probs)

        places = []
        for latlon, p in zip(gps_list, probs_list, strict=False):
            places.append({
                "lat": float(latlon[0]), "lon": float(latlon[1]), "p": float(p),
                "city": "", "country": "", "iso": "", "tz": "", "admin1": "",
                "p_country": 1.0, "p_city": float(p),
                "source": "geoclip",
            })

        if self.gaz is not None:
            from .regions import RU_REGIONS
            for p in places:
                try:
                    near = self.gaz.nearest(p["lat"], p["lon"])
                    p["city"] = near["name"]
                    p["iso"] = near["iso"]
                    p["country"] = self.gaz.countries.get(near["iso"], near["iso"])
                    p["tz"] = near.get("tz", "")
                    p["admin1"] = near.get("admin1", "")
                    p["dist_km"] = near.get("km", 0)
                    # название области: для РФ берём из RU_REGIONS, для остальных — ближайший город
                    if p["iso"] == "RU" and p["admin1"] in RU_REGIONS:
                        p["region"] = RU_REGIONS[p["admin1"]]
                    else:
                        p["region"] = p["city"]  # заглушка: для не-РФ область ≈ город
                except Exception:
                    pass

            # Группируем по областям: суммы вероятностей
            by_region = {}
            for p in places:
                key = (p.get("iso", ""), p.get("region", ""))
                if not key[1]:
                    continue
                d = by_region.setdefault(key, {
                    "iso": p["iso"], "region": p["region"], "p": 0.0,
                    "cities": [], "lat": 0.0, "lon": 0.0,
                })
                d["p"] += p["p"]
                if p["city"] and p["city"] not in d["cities"]:
                    d["cities"].append(p["city"])
                # средневзвешенные координаты области
                d["lat"] += p["lat"] * p["p"]
                d["lon"] += p["lon"] * p["p"]

            regions = []
            for d in by_region.values():
                if d["p"] > 0:
                    d["lat"] /= d["p"]
                    d["lon"] /= d["p"]
                regions.append(d)
            regions.sort(key=lambda r: -r["p"])
            for i, r in enumerate(regions):
                log.info("область %d: %s, %s — %.1f%% (города: %s)",
                         i + 1, r["region"], r["iso"], r["p"] * 100, ", ".join(r["cities"][:3]))
            out_regions = regions
        else:
            out_regions = []

        for i, p in enumerate(places[:5]):
            log.info("гипотеза %d: %.4f, %.4f (%s) — %.1f%%",
                     i + 1, p["lat"], p["lon"], p["city"] or "?", p["p"] * 100)

        return {
            "places": places[:5],
            "candidates": places,
            "regions": out_regions,
            "countries": [],
            "device": self.actual_device,
            "restricted": restrict_note,
            "model": self.model_id,
            "seconds": round(time.time() - t0, 1),
            "weighted": False,
        }