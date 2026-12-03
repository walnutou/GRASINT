"""Страница «Настройки». Все блоки — сворачивающиеся секции."""
import threading

import customtkinter as ctk
from PIL import Image

from core import ai_status, exif, history, i18n, logbus, netcfg, ocr, thermal, updates
from core.legal import show_policy
from core.paths import BASE_DIR, CACHE_DIR, HISTORY_DIR
from . import icons
from . import theme as T
from .manual import EXAMPLES, EXAMPLES_INTRO, EXAMPLES_TIPS, MANUAL
from .theme import C, PAD


TERRAIN_MANUAL = [
    ("Что показывают координаты", [
        "Во всех блоках Terrain координаты в карточке — это предполагаемое место, откуда сделано фото, а не сама гора.",
        "Это гипотеза. Проверьте её кнопками «На карте» и «Street View».",
    ]),
    ("Блок «Горы»: пошагово", [
        "1. Загрузите фото, на котором видны горы на фоне неба (клик по рамке, Ctrl+V или перетащить файл).",
        "2. Укажите, где искать: впишите широту и долготу, либо нажмите «Страна, область, круг на карте…». Если не указать ничего, "
        "программа возьмёт GPS из снимка или прикинет регион по фото, но это догадка.",
        "3. Нажмите «Линия гор на фото…» и «Найти автоматически (ИИ)»: нейросеть отметит верхний край гор зелёными точками. "
        "Лишние уберите правым кликом, пропущенные поставьте обычным кликом. Нажмите «Готово». Можно пропустить этот шаг: "
        "тогда линия будет найдена сама при поиске.",
        "4. Нажмите «Найти по горам». Программа переберёт точки вокруг центра и покажет 3–5 лучших вариантов.",
        "5. В карточке зелёная линия — горы на вашем фото, красная — как они выглядели бы из найденного места. "
        "Чем ближе линии, тем лучше. Совпадение надо смотреть глазами: сверьте очертания вершин и седловин.",
    ]),
    ("Когда результат ничего не доказывает", [
        "Если горы занимают меньше четверти кадра или линия почти ровная, под неё подходят многие места. "
        "Тогда в карточке написано «ничего не доказывает». Лучше всего работают фото, где горы видны на широкой части кадра и "
        "с заметными вершинами.",
        "Чем меньше область поиска, тем надёжнее результат: страна целиком даёт много похожих мест, район или круг 10–30 км — мало.",
    ]),
    ("Блок «Следы самолётов»", [
        "Зачем: если на фото виден белый след самолёта, программа сверяет его с настоящими треками рейсов в этот момент и "
        "ограничивает место съёмки полосой. Нужны фото с следом, время съёмки и CSV с треками (или аккаунт OpenSky).",
        "1. Выберите фото вверху страницы Terrain и нажмите «Найти след на фото». Красная линия — найденный след. "
        "Если не нашёлся или выбран не тот, «Провести линию вручную…»: две точки по краям следа.",
        "2. Впишите, когда снимали: время местное, пояс вида +07:00. Из EXIF они подставляются сами, если там есть. "
        "Азимут камеры (куда смотрели: 0 север, 90 восток, 180 юг, 270 запад) и «Наклон камеры вверх» (0 — по горизонту, "
        "30 — лёгкий подъём, 60 — крутой) впишите по памяти или по компасу. Без азимута программа подбирает его сама, "
        "результат слабее.",
        "3. Центр поиска (вверху страницы): где вы примерно были, город или координаты. Радиус блока: насколько вы в этом уверены; "
        "чем меньше, тем надёжнее.",
        "4. Треки: либо CSV-файл рейсов за этот час (экспорт рейса из Flightradar24, FlightAware или ADS-B Exchange; "
        "нужны колонки время, широта, долгота, высота), либо «OpenSky (аккаунт)»: зарегистрируйтесь на opensky-network.org, "
        "запросите доступ к историческим данным (Trino), впишите логин и пароль в разделе ключей Настроек. "
        "При первом запросе пакет pyopensky поставится сам, и может открыться браузер для входа.",
        "5. Нажмите «Сверить с рейсами». Результат: рейсы, чей путь совпал со следом, ошибка совпадения (чем меньше, тем лучше; "
        "до 1° хорошо) и районы под трассой. Место съёмки определяется как полоса вдоль линии, а не как точка: один след "
        "не говорит, как далеко самолёт. Если на фото виден сам самолёт, отметьте его кнопкой «Отметить самолёт…» и повторите: "
        "точка станет точнее.",
        "Не работает или результат странный: проверьте часовой пояс (самая частая ошибка), азимут и наклон; увеличьте радиус; "
        "убедитесь, что в CSV есть рейсы за нужный час. Для проверки есть папка GRASINT_contrail_tests с тремя тестовыми "
        "фото и CSV (README.txt внутри).",
    ]),
    ("Блок «Спутниковые снимки»", [
        "Нейросеть GeoRSCLIP сравнивает то, что вы ищете (стадион, мост, завод), с клетками спутниковых снимков в радиусе от центра. "
        "Для обычных городских фото он не нужен.",
    ]),
]


SETTINGS_SECTIONS = [
    ("perf", "Производительность", "settings"),
    ("accent", "Цвет интерфейса", "sun"),
    ("search", "Автоматизация поиска", "search"),
    ("download", "Скачать для работы", "cloud"),
    ("api", "Ключи API", "key"),
    ("geoclip", "GeoCLIP: параметры", "analyze"),
    ("exiftool", "ExifTool", "exif"),
    ("text", "Автоматизация: надписи и адрес", "describe"),
    ("privacy", "Данные и приватность", "shield"),
    ("files", "Файлы приложения", "report"),
    ("manual", "Инструкция", "map"),
    ("terrain", "Terrain: как пользоваться", "terrain"),
    ("examples", "Примеры: как отметить тень и солнце", "sun"),
]
SETTINGS_BY_KEY = {key: (title, icon_name) for key, title, icon_name in SETTINGS_SECTIONS}
SECTION_KEY_BY_TITLE = {title: key for key, title, _icon in SETTINGS_SECTIONS}


