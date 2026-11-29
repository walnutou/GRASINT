GRASINT — Windows

ЭТО WINDOWS-СБОРКА
Те же исходники, что и в linux/, но с исправлениями для Windows (см. ниже).

УСТАНОВКА
1. Запустите install.exe (двойной щелчок).
   Или через Python: python installer.py
2. Установщик скопирует приложение в %USERPROFILE%\GRASINT, создаст .venv,
   поставит PyTorch (CPU) и библиотеки, сделает ярлыки в «Пуск» и на рабочем столе
   и скачает веса моделей (~7 ГБ).

Требуется Python 3.10–3.14 с tkinter (python.org, галочка «tcl/tk»).
Пропустить веса моделей: install.exe --no-models.
Другой диск: install.exe --dir D:\GRASINT

ЕСЛИ ОКНО НЕ ПОЯВЛЯЕТСЯ
Такое бывает, если установка шла старым installer.py (он скачивает linux-архив
без Windows-патчей): customtkinter 6.x оставляет окно скрытым. Исправление:

  install.exe --dir "C:\Users\<вы>\GRASINT"     (патчит папку на месте)
  или
  python fix_startup.py "C:\Users\<вы>\GRASINT"

Скрипт fix_startup.py лежит рядом с этим файлом. После него запускайте
launcher.bat или python run.py. Ещё проще — запустить GRASINT.exe из релиза:
там всё уже собрано и патчи не нужны.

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
