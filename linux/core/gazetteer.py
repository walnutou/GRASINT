"""Офлайн-справочник стран и городов (geonamescache): названия, координаты, часовые пояса."""
import math
import re

import numpy as np

from . import logbus

log = logbus.get("geo")


class Gazetteer:
    def __init__(self):
        import geonamescache

        gc = geonamescache.GeonamesCache()
        countries = gc.get_countries()
        by_iso = {}
        for c in gc.get_cities().values():
            by_iso.setdefault(c["countrycode"], []).append(c)

        # русские названия крупных городов СНГ: по ним в описаниях узнаём «чужой» город (Смоленск, Бийск, …)
        self.cyr_cities = {}
        for c in gc.get_cities().values():
            if c["countrycode"] in ("RU", "UA", "BY", "KZ", "UZ", "KG", "TJ", "AM", "AZ", "GE", "MD") and c["population"] >= 15000:
                for n in c.get("alternatenames") or []:
                    if re.fullmatch(r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё][а-яё]+)?", n) and 4 <= len(n) <= 30:
                        self.cyr_cities.setdefault(n, c["countrycode"])
        self.countries = {}   # iso -> название
        self.languages = {}   # iso -> языки (geonames)
        self.cities = {}      # iso -> список городов по убыванию населения
        for iso, lst in by_iso.items():
            if iso not in countries:
                continue
            lst.sort(key=lambda c: c["population"], reverse=True)
            seen, uniq = set(), []
            for c in lst:  # одинаковые названия внутри страны путают CLIP — оставляем самый большой город
                if c["name"] in seen:
                    continue
                seen.add(c["name"])
                uniq.append({"name": c["name"], "lat": c["latitude"], "lon": c["longitude"],
                             "pop": c["population"], "tz": c["timezone"], "iso": iso,
                             "admin1": str(c.get("admin1code") or "")})
            self.countries[iso] = countries[iso]["name"]
            self.languages[iso] = countries[iso].get("languages", "")
            self.cities[iso] = uniq

        allc = [c for lst in self.cities.values() for c in lst]
        self._lat = np.radians(np.array([c["lat"] for c in allc]))
        self._lon = np.radians(np.array([c["lon"] for c in allc]))
        self._all = allc
        log.info("справочник: %d стран, %d городов", len(self.countries), len(allc))

    def nearest(self, lat: float, lon: float):
        la, lo = math.radians(lat), math.radians(lon)
        a = np.sin((self._lat - la) / 2) ** 2 + np.cos(la) * np.cos(self._lat) * np.sin((self._lon - lo) / 2) ** 2
        i = int(np.argmin(a))
        city = dict(self._all[i])
        city["km"] = round(6371 * 2 * math.asin(math.sqrt(float(a[i]))), 1)
        return city

    def nearest_isos(self, lat: float, lon: float, k: int = 6, within_km: float = 80.0):
        """Страны ближайших городов (у границы ближайший город может быть уже в соседней стране). Первая — самая близкая."""
        la, lo = math.radians(lat), math.radians(lon)
        a = np.sin((self._lat - la) / 2) ** 2 + np.cos(la) * np.cos(self._lat) * np.sin((self._lon - lo) / 2) ** 2
        idx = np.argsort(a)[:k]
        out = []
        for n, i in enumerate(idx):
            km = 6371 * 2 * math.asin(math.sqrt(float(a[i])))
            iso = self._all[int(i)]["iso"]
            if (n == 0 or km <= within_km) and iso not in out:
                out.append(iso)
        return out

    def timezone_at(self, lat: float, lon: float) -> str:
        return self.nearest(lat, lon)["tz"]