class SettingsPage(T.Page):
    def __init__(self, master, app):
        super().__init__(master, app)
        cfg = app.cfg
        self._api_fields = {}
        self._model_buttons = {}
        self._section_cards = {}
        self._current_detail = None

        self.home_view = ctk.CTkFrame(self.body, fg_color="transparent")
        self.detail_scroll = ctk.CTkScrollableFrame(
            self, fg_color="transparent",
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["idle"])

        self.detail_bar = ctk.CTkFrame(self, fg_color=C["chrome"], height=52, corner_radius=0)
        self.detail_bar.pack_propagate(False)
        self.detail_back = ctk.CTkButton(
            self.detail_bar, text="←", width=46, height=36, corner_radius=6,
            fg_color="transparent", hover_color=C["surface2"], text_color=C["text"],
            font=T.font(18), command=self._show_home)
        self.detail_back.pack(side="left", padx=(12, 2), pady=8)
        self.detail_title = T.label(self.detail_bar, "", 15, weight="bold")
        self.detail_title.pack(side="left", padx=6)
        self.detail_close = ctk.CTkButton(
            self.detail_bar, text="×", width=42, height=36, corner_radius=6,
            fg_color="transparent", hover_color=C["surface2"], text_color=C["mute"],
            font=T.font(20), command=self._show_home)
        self.detail_close.pack(side="right", padx=10, pady=8)

        b = self.detail_scroll

        # =========================================================
        # 1. ПРОИЗВОДИТЕЛЬНОСТЬ
        # =========================================================
        card, body = self._section(b, "Производительность",
                                   "Защита от перегрева ставит расчёт на паузу при высокой температуре.",
                                   default_open=True)
        self._switch(body, 0, "Пауза при перегреве процессора", "thermal_on", pad=18,
                     on_change=self.app.apply_limits)
        g = ctk.CTkFrame(body, fg_color="transparent")
        g.pack(anchor="w", padx=18, pady=(0, 6))
        self._slider(g, 0, "Порог паузы", "thermal_limit", 60, 100, 5, "{}", row=0)
        self.th_lab = T.muted(body, "", 12, wraplength=780, justify="left")
        self.th_lab.pack(anchor="w", padx=18, pady=(0, 6))
        self._thermal_text()

        # =========================================================
        # 1b. ЦВЕТ ИНТЕРФЕЙСА
        # =========================================================
        card, body = self._section(b, "Цвет интерфейса",
                                   "Акцентная палитра. Меняется после перезапуска GRASINT.",
                                   default_open=True)
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(0, 6))
        for c in range(5):
            row.grid_columnconfigure(c, weight=1, uniform="accent")
        for i, (key, label, color) in enumerate((
                ("olive", "Олива", "#9DB07A"),
                ("steel", "Сталь", "#7FA3B8"),
                ("amber", "Янтарь", "#C9A45C"),
                ("copper", "Медь", "#C08A6A"),
                ("mono", "Графит", "#C9D1D9"))):
            b_ = ctk.CTkButton(row, text=label, command=lambda k=key: self._set_accent(k),
                               width=80, height=36, corner_radius=3,
                               fg_color=C["surface2"], hover_color=C["surface3"],
                               text_color=C["text"], border_width=1, border_color=color,
                               font=T.font(12))
            b_.grid(row=0, column=i, sticky="ew", padx=(0, 8), pady=3)
        self._accent_note = T.muted(body, "", 11, wraplength=760)
        self._accent_note.pack(anchor="w", padx=18, pady=(0, 10))

        # =========================================================
        # 2. АВТОМАТИЗАЦИЯ ПОИСКА (галочки фильтров)
        # =========================================================
        card, body = self._section(b, "Автоматизация поиска",
                                   "Что выполняется автоматически при анализе.",
                                   default_open=True)
        for i, (txt, key, hint) in enumerate((
                ("Искать только в России (приоритет РФ)", "prefer_russia",
                 "Гипотезы за пределами границ РФ отбрасываются. Выключено — показываются все координаты от GeoCLIP."),
                ("Проверять часовой пояс из метаданных", "tz_card",
                 "Если в EXIF есть пояс камеры — города с другим поясом получают меньший вес."),
                ("Проверять рельеф городов (карта высот)", "terrain_check",
                 "Города-кандидаты фильтруются по реальному перепаду высот вокруг них (Open-Meteo)."),
                ("Проверять GPS из метаданных", "gps_check",
                 "Сверяет координаты с поясом, временем спутников, солнцем, следами правки."),
                ("Проверять найденные места солнцем", "scan_on",
                 "SunCalc сравнивает тень на фото с положением солнца в каждом найденном месте."),
                ("Скрывать места, которые не сходятся с солнцем", "hide_bad",
                 "Оставляет в списке только те места, где тень на фото физически возможна."),
                ("Скрывать в «Поиск по фото» не уличные снимки", "ws_street_only",
                 "Комнаты, планировки, значки и рендеры не показываются среди результатов (определяет CLIP по виду снимка)."))):
            self._switch(body, 0, txt, key, row=i, pad=18)
            T.muted(body, "    " + hint, 10, wraplength=780).pack(anchor="w", padx=40, pady=(0, 4))

        # =========================================================
        # 3. СКАЧАТЬ ДЛЯ РАБОТЫ (фото растений)
        # =========================================================
        card, body = self._section(b, "Скачать для работы",
                                   "Скачивается один раз, потом работает без сети.")
        self._ai_card, self._ai_body = card, body

        T.label(body, "Фото растений", 13, weight="bold").pack(anchor="w", padx=18, pady=(4, 2))
        r_pl = ctk.CTkFrame(body, fg_color="transparent")
        r_pl.pack(anchor="w", padx=18, pady=(6, 4))
        self.plant_btn = T.button(r_pl, "Скачать все фото растений", self._download_plants, "primary", width=280)
        self.plant_btn.pack(side="left")
        self.plant_stat = T.muted(r_pl, "", 12)
        self.plant_stat.pack(side="left", padx=12)

        T.label(body, "Модели", 13, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        r_nn = ctk.CTkFrame(body, fg_color="transparent")
        r_nn.pack(fill="x", padx=18, pady=(6, 4))
        for c in range(3):
            r_nn.grid_columnconfigure(c, weight=1, uniform="models")
        self.nn_btns = []
        items = [("Определение координат", "geoclip"), ("Похожие места (поиск)", "megaloc"),
                 ("Спутниковые снимки", "georsclip"), ("Распознавание текста", "easyocr"),
                 ("Растения и объекты", "plants_ai"), ("Горы и вода", "seg"),
                 ("Объекты на фото", "owl"), ("Погода и сезон", "weather"),
                 ("Известные вершины", "peaks")]
        for i, (txt, which) in enumerate(items):
            b_ = T.button(r_nn, txt, lambda k=which: self._download_model(k), "ghost", width=100)
            b_.grid(row=i // 3, column=i % 3, sticky="ew", padx=(0, 8), pady=3)
            self.nn_btns.append(b_)
            self._model_buttons[which] = b_
        self.nn_prog = T.progress(body, 420)
        self.nn_prog.set(0)
        self.nn_stat = T.muted(body, "", 12, wraplength=780)
        self.nn_stat.pack(anchor="w", padx=18, pady=(2, 8))
        r_nn4 = ctk.CTkFrame(body, fg_color="transparent")
        r_nn4.pack(anchor="w", padx=18, pady=(0, 6))
        self.dl_all_btn = T.button(r_nn4, "Проверить и скачать все модели", self._download_all,
                                   "primary", width=260)
        self.dl_all_btn.pack(side="left")
        T.muted(r_nn4, "скачает только недостающее", 11).pack(side="left", padx=12)

        T.label(body, "Обновление приложения", 13, weight="bold").pack(anchor="w", padx=18, pady=(14, 2))
        r_upd = ctk.CTkFrame(body, fg_color="transparent")
        r_upd.pack(anchor="w", padx=18, pady=(6, 4))
        self.upd_btn = T.button(r_upd, "Проверить обновление", self._check_update,
                                "ghost", width=220)
        self.upd_btn.pack(side="left")
        self.upd_install = T.button(r_upd, "Обновиться", self._install_update,
                                    "primary", width=200)
        self.upd_restart = T.button(r_upd, "Перезапустить", self._restart_app,
                                    "primary", width=150)
        self.upd_rollback = T.button(r_upd, "Откатиться", self._rollback,
                                     "ghost", width=120)
        self.upd_stat = T.muted(body, "", 12, wraplength=780)
        self.upd_stat.pack(anchor="w", padx=18, pady=(0, 8))
        self._install_btn = self.upd_install
        feed_col = ctk.CTkFrame(body, fg_color="transparent")
        feed_col.pack(anchor="w", padx=18, pady=(0, 8))
        T.muted(feed_col, "Репозиторий GitHub (владелец/название)", 10).pack(anchor="w")
        self.upd_repo_var = ctk.StringVar(value=cfg.get("update_repo", ""))
        self.upd_repo_var.trace_add("write", lambda *_: self._set("update_repo", self.upd_repo_var.get().strip()))
        T.entry(feed_col, 620, textvariable=self.upd_repo_var).pack(anchor="w")
        self._switch(body, 0, "Проверять обновления автоматически", "check_updates", pad=18)

        # =========================================================
        # 4. КЛЮЧИ API
        # =========================================================
        card, body = self._section(b, "Ключи API",
                                   "Все ключи бесплатные. Без них часть функций просто не запускается — "
                                   "остальное работает.")
        self._api_card, self._api_body = card, body
        g3 = ctk.CTkFrame(body, fg_color="transparent")
        g3.pack(fill="x", padx=18)

        def key_field(row, label, key_name, var_name, note=""):
            col = ctk.CTkFrame(g3, fg_color="transparent")
            col.grid(row=row, column=0, sticky="w", pady=(6, 0))
            lab = T.muted(col, label, 11)
            lab.pack(anchor="w")
            var = ctk.StringVar(value=cfg.get(key_name, ""))
            var.trace_add("write", lambda *_: self._set(key_name, var.get().strip()))
            ent = T.entry(col, 500, textvariable=var, show="•")
            ent.pack(anchor="w")
            if note:
                T.muted(col, note, 10, wraplength=760).pack(anchor="w", pady=(2, 0))
            setattr(self, var_name, var)
            self._api_fields[key_name] = (lab, ent)

        key_field(0, "Токен Mapillary (mapillary.com/dashboard/developers)", "mapillary_token", "mtoken",
                  "Для сравнения фото со снимками улиц Mapillary.")
        key_field(1, "Ключ Windy Webcams (api.windy.com/keys)", "windy_key", "wkey",
                  "Для каталога публичных камер на «Street».")
        key_field(2, "Ключ PlantNet (my.plantnet.org)", "plantnet_key", "pnkey",
                  "Для определения растений по фото на вкладке «Plants».")
        key_field(4, "Ключ OCR.space (ocr.space/ocrapi/freekey)", "ocr_space_key", "ocrkey",
                  "Для быстрого онлайн-распознавания надписей (25 000 запросов в месяц бесплатно). Без ключа надписи "
                  "читает EasyOCR на этом компьютере.")
        key_field(5, "OpenSky: логин (opensky-network.org, бесплатная регистрация)", "opensky_user", "osuser",
                  "Для архива рейсов в блоке «Следы самолётов» на вкладке Terrain. Доступ к архиву (Trino) запрашивается "
                  "в аккаунте OpenSky, обычно для исследований одобряют бесплатно. Без аккаунта работает CSV.")
        key_field(6, "OpenSky: пароль", "opensky_pass", "ospass", "Хранится только в файле настроек на этом компьютере.")
        key_field(3, "Overpass API (адрес сервера)", "overpass_url", "op",
                  "Публичный Overpass часто перегружен. Зеркало: "
                  "https://overpass.kumi.systems/api/interpreter")
        key_field(7, "AISStream: API-ключ (aisstream.io)", "aisstream_key", "aisstreamkey", "")

        # =========================================================
        # 5. GEOCLIP: ПАРАМЕТРЫ
        # =========================================================
        card, body = self._section(b, "GeoCLIP: параметры",
                                   "Настройки нейросети для определения координат. Если не уверен — не меняй.")
        g = ctk.CTkFrame(body, fg_color="transparent")
        g.pack(fill="x", padx=18)
        col = ctk.CTkFrame(g, fg_color="transparent")
        col.grid(row=0, column=0, sticky="w", padx=(0, 24), pady=4)
        T.muted(col, "Устройство", 11).pack(anchor="w")
        self.dev = ctk.StringVar(value=cfg.get("device", "cpu"))
        T.option_menu(col, ["cpu", "cuda"], self.dev, lambda v: self._set("device", v), 130).pack(anchor="w")
        col = ctk.CTkFrame(g, fg_color="transparent")
        col.grid(row=0, column=1, sticky="w", pady=4)
        T.muted(col, "Гипотез на анализ (top_k)", 11).pack(anchor="w")
        self.topk = ctk.StringVar(value=str(cfg.get("clip_top_k", 10)))
        T.option_menu(col, ["3", "5", "10", "15", "20"], self.topk,
                      lambda v: self._set("clip_top_k", int(v)), 130).pack(anchor="w")
        self._slider(g, 0, "Потоков процессора", "threads", 1, 16, 1, "{}")
        col = ctk.CTkFrame(g, fg_color="transparent")
        col.grid(row=2, column=0, sticky="w", padx=(0, 24), pady=(10, 4))
        T.muted(col, "Нейросеть сравнения фото", 11).pack(anchor="w")
        names = {"auto": "Авто (MegaLoc, иначе GeoCLIP)", "megaloc": "MegaLoc", "geoclip": "GeoCLIP"}
        self.match_model = ctk.StringVar(value=names.get(cfg.get("match_model", "auto"), names["auto"]))
        T.option_menu(col, list(names.values()), self.match_model,
                      lambda v: self._set("match_model", {n: k for k, n in names.items()}[v]), 260).pack(anchor="w")
        self._slider(g, 1, "Порог «место похожее» (MegaLoc), %", "match_place", 5, 60, 1, "{}", row=2)

        # =========================================================
        # 6. EXIFTOOL
        # =========================================================
        card, body = self._section(b, "ExifTool",
                                   "Положите exiftool.exe в tools/ или укажите путь.")
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(fill="x", padx=18, pady=(0, 4))
        self.exe = ctk.StringVar(value=cfg.get("exiftool_path", ""))
        self.exe.trace_add("write", lambda *_: self._set("exiftool_path", self.exe.get()))
        T.entry(r, 460, textvariable=self.exe, placeholder_text="авто: tools/ или PATH").pack(side="left")
        T.button(r, "Проверить", self._check_exe, width=100).pack(side="left", padx=8)
        self.exe_status = T.muted(body, "", 12, wraplength=780)
        self.exe_status.pack(anchor="w", padx=18, pady=(4, 6))

        # =========================================================
        # 7. АВТОМАТИЗАЦИЯ: НАДПИСИ И АДРЕС
        # =========================================================
        card, body = self._section(b, "Автоматизация: надписи и адрес",
                                   "Распознавание надписей на фото, поиск их в OSM, определение адреса точки.")
        sw = ctk.CTkFrame(body, fg_color="transparent")
        sw.pack(fill="x", padx=18)
        self._switch(sw, 0, "Запускать анализ сразу после загрузки фото (иначе — по кнопке «Искать»)", "auto_start", row=3)
        self._switch(sw, 0, "Читать надписи на фото (OCR)", "ocr_enabled")
        self._switch(sw, 1, "Искать надписи в OSM автоматически", "auto_overpass")
        self._switch(sw, 2, "Определять адрес точки (Nominatim)", "reverse_geocode")
        self._switch(sw, 0, "Камеры: искать ещё и снимки мест в Wikimedia Commons", "cam_commons", row=1)
        g5 = ctk.CTkFrame(body, fg_color="transparent")
        g5.pack(fill="x", padx=18, pady=(8, 0))
        col = ctk.CTkFrame(g5, fg_color="transparent")
        col.grid(row=0, column=0, sticky="w")
        T.muted(col, "Движок OCR (читает все языки)", 11).pack(anchor="w")
        self._ocr_modes = {"Авто": "auto", "Онлайн (OCR.space)": "online", "Офлайн (EasyOCR)": "easyocr",
                           "Tesseract": "tesseract"}
        cur = next((k for k, v in self._ocr_modes.items() if v == cfg.get("ocr_backend", "auto")), "Авто")
        self.obk = ctk.StringVar(value=cur)
        T.option_menu(col, list(self._ocr_modes), self.obk,
                      lambda v: self._set("ocr_backend", self._ocr_modes.get(v, "auto")), 220).pack(anchor="w")
        self._switch(body, 0, "EasyOCR считает на видеокарте (если она есть; не хватит памяти — перейдёт на процессор)",
                     "ocr_gpu", pad=18)
        self.ocr_status = T.muted(body, "", 12, wraplength=780)
        self.ocr_status.pack(anchor="w", padx=18, pady=(6, 6))
        have = ocr.available_backends()
        self.ocr_status.configure(
            text=("Доступные движки OCR: " + ", ".join(have)) if have else
            "Движков OCR нет: укажите ключ OCR.space или установите EasyOCR (pip install easyocr в окружении .venv) или Tesseract.",
            text_color=C["mute"] if have else C["warn"])

        # =========================================================
        # 8. ДАННЫЕ И ПРИВАТНОСТЬ
        # =========================================================
        card, body = self._section(b, "Данные и приватность",
                                   "Отключает запись новых данных. Старые удаляются кнопками ниже.")
        self._switch(body, 0, "Сохранять историю анализов", "keep_history", pad=18,
                     on_change=self._privacy_changed)
        self._switch(body, 0, "Шифровать историю (AES-GCM): EXIF и координаты на диске не открытым текстом",
                     "encrypt_history", pad=18, on_change=self._privacy_changed)
        T.button(body, "Зашифровать старые записи сейчас", self._encrypt_history, "ghost",
                 width=280).pack(anchor="w", padx=18, pady=(4, 2))
        self._switch(body, 0, "Вести логи", "keep_logs", pad=18, on_change=self._privacy_changed)
        rret = ctk.CTkFrame(body, fg_color="transparent")
        rret.pack(anchor="w", padx=18, pady=(2, 6))
        T.muted(rret, "Самоочищение истории и логов:", 11).pack(side="left")
        self.retention_menu = T.option_menu(
            rret, ["1 день", "Неделя", "Месяц", "Не самоочищать"], None, width=190,
            command=self._set_retention)
        self.retention_menu.pack(side="left", padx=8)
        cur = int(self.app.cfg.get("retention_days") or 0)
        self.retention_menu.set({1: "1 день", 7: "Неделя", 30: "Месяц", 0: "Не самоочищать"}.get(cur, "Не самоочищать"))
        self._switch(body, 0, "Очищать всё при замене фото (результаты, поля, карта, логи; история не трогается)",
                     "clear_on_new", pad=18)
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(anchor="w", padx=18, pady=(8, 6))
        T.button(r, "Очистить историю сейчас", self.app.clear_history_now, "danger",
                 width=210).pack(side="left", padx=(0, 8))
        T.button(r, "Очистить логи сейчас", self.app.clear_logs_now, "quiet", width=190).pack(side="left")
        r2 = ctk.CTkFrame(body, fg_color="transparent")
        r2.pack(anchor="w", padx=18, pady=(0, 14))
        T.button(r2, "Очистить временные файлы", self.app.clear_temp_now, "ghost",
                 width=280).pack(side="left", padx=(0, 8))
        T.muted(r2, "Буфер, превью, кэш Python. История и логи не трогаются.", 11,
                wraplength=460, justify="left").pack(side="left")
        r3 = ctk.CTkFrame(body, fg_color="transparent")
        r3.pack(anchor="w", padx=18, pady=(8, 14))
        T.button(r3, "Политика конфиденциальности", lambda: show_policy(self, self.app.cfg.get("lang", "ru")),
                 "ghost", width=250).pack(anchor="w")
        T.muted(r3, "Фото, EXIF и сетевые запросы", 11,
                wraplength=520, justify="left").pack(anchor="w", pady=(4, 0))

        # =========================================================
        # 9. ФАЙЛЫ ПРИЛОЖЕНИЯ
        # =========================================================
        card, body = self._section(b, "Файлы приложения",
                                   "Где что лежит: история, кэш, папка модели, отчёты.")
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(anchor="w", padx=18, pady=(0, 6))
        T.button(r, "Папка программы", lambda: T.open_path(BASE_DIR), width=170).pack(side="left", padx=(0, 8))
        T.button(r, "История анализов", lambda: T.open_path(HISTORY_DIR), width=180).pack(side="left", padx=(0, 8))
        T.button(r, "Кэш", lambda: T.open_path(CACHE_DIR), "quiet", width=130).pack(side="left")

        # =========================================================
        # 10. ИНСТРУКЦИЯ
        # =========================================================
        card, body = self._section(b, "Инструкция",
                                   "Что делать на каждом шаге, как читать результаты и что делать, если что-то не работает.")
        self.c_manual = card
        for head, paras in MANUAL:
            T.label(body, head, 13, C["accent"], weight="bold").pack(anchor="w", padx=18, pady=(8, 2))
            for p in paras:
                T.muted(body, p, 12, wraplength=724, justify="left").pack(anchor="w", padx=18, pady=2)

        # =========================================================
        # TERRAIN: КАК ПОЛЬЗОВАТЬСЯ
        # =========================================================
        card, body = self._section(b, "Terrain: как пользоваться",
                                   "Вкладка Terrain ищет, откуда сделано фото, по рельефу и спутниковым снимкам.")
        for head, paras in TERRAIN_MANUAL:
            T.label(body, head, 13, C["accent"], weight="bold").pack(anchor="w", padx=18, pady=(8, 2))
            for p in paras:
                T.muted(body, p, 12, wraplength=724, justify="left").pack(anchor="w", padx=18, pady=2)

        # =========================================================
        # 11. ПРИМЕРЫ РАЗМЕТКИ
        # =========================================================
        card, body = self._section(b, "Примеры: как отметить тень и солнце",
                                   "Три картинки с разным светом и ракурсом, на которых уже стоят нужные точки.")
        self.c_examples = card
        self.ex_body = body
        self._ex_imgs = {}
        T.muted(body, EXAMPLES_INTRO, 12, wraplength=704, justify="left").pack(anchor="w", padx=18, pady=(0, 10))
        self.ex_tabs = T.segmented(
            body, values=[e["tab"] for e in EXAMPLES], command=self._show_example, fg_color=C["card2"],
            selected_color=C["accent"], selected_hover_color=C["accent_h"], unselected_color=C["card2"],
            unselected_hover_color=C["line"], text_color=C["text"], font=T.font(12))
        self.ex_tabs.pack(anchor="w", padx=18, pady=(0, 10))
        self.ex_img = ctk.CTkLabel(body, text="", fg_color="transparent")
        self.ex_img.pack(anchor="w", padx=18)
        self.ex_title = T.label(body, "", 14, weight="bold", wraplength=704)
        self.ex_title.pack(anchor="w", padx=18, pady=(10, 4))
        self.ex_steps = T.muted(body, "", 12, wraplength=704, justify="left")
        self.ex_steps.pack(anchor="w", padx=18)
        T.muted(body, EXAMPLES_TIPS, 12, wraplength=704, justify="left").pack(anchor="w", padx=18, pady=(10, 0))

        self._build_home()
        self.home_view.pack(fill="both", expand=True)
        self.after(100, self.render)

    # =========================================================
    # ХЕЛПЕР: сворачивающаяся секция
    # =========================================================
    
    SECTION_GROUPS = [
        ("ОСНОВНОЕ", ["perf", "accent"]),
        ("ПОИСК И МОДЕЛИ", ["search", "download", "api", "geoclip", "exiftool", "text"]),
        ("ДАННЫЕ", ["privacy", "files"]),
        ("СПРАВКА", ["manual", "terrain", "examples"]),
    ]

    def _row_value(self, key):
        c = self.app.cfg
        if key == "perf":
            return f"порог {c.get('thermal_limit', 90)}°" + ("" if c.get("thermal_on", True) else ", пауза выкл")
        if key == "accent":
            return {"olive": "Олива", "steel": "Сталь", "amber": "Янтарь",
                    "copper": "Медь", "mono": "Графит"}.get(c.get("accent"), "Олива")
        if key == "search":
            keys = ("prefer_russia", "tz_card", "terrain_check", "gps_check", "scan_on", "hide_bad", "ws_street_only")
            return f"{sum(1 for k in keys if c.get(k, True))} из {len(keys)}"
        if key == "api":
            keys = ("mapillary_token", "windy_key", "plantnet_key", "ocr_space_key",
                    "opensky_user", "aisstream_key")
            return f"{sum(1 for k in keys if str(c.get(k) or '').strip())} из {len(keys)}"
        if key == "geoclip":
            return str(c.get("device") or "cpu")
        if key == "privacy":
            return "история вкл" if c.get("keep_history", True) else "история выкл"
        return ""

    def _build_home(self):
        for w in self.home_view.winfo_children():
            w.destroy()
        T.title(self.home_view, "Настройки")
        # language selector (applies after restart)
        lang_card = T.card(self.home_view)
        lang_card.pack(fill="x", padx=(PAD, max(4, PAD - 14)), pady=(0, 10))
        lrow = ctk.CTkFrame(lang_card, fg_color="transparent", height=52, corner_radius=0)
        lrow.pack(fill="x")
        lrow.pack_propagate(False)
        T.label(lrow, "Язык", 13).pack(side="left", padx=(16, 12))
        cur_lang = str(self.app.cfg.get("lang", "en")).lower()
        lang_var = ctk.StringVar(value="English" if cur_lang.startswith("en") else "Русский")

        def _set_lang(value):
            lang = "en" if str(value).lower().startswith("engl") else "ru"
            if lang == str(self.app.cfg.get("lang", "en")).lower():
                return
            self.app.cfg["lang"] = lang
            self.app.save_cfg()
            i18n.set_lang(lang)
            msg = ("Restart GRASINT to apply the language." if lang == "en"
                   else "Перезапустите GRASINT, чтобы применить язык.")
            self.app.toast(msg, 4000)

        menu = ctk.CTkOptionMenu(lrow, values=["English", "Русский"], variable=lang_var,
                                 width=150, height=32, command=_set_lang, font=T.font(12))
        menu.pack(side="right", padx=(8, 12), pady=10)
        for group, keys in self.SECTION_GROUPS:
            T.dim(self.home_view, group, 8, mono=True).pack(anchor="w", padx=(PAD + 4, 0), pady=(8, 3))
            card = T.card(self.home_view)
            card.pack(fill="x", padx=(PAD, max(4, PAD - 14)), pady=(0, 10))
            rows = [k for k in keys if k in self._section_cards]
            for i, key in enumerate(rows):
                title, icon_name = SETTINGS_BY_KEY[key]
                row = ctk.CTkFrame(card, fg_color="transparent", height=52, corner_radius=0)
                row.pack(fill="x")
                row.pack_propagate(False)
                img = icons.icon(icon_name, 18, C["mute"])
                if img:
                    ctk.CTkLabel(row, text="", image=img, width=24).pack(side="left", padx=(16, 12))
                else:
                    ctk.CTkFrame(row, width=24, fg_color="transparent").pack(side="left", padx=(16, 12))
                lbl = T.label(row, title, 13)
                lbl.pack(side="left")
                value = T.label(row, self._row_value(key), 11, C["mute"])
                value.pack(side="right", padx=(8, 10))
                chevron = T.label(row, "›", 18, C["mute"], width=18)
                chevron.pack(side="right", padx=(0, 12))
                for w in (row, lbl, value, chevron):
                    w.configure(cursor="hand2")
                    w.bind("<Button-1>", lambda _e, k=key: self._open_detail(k))
                    w.bind("<Enter>", lambda _e, r=row: r.configure(fg_color=C["surface2"]))
                    w.bind("<Leave>", lambda _e, r=row: r.configure(fg_color="transparent"))
                if i < len(rows) - 1:
                    ctk.CTkFrame(card, height=1, fg_color=C["line_soft"]).pack(fill="x", padx=16)

    def _open_detail(self, key):
        meta = SETTINGS_BY_KEY.get(key)
        card = self._section_cards.get(key)
        if not meta or card is None:
            return
        self._current_detail = key
        self.detail_title.configure(text=meta[0])
        self.sf.pack_forget()
        self.detail_bar.pack(side="top", fill="x")
        self.detail_scroll.pack(fill="both", expand=True)
        for _k, c in self._section_cards.items():
            c.pack_forget()
            try:
                c._head.pack(fill="x", padx=18, pady=(8, 4))
            except Exception:  # noqa: BLE001
                pass
        card.pack(fill="x", padx=(PAD, max(4, PAD - 14)), pady=(14, 12))
        try:
            card._head.pack_forget()
        except Exception:  # noqa: BLE001
            pass
        if not card._body.winfo_manager():
            card._body.pack(fill="x", pady=(0, 14))
        self._scroll_top()
        self.after(60, self._refresh_detail_scroll)

    def _refresh_detail_scroll(self):
        self._scroll_top()
        try:
            dc = self.detail_scroll
            dc._parent_canvas.update_idletasks()
            box = dc._parent_canvas.bbox("all")
            if box:
                dc._parent_canvas.configure(scrollregion=box)
        except Exception:  # noqa: BLE001
            pass

    def _show_home(self):
        self._current_detail = None
        self.detail_bar.pack_forget()
        self.detail_scroll.pack_forget()
        self._build_home()
        self.home_view.pack(fill="both", expand=True)
        self.sf.pack(fill="both", expand=True)
        self._scroll_top()
        self.after(60, self._scroll_top)

    def _scroll_top(self):
        try:
            w = self.detail_scroll if self._current_detail else self.sf
            w._parent_canvas.yview_moveto(0)
        except Exception:  # noqa: BLE001
            pass

    def _section(self, parent, title, sub="", default_open=False):
        card = T.card(parent)
        card.pack(fill="x", padx=PAD, pady=(0, 12))

        head = ctk.CTkFrame(card, fg_color="transparent", height=40)
        head.pack(fill="x", padx=18, pady=(8, 4))
        head.pack_propagate(False)
        head.grid_columnconfigure(0, weight=1)

        lbl = T.label(head, title, 14, weight="bold")
        lbl.grid(row=0, column=0, sticky="w")
        arrow = T.label(head, "▲" if default_open else "▼", 12, C["mute"], width=22)
        arrow.grid(row=0, column=1, sticky="e")

        body = ctk.CTkFrame(card, fg_color="transparent")
        if sub:
            T.muted(body, sub, 12, wraplength=780, justify="left").pack(anchor="w", padx=18, pady=(0, 10))

        def toggle(*_):
            if body.winfo_manager():
                body.pack_forget()
                arrow.configure(text="▼")
            else:
                body.pack(fill="x", pady=(0, 14))
                arrow.configure(text="▲")

        card._toggle = toggle
        card._body = body
        card._head = head
        for w in (head, lbl, arrow):
            w.bind("<Button-1>", toggle)
            try:
                w.configure(cursor="hand2")
            except Exception:  # noqa: BLE001
                pass

        if default_open:
            body.pack(fill="x", pady=(0, 14))
        key = SECTION_KEY_BY_TITLE.get(title)
        if key and hasattr(self, "_section_cards"):
            self._section_cards[key] = card
        return card, body

    # =========================================================
    # УТИЛИТЫ
    # =========================================================
    def _scroll_to(self, widget):
        try:
            self.update_idletasks()
            canvas = getattr(self.sf, "_parent_canvas", None)
            if canvas is None:
                return
            bbox = canvas.bbox("all")
            total = (bbox[3] - bbox[1]) if bbox else self.sf.winfo_height()
            y = max(0, widget.winfo_y() - 16)
            canvas.yview_moveto(min(1.0, y / max(1, total)))
        except Exception:  # noqa: BLE001
            pass

    def _set(self, key, value):
        self.app.cfg[key] = value
        self.app.save_cfg()
        if key.startswith("thermal") or key.startswith("ocr"):
            self.app.apply_limits()
        if key in ("tol_el", "tol_az"):
            self.app.pages["sun"].v["tel" if key == "tol_el" else "taz"].set(str(value))

    def _thermal_text(self):
        v, unit = thermal.reading()
        if v is None:
            txt = "Датчик температуры не найден — пауза работать не будет (pip install psutil)."
        elif unit == "°C":
            txt = f"Датчик температуры: сейчас {v:.0f} °C. Порог — в градусах."
        else:
            txt = (f"Датчика нет, ориентируюсь на загрузку ЦП: сейчас {v:.0f} %. Порог — в процентах.")
        self.th_lab.configure(text=txt + " Выше порога расчёт ждёт, пока не остынет на 5 единиц.")

    def _show_example(self, tab):
        ex = next((e for e in EXAMPLES if e["tab"] == tab), EXAMPLES[0])
        path = BASE_DIR / "assets" / "examples" / ex["file"]
        img = self._ex_imgs.get(ex["file"])
        if img is None and path.exists():
            try:
                with Image.open(path) as im:
                    im = im.convert("RGB")
                    w = 700
                    img = ctk.CTkImage(light_image=im, dark_image=im, size=(w, round(w * im.height / im.width)))
                self._ex_imgs[ex["file"]] = img
            except Exception:  # noqa: BLE001
                img = None
        if img is not None:
            self.ex_img.configure(image=img, text="")
        else:
            self.ex_img.configure(image=None, text=f"Картинка не найдена: assets/examples/{ex['file']}",
                                  text_color=C["warn"])
        self.ex_title.configure(text=ex["title"])
        self.ex_steps.configure(text="\n\n".join(f"•  {t}" for t in ex["steps"]))

    def open_examples(self):
        t = getattr(self.c_examples, "_toggle", None)
        if t and not self.ex_body.winfo_manager():
            t()

        def scroll():
            try:
                self.update_idletasks()
                self.sf._parent_canvas.yview_moveto(
                    max(0.0, (self.c_examples.winfo_y() - 10) / max(1, self.sf.winfo_height())))
            except Exception:  # noqa: BLE001
                pass
        self.after(120, scroll)


    def _set_retention(self, value):
        days = {"1 день": 1, "Неделя": 7, "Месяц": 30, "Не самоочищать": 0}.get(value, 0)
        self.app.cfg["retention_days"] = days
        self.app.save_cfg()
        try:
            n = history.prune(days)
            m = logbus.prune(days)
        except Exception as e:  # noqa: BLE001
            return self.app.toast(f"Не удалось очистить: {e}", 4000)
        if days:
            self.app.toast(f"Удалено: история {n}, строк логов {m}. Дальше — автоматически", 4200)
        else:
            self.app.toast("Самоочищение выключено", 3000)

    def _privacy_changed(self):
        self.app.apply_privacy()
        c = self.app.cfg
        if not c.get("keep_history", True) or not c.get("keep_logs", True):
            self.app.toast("Новые записи не пишутся. Старые остались — их можно удалить кнопками ниже", 4200)

    def _encrypt_history(self):
        self._set("encrypt_history", True)
        try:
            self._sw_encrypt_history.set(True)
        except Exception:  # noqa: BLE001
            pass
        self.app.apply_privacy()
        try:
            n = history.encrypt_all()
        except Exception as e:  # noqa: BLE001
            return self.app.toast(f"Не удалось зашифровать: {e}")
        self.app.toast(f"Зашифровано записей: {n}; новые тоже будут шифроваться" if n
                       else "Незашифрованных записей нет; новые будут шифроваться")

    _API_KEYS = {
        "Mapillary": "mapillary_token", "Windy": "windy_key",
        "PlantNet": "plantnet_key", "OCR.space": "ocr_space_key",
        "OpenSky": "opensky_user", "AISStream": "aisstream_key",
    }
    _MODEL_KEYS = {
        "GeoCLIP": "geoclip", "MegaLoc": "megaloc", "GeoRSCLIP": "georsclip",
        "EasyOCR": "easyocr", "Grounding DINO + SAM 2": "plants_ai",
        "SegFormer": "seg", "OWL-ViT": "owl",
        "CLIP + SigLIP2 (погода)": "weather", "CLIP (вершины)": "peaks",
    }

    @staticmethod
    def _mix(a, b, k):
        def rgb(h):
            return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
        ca, cb = rgb(a), rgb(b)
        return "#%02x%02x%02x" % tuple(int(ca[i] + (cb[i] - ca[i]) * k) for i in range(3))

    def flash_missing(self, kind, names):
        """Плавно мигнуть недостающими полями API или кнопками ИИ (3.6 с)."""
        targets = []
        if kind == "api":
            try:
                if not self._api_body.winfo_manager():
                    self._api_card._toggle()
            except Exception:  # noqa: BLE001
                pass
            targets.append((lambda c: self._api_card.configure(border_color=c), C["line"], C["bad"]))
            for name in names:
                pair = self._api_fields.get(self._API_KEYS.get(name, ""))
                if not pair:
                    continue
                lab, ent = pair
                targets.append((lambda c, w=ent: w.configure(border_color=c), C["line"], C["bad"]))
                targets.append((lambda c, w=lab: w.configure(text_color=c), C["mute"], C["bad"]))
        else:
            try:
                if not self._ai_body.winfo_manager():
                    self._ai_card._toggle()
            except Exception:  # noqa: BLE001
                pass
            targets.append((lambda c: self._ai_card.configure(border_color=c), C["line"], C["bad"]))
            for name in names:
                btn = self._model_buttons.get(self._MODEL_KEYS.get(name, ""))
                if btn:
                    targets.append((lambda c, w=btn: w.configure(border_color=c),
                                    C["line"], C["bad"]))
                    targets.append((lambda c, w=btn: w.configure(text_color=c),
                                    C["text"], C["bad"]))
        if not targets:
            return
        target_card = self._api_card if kind == "api" else self._ai_card
        self.after(60, lambda: self._scroll_to(target_card))
        import math
        import time as _time
        start = _time.time()
        duration = 3.6

        def tick():
            t = (_time.time() - start) / duration
            if t >= 1:
                for setter, base, _peak in targets:
                    try:
                        setter(base)
                    except Exception:  # noqa: BLE001
                        pass
                return
            k = 0.5 - 0.5 * math.cos(t * math.pi * 2 * 3)
            for setter, base, peak in targets:
                try:
                    setter(self._mix(base, peak, k))
                except Exception:  # noqa: BLE001
                    pass
            self.after(70, tick)

        tick()

    def _set_accent(self, name):
        labels = {"olive": "Олива", "steel": "Сталь", "amber": "Янтарь",
                  "copper": "Медь", "mono": "Графит"}
        self._set("accent", name)
        T.apply_accent(name)
        try:
            self._accent_note.configure(
                text=f"Сохранено: {labels.get(name, name)}. Перезапустите GRASINT, чтобы применить ко всем экранам.",
                text_color=C["ok"])
        except Exception:  # noqa: BLE001
            pass
        self.app.toast("Цвет сохранён — перезапустите GRASINT", 4000)

    def render(self):
        if hasattr(self, "upd_stat"):
            self.refresh_update_ui()

    def _switch(self, parent, idx, text, key, row=0, pad=0, on_change=None):
        v = ctk.BooleanVar(value=bool(self.app.cfg.get(key, True)))

        def changed():
            self._set(key, bool(v.get()))
            if on_change:
                on_change()

        sw = T.switch(parent, text, v, changed)
        if pad:
            sw.grid_forget()
            sw.pack(anchor="w", padx=pad, pady=3)
        else:
            sw.grid(row=row, column=idx, sticky="w", padx=(0, 24), pady=2)
        setattr(self, "_sw_" + key, v)

    def _check_exe(self):
        exe = exif.find_exiftool(self.exe.get().strip())
        if not exe:
            self.exe_status.configure(text="ExifTool не найден. Положи exiftool.exe в папку tools.",
                                      text_color=C["warn"])
            return
        v = exif.exiftool_version(exe)
        self.exe_status.configure(text=f"Найден: {exe}  ·  версия {v or '?'}", text_color=C["ok"] if v else C["warn"])
        self.app.refresh_exif_status()
        self.render()

    # =========================================================
    # СКАЧИВАНИЕ НЕЙРОСЕТЕЙ
    # =========================================================
    def _dl_set(self, msg, frac=None):
        if frac is not None:
            if not self.nn_prog.winfo_manager():
                self.nn_prog.pack(anchor="w", padx=18, pady=(2, 0), before=self.nn_stat)
            self.nn_prog.set(max(0.0, min(1.0, frac)))
        self.nn_stat.configure(text=msg, text_color=C["mute"])

    def _dl_done(self, msg, ok):
        self.nn_prog.pack_forget()
        for b_ in self.nn_btns:
            b_.configure(state="normal")
        self.nn_stat.configure(text=msg, text_color=C["ok"] if ok else C["warn"])
        self.app.update_model_status()
        self.app.refresh_side_status()
        self.app.toast(msg, 5000)

    def _preload(self, which, say):
        """Скачать/загрузить одну нейросеть. Возвращает (ok, сообщение)."""
        app, cfg = self.app, self.app.cfg
        names = {"geoclip": "GeoCLIP", "megaloc": "MegaLoc", "georsclip": "GeoRSCLIP",
                 "easyocr": "EasyOCR", "plants_ai": "Grounding DINO + SAM 2",
                 "plants": "Grounding DINO + SAM 2", "seg": "SegFormer", "peaks": "CLIP",
                 "owl": "OWL-ViT", "weather": "CLIP + SigLIP2"}
        try:
            if which == "geoclip":
                loc = app.get_locator()
                if not loc.loaded:
                    loc.load()
                return True, f"GeoCLIP готов ({loc.actual_device})"
            if which == "megaloc":
                from core import matcher
                ok = bool(matcher.load(cfg.get("device", "cpu"), cfg.get("threads", 0),
                                       netcfg.model_dir(cfg), say))
                return ok, "MegaLoc готов" if ok else "MegaLoc не загрузился: " + (matcher.last_error() or "см. логи")
            if which == "georsclip":
                from core import satscan
                ok = bool(satscan.load(cfg.get("device", "cpu"), cfg.get("threads", 0),
                                       netcfg.model_dir(cfg), say))
                return ok, "GeoRSCLIP готов" if ok else "GeoRSCLIP не загрузился: " + (satscan.last_error() or "см. логи")
            if which in ("plants_ai", "plants"):
                from core import plant_auto
                return plant_auto.preload(cfg.get("device", "cpu"), netcfg.model_dir(cfg), say)
            if which == "peaks":
                from core import peaks
                return peaks.preload(cfg.get("device", "cpu"), netcfg.model_dir(cfg), say)
            if which == "seg":
                from core import mount_seg
                return mount_seg.preload(cfg.get("device", "cpu"), netcfg.model_dir(cfg), say)
            if which == "owl":
                from core import struct_detect
                return struct_detect.preload(cfg.get("device", "cpu"), netcfg.model_dir(cfg), say)
            if which == "weather":
                from core import weather_photo
                return weather_photo.preload(say, cfg)
            n, bad = ocr.download_models(say)
            return n > 0, (f"EasyOCR: скачано групп языков {n}" +
                           (f", не удалось: {'; '.join(bad)}" if bad else ""))
        except Exception as e:  # noqa: BLE001
            app.log.exception("скачивание %s", which)
            return False, f"{names.get(which, which)}: ошибка — {(str(e).splitlines() or [''])[0][:160]}"

    def _download_model(self, which):
        if self.app.busy:
            return self.app.toast("Дождитесь окончания анализа")
        app = self.app
        for b_ in self.nn_btns:
            b_.configure(state="disabled")
        names = {"geoclip": "GeoCLIP", "megaloc": "MegaLoc", "georsclip": "GeoRSCLIP", "easyocr": "EasyOCR",
                 "plants_ai": "Grounding DINO + SAM 2", "seg": "SegFormer", "peaks": "CLIP",
                 "owl": "OWL-ViT", "weather": "CLIP + SigLIP2"}
        self._dl_set(f"{names[which]}: загрузка… (может занять несколько минут)", 0.03)

        def say(msg, frac=None):
            app.events.put(("call", lambda: self._dl_set(msg, frac)))

        def work():
            ok, msg = self._preload(which, say)
            app.events.put(("call", lambda: self._dl_done(msg, ok)))

        threading.Thread(target=work, daemon=True).start()

    def _download_all(self):
        """Проверить, каких ИИ нет, и скачать только их."""
        if self.app.busy:
            return self.app.toast("Дождитесь окончания анализа")
        app = self.app
        todo = ai_status.missing(self.app.cfg)
        if not todo:
            self.app.toast("Все нейросети уже скачаны")
            return self.refresh_update_ui()
        for b_ in self.nn_btns:
            b_.configure(state="disabled")
        self.dl_all_btn.configure(state="disabled")
        self._dl_set(f"Проверяю: не хватает {len(todo)}…", 0.02)

        def say(msg, frac=None):
            app.events.put(("call", lambda: self._dl_set(msg, frac)))

        def work():
            done, failed = [], []
            for i, item in enumerate(todo):
                say(f"{item['name']} ({i + 1}/{len(todo)})…", i / max(1, len(todo)))
                ok, msg = self._preload(item["key"], say)
                (done if ok else failed).append(msg)
            if failed:
                text = f"Готово {len(done)}, не удалось {len(failed)}: " + "; ".join(failed)[:300]
            else:
                text = f"Все нейросети готовы: {len(done)}"
            app.events.put(("call", lambda: self._dl_all_done(text, not failed)))

        threading.Thread(target=work, daemon=True).start()

    def _dl_all_done(self, msg, ok):
        self.dl_all_btn.configure(state="normal")
        self._dl_done(msg, ok)
        self.refresh_update_ui()

    # ---- обновление приложения ----
    def _check_update(self):
        self.upd_stat.configure(text="Проверяю обновление…", text_color=C["mute"])

        def work():
            body, err = None, ""
            try:
                body = updates.check(self.app.cfg)
            except Exception as e:  # noqa: BLE001
                err = str(e)
            self.app.events.put(("call", lambda: self._update_checked(body, err)))

        threading.Thread(target=work, daemon=True).start()

    def _update_checked(self, body, err=""):
        self.app._pending_update = body
        if body:
            self.app.toast(f"Вышло обновление v{body['version']}", 5000)
        elif err:
            self.app.toast("Не удалось проверить обновление: " + err[:120], 4000)
        else:
            self.app.toast("Обновлений нет")
        self.refresh_update_ui()

    def refresh_update_ui(self):
        body = getattr(self.app, "_pending_update", None)
        if updates.backups():
            if not self.upd_rollback.winfo_manager():
                self.upd_rollback.pack(side="left", padx=8)
        else:
            self.upd_rollback.pack_forget()
        if body:
            self.upd_stat.configure(
                text=f"Доступно обновление v{body['version']} — {body.get('title') or ''}",
                text_color=C["ok"])
            self.upd_install.configure(text=f"Обновиться до v{body['version']}")
            self.upd_install.pack(side="left", padx=8)
        else:
            self.upd_stat.configure(text="Обновлений нет.",
                                    text_color=C["mute"])
            self.upd_install.pack_forget()

    def _install_update(self):
        from tkinter import messagebox
        body = getattr(self.app, "_pending_update", None)
        if not body:
            return self._check_update()
        if not messagebox.askyesno(
                "Обновление",
                f"Обновиться до v{body['version']}?\n\n{body.get('notes') or ''}\n\n"
                "Текущая версия сохранится в резервной копии. После установки нужен перезапуск."):
            return
        self.upd_install.configure(state="disabled")
        self.upd_stat.configure(text="Скачиваю обновление…", text_color=C["mute"])
        app = self.app

        def say(frac):
            app.events.put(("call", lambda: self.upd_stat.configure(
                text=f"Скачиваю обновление… {int(frac * 100)}%", text_color=C["mute"])))

        def work():
            try:
                payload = updates.download(
                    body, app.cfg, say,
                    base_dir=(updates.app_dir() if body.get("delta") else None))
                app.events.put(("call", lambda: self.upd_stat.configure(
                    text="Устанавливаю…", text_color=C["mute"])))
                target = updates.apply(payload)
                app.events.put(("call", lambda: self._updated(body, target)))
            except Exception as e:  # noqa: BLE001
                app.log.exception("обновление")
                app.events.put(("call", lambda e=e: self._update_failed(str(e))))

        threading.Thread(target=work, daemon=True).start()

    def _updated(self, body, target):
        self.upd_install.configure(state="normal")
        self.upd_stat.configure(
            text=f"Обновление v{body['version']} установлено. Перезапустите GRASINT.",
            text_color=C["ok"])
        self.app._pending_update = None
        self.upd_restart.pack(side="left", padx=8)
        self.app.toast(f"Обновление v{body['version']} установлено — перезапустите", 8000)

    def _restart_app(self):
        from tkinter import messagebox
        if messagebox.askyesno("Перезапуск", "Перезапустить GRASINT сейчас?"):
            self.app.restart()

    def _rollback(self):
        from tkinter import messagebox
        items = updates.backups()
        if not items:
            return self.app.toast("Резервных копий нет")
        if not messagebox.askyesno(
                "Откат", f"Вернуть версию из {items[0].name}?\n\n"
                         "Текущая папка сохранится как before-restore."):
            return
        try:
            updates.restore(items[0])
            self.upd_stat.configure(text="Откат выполнен. Перезапустите GRASINT.",
                                    text_color=C["ok"])
            self.app.toast("Откат выполнен — перезапустите", 6000)
        except Exception as e:  # noqa: BLE001
            self.upd_stat.configure(text="Откат не удался: " + str(e)[:200],
                                    text_color=C["bad"])

    def _update_failed(self, err):
        self.upd_install.configure(state="normal")
        self.upd_stat.configure(text="Не удалось обновить: " + err[:200], text_color=C["bad"])
        self.app.toast("Обновление не установлено", 5000)

    # =========================================================
    # ФОТО РАСТЕНИЙ
    # =========================================================
    def _download_plants(self):
        from core import vegetation
        cache_dir = CACHE_DIR / "plants"
        cache_dir.mkdir(exist_ok=True)
        plants = vegetation.load()
        todo = [p for p in plants if not (cache_dir / f"{p['id']}.jpg").exists()]
        if not todo:
            return self.app.toast("Все фото уже скачаны")
        self.plant_btn.configure(state="disabled")
        self.plant_stat.configure(text=f"Скачиваю {len(todo)}…", text_color=C["mute"])

        def work():
            import requests
            ua = {"User-Agent": "GRASINT/1.0 (personal research tool)"}
            ok, fail = 0, 0
            for i, p in enumerate(todo):
                self.app.events.put(("call", lambda i=i: self.plant_stat.configure(
                                         text=f"Скачиваю {i + 1}/{len(todo)}…", text_color=C["mute"])))
                data = None
                url = p.get("photo")
                if url:
                    try:
                        r = requests.get(url, timeout=12, headers=ua)
                        if r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image/"):
                            data = r.content
                    except Exception:  # noqa: BLE001
                        pass
                if data is None and p.get("latin"):
                    try:
                        r = requests.get("https://commons.wikimedia.org/w/api.php", params={
                            "action": "query", "format": "json", "generator": "search",
                            "gsrsearch": p["latin"], "gsrnamespace": 6, "gsrlimit": 3,
                            "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 640,
                        }, timeout=15, headers=ua)
                        if r.status_code == 200:
                            pages = (r.json().get("query") or {}).get("pages") or {}
                            for pg in pages.values():
                                ii = (pg.get("imageinfo") or [{}])[0]
                                u = ii.get("thumburl") or ii.get("url")
                                if not u:
                                    continue
                                r2 = requests.get(u, timeout=20, headers=ua)
                                if r2.status_code == 200 and r2.headers.get("Content-Type", "").startswith("image/"):
                                    data = r2.content
                                    break
                    except Exception:  # noqa: BLE001
                        pass
                if data:
                    try:
                        (cache_dir / f"{p['id']}.jpg").write_bytes(data)
                        ok += 1
                    except OSError:
                        fail += 1
                else:
                    fail += 1
            self.app.events.put(("call", lambda: self._plant_done(ok, fail)))

        threading.Thread(target=work, daemon=True).start()

    def _plant_done(self, ok, fail):
        self.plant_btn.configure(state="normal")
        msg = f"Готово: скачано {ok}" + (f", ошибок {fail}" if fail else "")
        self.plant_stat.configure(text=msg, text_color=C["ok"] if ok else C["warn"])
        self.app.toast(msg, 5000)

    # =========================================================
    # СЛАЙДЕР
    # =========================================================
    def _slider(self, grid, idx, text, key, lo, hi, step, fmt, row=1, div=1):
        col = ctk.CTkFrame(grid, fg_color="transparent")
        col.grid(row=row, column=idx, sticky="w", padx=(0, 24), pady=(10, 4))
        lab = T.muted(col, "", 11)
        lab.pack(anchor="w")

        def upd(v):
            val = int(lo + round((float(v) - lo) / step) * step)
            lab.configure(text=f"{text}: {fmt.format(val / div if div != 1 else val)}")
            self._set(key, val)

        s = T.slider(col, lo, hi, (hi - lo) // step, upd, 210)
        s.set(self.app.cfg.get(key, lo))
        s.pack(pady=4)
        cur = self.app.cfg.get(key, lo)
        lab.configure(text=f"{text}: {fmt.format(cur / div if div != 1 else cur)}")