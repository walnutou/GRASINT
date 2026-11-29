"""Языки надписей: список для выбора и разбиение на группы, которые EasyOCR умеет читать одной моделью.

Ограничение EasyOCR: языки с неевропейской письменностью можно смешивать только внутри своей группы и с английским.
Поэтому выбранные языки раскладываются по группам и читаются по очереди, а результаты объединяются.
"""
# код: (название, группа)
LANGS = {
    "en": ("Английский", "latin"), "es": ("Испанский", "latin"), "fr": ("Французский", "latin"),
    "de": ("Немецкий", "latin"), "it": ("Итальянский", "latin"), "pt": ("Португальский", "latin"),
    "nl": ("Нидерландский", "latin"), "pl": ("Польский", "latin"), "cs": ("Чешский", "latin"),
    "sk": ("Словацкий", "latin"), "ro": ("Румынский", "latin"), "hu": ("Венгерский", "latin"),
    "tr": ("Турецкий", "latin"), "sv": ("Шведский", "latin"), "da": ("Датский", "latin"),
    "no": ("Норвежский", "latin"), "fi": ("Финский", "latin"), "et": ("Эстонский", "latin"),
    "lv": ("Латышский", "latin"), "lt": ("Литовский", "latin"), "hr": ("Хорватский", "latin"),
    "sl": ("Словенский", "latin"), "sq": ("Албанский", "latin"), "id": ("Индонезийский", "latin"),
    "ms": ("Малайский", "latin"), "vi": ("Вьетнамский", "latin"), "af": ("Африкаанс", "latin"),
    "is": ("Исландский", "latin"), "ga": ("Ирландский", "latin"),
    "ru": ("Русский", "cyrillic"), "uk": ("Украинский", "cyrillic"), "be": ("Белорусский", "cyrillic"),
    "bg": ("Болгарский", "cyrillic"), "rs_cyrillic": ("Сербский (кириллица)", "cyrillic"),
    "mn": ("Монгольский", "cyrillic"),
    "ar": ("Арабский", "arabic"), "fa": ("Персидский", "arabic"), "ur": ("Урду", "arabic"), "ug": ("Уйгурский", "arabic"),
    "hi": ("Хинди", "devanagari"), "mr": ("Маратхи", "devanagari"), "ne": ("Непальский", "devanagari"),
    "ch_sim": ("Китайский (упрощённый)", "ch_sim"), "ch_tra": ("Китайский (традиционный)", "ch_tra"),
    "ja": ("Японский", "ja"), "ko": ("Корейский", "ko"), "th": ("Тайский", "th"),
    "ta": ("Тамильский", "ta"), "te": ("Телугу", "te"), "kn": ("Каннада", "kn"), "bn": ("Бенгальский", "bn"),
}
# коды, которых нет в EasyOCR, но можно прочитать через него похожим языком (иначе — только Tesseract)
ALIAS = {"kk": "ru", "sr": "rs_cyrillic", "mk": "bg", "ky": "ru", "tg": "ru", "uz": "tr", "az": "tr"}
ALL_CODES = list(LANGS)       # OCR всегда читает все языки: настройки «какие языки» больше нет


def parse(text) -> list:
    return [c.strip() for c in str(text or "").split(",") if c.strip()] or ["en"]


def easy_groups(codes, max_groups=20):
    """[['ru','uk','en'], ['es','fr','en'], ['ja','en']] — каждая группа читается одной моделью EasyOCR.
    Второй результат — коды, которые EasyOCR не поддерживает (их читает только Tesseract)."""
    groups, skipped = {}, []
    for c in codes:
        c = ALIAS.get(c, c)
        if c not in LANGS:
            skipped.append(c)
            continue
        groups.setdefault(LANGS[c][1], [])
        if c not in groups[LANGS[c][1]]:
            groups[LANGS[c][1]].append(c)
    non_latin = {g: v for g, v in groups.items() if g != "latin"}
    out = []
    lat = groups.get("latin")
    if lat and (len(lat) > 1 or not non_latin or lat != ["en"]):
        out.append(lat)
    for v in non_latin.values():
        out.append(v + (["en"] if "en" not in v else []))
    if not out:
        out = [["en"]]
    for g in out[max_groups:]:  # слишком много разных письменностей: лишние группы не читаются (долго и тяжело по памяти)
        skipped += [c for c in g if c != "en"]
    return out[:max_groups], skipped
