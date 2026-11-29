"""Политика конфиденциальности GRASINT (открытая версия).

Приложение работает локально: фото, EXIF и результаты анализа остаются
на компьютере пользователя. Наружу уходят только те запросы, которые
пользователь включает сам (карты, погода, поиск, собственные API-ключи).
"""

import customtkinter as ctk

POLICY_TITLE = "Политика конфиденциальности"
POLICY_VERSION = "Открытая версия"

POLICY_TEXT = """GRASINT — программа для определения места съёмки по фотографии.

1. Какие данные обрабатываются
1.1. Фотографии, которые вы открываете, и их EXIF (время, координаты, модель
камеры) обрабатываются на вашем компьютере.
1.2. История, логи и отчёты хранятся локально в папке приложения. Их можно
отключить или очистить в настройках.
1.3. Программа не имеет учётных записей, не отправляет данные на сервер
разработчика и не требует лицензионного ключа.

2. Сетевые запросы
2.1. В обычном режиме программа может обращаться к сторонним сервисам:
картам, погоде, геокодированию, поиску, спутниковым снимкам. Это нужно для
проверки гипотез о месте съёмки.
2.2. Некоторые сервисы требуют собственный API-ключ. Ключ хранится в
настройках локально и передаётся только этому сервису.
2.3. Отключить сетевые функции можно в настройках, закрыв приложению доступ в сеть.

3. Что не делается
3.1. Нет сбора статистики, телеметрии и идентификаторов устройства.
3.2. Нет передачи фотографий разработчику.
3.3. Нет продажи и обмена данными с третьими лицами.

4. Ответственность
4.1. Программа выдаёт вероятностные гипотезы, а не гарантированный результат.
4.2. Пользователь сам отвечает за соблюдение законов и правил сервисов,
к которым обращается, и за использование результатов.

5. Контакты
Вопросы и сообщения об ошибках — через раздел Issues репозитория проекта.
"""


POLICY_TITLE_EN = "Privacy Policy"
POLICY_VERSION_EN = "Open version"

POLICY_TEXT_EN = """GRASINT is a tool that estimates where a photo was taken.

1. Data processed
1.1. Photos you open and their EXIF data (time, coordinates, camera model) are
processed on your computer.
1.2. History, logs and reports are stored locally in the app folder. You can
disable or clear them in Settings.
1.3. There are no accounts, no developer server and no license key.

2. Network requests
2.1. The app may contact third-party services: maps, weather, geocoding,
search and satellite imagery. This is needed to test location hypotheses.
2.2. Some services require your own API key. The key is stored locally and
sent only to that service.
2.3. Network features can be disabled in Settings.

3. No tracking
3.1. No analytics, telemetry or device identifiers.
3.2. Photos are not sent to the developer.
3.3. No selling or sharing data with third parties.

4. Disclaimer of liability
4.1. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS
OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
4.2. The app produces probabilistic hypotheses, not guaranteed results. The
authors and contributors are not liable for any direct, indirect, incidental,
special, consequential or punitive damages, or any loss arising from the use
of the app or reliance on its results.
4.3. You are solely responsible for complying with applicable laws and the
terms of the services you use, and for how you use the results.

5. Contact
Questions and bug reports — via the project's Issues section.
"""


def show_policy(parent, lang: str = "ru") -> ctk.CTkToplevel:
    """Modal privacy policy window."""
    en = lang == "en"
    title = POLICY_TITLE_EN if en else POLICY_TITLE
    version = POLICY_VERSION_EN if en else POLICY_VERSION
    text = POLICY_TEXT_EN if en else POLICY_TEXT
    root = parent.winfo_toplevel()
    top = ctk.CTkToplevel(root)
    top.title(title)
    top.configure(fg_color="#0a0a0a")
    top.geometry("860x700")
    top.minsize(620, 480)
    top.transient(root)
    try:
        top.grab_set()
    except Exception:
        pass

    head = ctk.CTkFrame(top, fg_color="transparent")
    head.pack(fill="x", padx=24, pady=(20, 10))
    ctk.CTkLabel(head, text=title, font=("Noto Sans", 18, "bold"),
                 text_color="#f4f4f4").pack(anchor="w")
    ctk.CTkLabel(head, text=version, font=("DejaVu Sans Mono", 9),
                 text_color="#909090").pack(anchor="w", pady=(3, 0))

    box = ctk.CTkTextbox(
        top, wrap="word", fg_color="#0f0f0f", text_color="#e8e8e8",
        border_width=1, border_color="#2b2b2b", corner_radius=2,
        font=("Noto Sans", 11), scrollbar_button_color="#2b2b2b",
        scrollbar_button_hover_color="#909090",
    )
    box.pack(fill="both", expand=True, padx=24, pady=(0, 12))
    box.insert("1.0", text)
    box.configure(state="disabled")

    foot = ctk.CTkFrame(top, fg_color="transparent")
    foot.pack(fill="x", padx=24, pady=(0, 18))
    ctk.CTkButton(
        foot, text=("Close" if en else "Закрыть"), width=140, height=38, command=top.destroy,
        fg_color="#ffffff", hover_color="#d6d6d6", text_color="#0a0a0a",
        corner_radius=2, font=("Noto Sans", 11, "bold"),
    ).pack(side="right")

    top.bind("<Escape>", lambda _e: top.destroy())
    top.update_idletasks()
    try:
        x = root.winfo_rootx() + max(0, (root.winfo_width() - 860) // 2)
        y = root.winfo_rooty() + max(0, (root.winfo_height() - 700) // 2)
        top.geometry(f"+{x}+{y}")
    except Exception:
        pass
    top.after(50, top.lift)
    return top
