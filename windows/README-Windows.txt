GRASINT — Windows

УСТАНОВКА
Пользователю достаточно одного файла GRASINT-Setup.exe из GitHub Releases:
он кладёт готовую программу в выбранную папку и создаёт ярлыки.
Python, PyTorch и интернет для установки не нужны — всё внутри.

ВЕСА МОДЕЛЕЙ (~7 ГБ)
Скачиваются в самой программе: Настройки → Download for work
(или автоматически при первом анализе).

3D-КАРТА
Уже внутри GRASINT.exe; интернет нужен только для подгрузки домов.

ОБНОВЛЕНИЕ
Скачайте новый GRASINT-Setup.exe и установите поверх: настройки и ключи
в %APPDATA%\GRASINT не затрагиваются.

УДАЛЕНИЕ
Удалите папку с программой и ярлыки. Настройки — %APPDATA%\GRASINT.

СБОРКА ИЗ ИСХОДНИКОВ
python install.py           # создаёт .venv, ставит PyTorch CPU и библиотеки
python run.py

ЧТО ОТЛИЧАЕТСЯ ОТ LINUX-СБОРКИ
* app.py: окно показывается на Windows и с customtkinter 6.x.
* app.py: колесо мыши прокручивает ~80 px за щелчок, тики склеиваются
  в один кадр — страница не дёргается при листании.
* app.py: задаётся AppUserModelID, окно ставит иконку из assets/grasint.ico.
* install.py: не падает в конце на консоли cp1251/cp866.
* requirements.txt: customtkinter закреплён на 6.0.0.
* core/updates.py: на Windows обновление выбирает *-windows.zip.
* core/paths.py: в скомпилированном exe ресурсы берутся из бандла,
  а логи, история и кэш пишутся рядом с GRASINT.exe.
* setup_app.py: однофайловый установщик (GRASINT-Setup.exe).
