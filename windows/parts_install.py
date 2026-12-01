"""Установка Windows-сборки по частям из GitHub Release.

Манифест GRASINT-parts-windows.json описывает архивы runtime/torch/libs/app/3d:
file, size, sha256 и список частей по 64 МБ. Части качаются с докачкой,
проверяются по SHA-256, затем распаковываются в папку установки.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

PARTS_MANIFEST = "GRASINT-parts-windows.json"
DEFAULT_API = "https://api.github.com"
UA = {"User-Agent": "GRASINT-installer"}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _asset(assets: dict, name: str) -> str:
    return assets.get(name, "")


def _download_resume(url: str, out: Path, log, start_pct: int = 0, span: int = 0,
                     progress=None) -> None:
    pos = out.stat().st_size if out.exists() else 0
    req = urllib.request.Request(url, headers=UA)
    if pos:
        req.add_header("Range", f"bytes={pos}-")
    try:
        r = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and pos:
            return
        raise
    total = int(r.headers.get("Content-Length") or 0)
    append = pos > 0 and getattr(r, "status", 200) == 206
    if not append:
        pos = 0
    last = -1
    with r, out.open("ab" if append else "wb") as f:
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                pct = start_pct + int(span * (pos + done) / total)
                if pct != last:
                    last = pct
                    progress(pct, "")


def _resolve_assets(repo: str, api: str, log) -> dict:
    url = f"{api.rstrip('/')}/repos/{repo}/releases/latest"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        doc = json.loads(r.read().decode("utf-8"))
    return {a["name"]: a["browser_download_url"] for a in (doc.get("assets") or [])}


def _local_base() -> str:
    return os.environ.get("GRASINT_PARTS_BASE", "").rstrip("/\\")


def _download_file(name: str, assets: dict, out: Path, log, pct, span, progress) -> None:
    base = _local_base()
    if base:
        src = Path(base) / name
        if not src.is_file():
            raise RuntimeError(f"нет файла {name} в {base}")
        shutil.copy2(src, out)
        return
    url = _asset(assets, name)
    if not url:
        raise RuntimeError(f"в релизе нет {name}")
    _download_resume(url, out, log, pct, span, progress)


def _safe_extract(archive: Path, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            target = (dest / info.filename).resolve()
            if dest != target and dest not in target.parents:
                raise RuntimeError("небезопасный путь в архиве: " + info.filename)
        z.extractall(dest)


def _stop_running(dest: Path) -> None:
    """Закрыть запущенную копию из этой папки, иначе DLL заняты и распаковка падает."""
    if os.name != "nt":
        return
    import subprocess

    quoted = str(dest).replace("'", "''")
    ps = ("Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | "
          f"Where-Object {{ $_.ExecutablePath -like '{quoted}*' }} | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                       timeout=60)
    except Exception:  # noqa: BLE001
        pass


def install(dest: Path, *, repo: str, api: str = DEFAULT_API, three_d: bool = True,
            progress=lambda p, m: None, log=print) -> None:
    dest = Path(dest).expanduser().resolve()
    dest.mkdir(parents=True, exist_ok=True)
    log("Закрываю запущенную GRASINT, если она открыта…")
    _stop_running(dest)
    cache = dest / ".parts"
    cache.mkdir(exist_ok=True)

    if _local_base():
        manifest_path = Path(_local_base()) / PARTS_MANIFEST
        if not manifest_path.is_file():
            raise RuntimeError("нет манифеста частей")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assets: dict = {}
    else:
        assets = _resolve_assets(repo, api, log)
        tmp = cache / PARTS_MANIFEST
        _download_file(PARTS_MANIFEST, assets, tmp, log, 0, 0, None)
        manifest = json.loads(tmp.read_text(encoding="utf-8"))

    keys = ["runtime", "torch", "libs", "app"] + (["3d"] if three_d else [])
    total = sum(int(manifest[k]["size"]) for k in keys if k in manifest) or 1
    done_before = 0
    for key in keys:
        entry = manifest.get(key)
        if not entry:
            raise RuntimeError(f"в манифесте нет {key}")
        archive = cache / entry["file"]
        parts = entry.get("parts") or []
        with archive.open("wb") as out:
            for part in parts:
                pfile = cache / part["name"]
                ok = (pfile.exists() and pfile.stat().st_size == int(part["size"])
                      and _sha256(pfile) == part["sha256"])
                if not ok:
                    pfile.unlink(missing_ok=True)
                    start = 5 + int(88 * done_before / total)
                    span = int(88 * int(part["size"]) / total)
                    log(f"{key}: {part['name']}")
                    _download_file(part["name"], assets, pfile, log, start, span, progress)
                    if not pfile.exists() or pfile.stat().st_size != int(part["size"]) \
                            or _sha256(pfile) != part["sha256"]:
                        pfile.unlink(missing_ok=True)
                        raise RuntimeError(f"{part['name']}: SHA-256 не совпал")
                with pfile.open("rb") as src:
                    shutil.copyfileobj(src, out)
                done_before += int(part["size"])
                progress(5 + int(88 * done_before / total), "")
        if _sha256(archive) != entry["sha256"]:
            archive.unlink(missing_ok=True)
            raise RuntimeError(f"{entry['file']}: SHA-256 архива не совпал")
        log(f"Распаковываю {entry['file']}…")
        _safe_extract(archive, dest)
        archive.unlink(missing_ok=True)
    shutil.rmtree(cache, ignore_errors=True)
    progress(95, "Файлы распакованы")


def download_models(dest: Path, progress=lambda p, m: None, log=print) -> bool:
    """Догрузка весов моделей уже установленным приложением (без консоли)."""
    import re
    import subprocess
    import time

    dest = Path(dest).resolve()
    python = dest / "runtime" / "pythonw.exe"
    app = dest / "app" / "app.py"
    logf = dest / "models.log"
    if not python.is_file() or not app.is_file():
        log("Модели: нет runtime/app — пропускаю.")
        return False
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(dest / "libs"), str(dest / "torch")])
    env["GRASINT_BASE"] = str(dest)
    env["GRASINT_HEADS_ASSETS"] = str(dest / "app" / "assets")
    env["HF_HUB_DISABLE_XET"] = "1"
    logf.unlink(missing_ok=True)
    proc = subprocess.Popen(
        [str(python), str(app), "--download-models", "--log", str(logf)],
        cwd=str(app.parent), env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    while proc.poll() is None:
        time.sleep(2)
        try:
            text = logf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if not lines:
            continue
        last = lines[-1]
        found = re.search(r"\[(\d+)/(\d+)\]", last)
        pct = 60
        if found:
            pct = 60 + int(35 * int(found.group(1)) / max(1, int(found.group(2))))
        progress(pct, last[:140])
    proc.wait()
    try:
        ok = "DONE" in logf.read_text(encoding="utf-8", errors="replace")
    except OSError:
        ok = False
    log("Веса моделей скачаны." if ok else "Модели: часть не скачалась, см. models.log")
    return ok
