GRASINT — Windows

ЭТО WINDOWS-СБОРКА
Те же исходники, что и в linux/, но с исправлениями для Windows (см. ниже).

УСТАНОВКА
1. Запустите install.exe (двойной щелчок).
   Или через Python: python installer.py
2. Установщик скопирует приложение в %USERPROFILE%\GRASINT, создаст .venv,
   поставит PyTorch (CPU) и библиотеки, сделает ярлыки в «Пуск» и на рабочем столе.

Требуется Python 3.10–3.14 с tkinter (python.org, галочка «tcl/tk»).
Модели нейросетей (~7 ГБ) не входят: Settings -> Download for work
или install.exe --models.

ЧТО ОТЛИЧАЕТСЯ ОТ LINUX-СБОРКИ
* app.py: окно показывается на Windows и с customtkinter 6.x
  (CTk 6 оставляет окно скрытым, если withdraw() вызван до первого показа).
* app.py: колесо мыши прокручивает ~80 px за щелчок вместо 3 px;
  перетаскивание полосы прокрутки склеивается до ~60 кадров/с.
* install.py: не падает в конце на консоли cp1251/cp866 (символ «→»).
* requirements.txt: customtkinter закреплён на 6.0.0 — ui/map_page.py использует
  приватный метод, которого нет в 5.2.x.
* core/updates.py: на Windows обновление выбирает *-windows.zip, а не linux.
* core/paths.py: в скомпилированном exe ресурсы берутся из бандла, а логи,
  история и кэш пишутся рядом с GRASINT.exe.
* assets/grasint.ico: нормальная иконка для ярлыков.

Установщик проверяет SHA-256 архива и Ed25519-подпись, если рядом есть .sig.
