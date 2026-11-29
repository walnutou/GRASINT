"""Установка GRASINT: python install.py   (Windows / Linux / macOS)

Создаёт папку .venv, ставит PyTorch (версия для процессора) и ВСЕ библиотеки (в том числе transformers,
open_clip, EasyOCR, поддержку фото iPhone) и в конце проверяет, что всё импортируется.
Веса нейросетей (GeoCLIP/CLIP, GeoRSCLIP, SegFormer, OWL-ViT, модели OCR) install.py НЕ качает — их скачивают
в программе: Settings → кнопки загрузки моделей (или они сами подтянутся при первом использовании).
Параметры:
  --pip-index URL   другой индекс PyPI (зеркало), например https://pypi.tuna.tsinghua.edu.cn/simple
  --proxy URL       прокси для установки и скачивания модели, например http://127.0.0.1:7890 или socks5://127.0.0.1:1080
  --no-ocr          не ставить EasyOCR (распознавание надписей; можно поставить позже)
  --model           (необязательно) сразу скачать CLIP ViT-L/14 для GeoCLIP (~1,7 ГБ); обычно качают в Settings
"""
import argparse
import os
import subprocess
import sys
import venv
from pathlib import Path

try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:  # noqa: BLE001
    pass

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
TORCH_CPU = "https://download.pytorch.org/whl/cpu"


def say(msg=""):
    print(msg, flush=True)


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run(cmd, env=None, check=True):
    say("  $ " + " ".join(str(c) for c in cmd))
    r = subprocess.run([str(c) for c in cmd], cwd=ROOT, env=env, check=False)
    if check and r.returncode:
        raise SystemExit(f"Команда завершилась с ошибкой ({r.returncode}).")
    return r.returncode


def main():
    ap = argparse.ArgumentParser(description="Установка GRASINT")
    ap.add_argument("--pip-index")
    ap.add_argument("--proxy")
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--model", action="store_true")
    ap.add_argument("--no-model", action="store_true", help=argparse.SUPPRESS)  # оставлено для совместимости
    a = ap.parse_args()
    a_model = a.model

    if sys.version_info < (3, 10):
        raise SystemExit(f"Нужен Python 3.10 или новее (сейчас {sys.version.split()[0]}). Рекомендуется 3.12; на 3.14 тоже работает.")
    try:
        import tkinter  # noqa: F401
    except ImportError:
        raise SystemExit("В этом Python нет tkinter. Windows: переустановите Python с python.org, отметив «tcl/tk». "
                         "Linux: sudo apt install python3-tk") from None

    env = dict(os.environ)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    if a.proxy:
        p = a.proxy if "://" in a.proxy else "http://" + a.proxy
        env.update(HTTP_PROXY=p, HTTPS_PROXY=p, http_proxy=p, https_proxy=p)
        say(f"Прокси: {p}")
    idx = ["-i", a.pip_index] if a.pip_index else []

    say("1/5  Создаю виртуальное окружение .venv …")
    py = venv_python()
    ok = py.exists() and subprocess.run([str(py), "-m", "pip", "--version"], capture_output=True, check=False).returncode == 0
    if not ok:
        if py.exists():
            say("  Старое окружение .venv повреждено (скопировано или перенесено) — создаю заново …")
        venv.EnvBuilder(with_pip=True, clear=True).create(VENV)
    run([py, "-m", "pip", "install", "--upgrade", "pip"] + idx, env, check=False)

    say("\n2/5  Ставлю PyTorch (версия для процессора, ~200 МБ) …")
    pkgs = ["torch", "torchvision"]
    if run([py, "-m", "pip", "install", *pkgs, "--index-url", TORCH_CPU], env, check=False):
        say("  Индекс PyTorch недоступен — пробую обычный PyPI …")
        run([py, "-m", "pip", "install", *pkgs] + idx, env)

    say("\n3/5  Ставлю остальные библиотеки …")
    run([py, "-m", "pip", "install", "-r", "requirements.txt"] + idx, env)
    if not a.no_ocr:
        say("\n     Ставлю EasyOCR (распознавание надписей) …")
        if run([py, "-m", "pip", "install", "easyocr"] + idx, env, check=False):
            say("  EasyOCR не установился — программа будет работать без него (можно поставить позже).")

    say("\n4/5  Дополнительные пакеты (фото iPhone/HEIC) …")
    if run([py, "-m", "pip", "install", "pillow-heif"] + idx, env, check=False):
        say("  pillow-heif не установился — фото HEIC открываться не будут, остальное работает.")

    say("\n5/5  Проверяю, что все библиотеки импортируются …")
    check = (
        "import importlib,sys\n"
        "mods=['customtkinter','tkinterdnd2','PIL','requests','socks','numpy','geonamescache','tzdata','geoclip','transformers',"
        "'open_clip','cv2','tkintermapview','huggingface_hub','safetensors','psutil','torch','torchvision']\n"
        "opt=['easyocr','pillow_heif']\n"
        "bad=[m for m in mods if importlib.util.find_spec(m) is None]\n"
        "print('НЕ УСТАНОВЛЕНЫ: '+', '.join(bad) if bad else 'Все обязательные библиотеки на месте.')\n"
        "print('Не хватает (необязательно): '+', '.join(m for m in opt if importlib.util.find_spec(m) is None)) if any(importlib.util.find_spec(m) is None for m in opt) else None\n"
    )
    run([py, "-c", "import importlib.util\n" + check], env, check=False)

    if a_model:
        say("\n  Скачиваю CLIP ViT-L/14 для GeoCLIP (~1,7 ГБ) …")
        run([py, "-c", "from geoclip import GeoCLIP; GeoCLIP()"], env, check=False)
    else:
        say("\nНейросети (GeoCLIP, GeoRSCLIP, SegFormer и др.) скачайте в программе: Settings → загрузка моделей.")

    say("\nГотово. Запуск:  python run.py")
    say("ExifTool: положите exiftool.exe (и папку exiftool_files) в папку tools/ — иначе будет работать запасной вариант.")


if __name__ == "__main__":
    main()
