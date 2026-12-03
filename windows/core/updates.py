"""Обновления GRASINT с GitHub Releases.

Конфиг:
  update_repo — «владелец/репозиторий», например "user/GRASINT".

Проверяется последний релиз через GitHub API, скачивается архив-ассет,
проверяется SHA-256 (если GitHub отдал digest) и распаковывается поверх
приложения с резервной копией для отката.
"""
from __future__ import annotations

import base64
import hashlib
import json
import shutil
import time
import zipfile
from pathlib import Path
from urllib.request import urlopen

from . import paths
from .logbus import get as _log
from .version import __version__

log = _log("updates")

OFFICIAL_REPO = "walnutou/GRASINT"
PUBKEY_B64 = "byrveAymFz8EAaAOlAzBVRKZMueFNH9D6G2WO55ci4c="


def _verify_signature(data: bytes, sig: bytes) -> None:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBKEY_B64))
    try:
        key.verify(sig, data)
    except InvalidSignature as e:
        raise ValueError("подпись обновления не совпала") from e


def _api(cfg: dict) -> str:
    repo = str(cfg.get("update_repo") or "").strip().strip("/")
    if not repo or "/" not in repo:
        return ""
    return f"https://api.github.com/repos/{repo}/releases/latest"


def _load_json(source: str) -> dict:
    with urlopen(source, timeout=20) as resp:  # noqa: S310 — только https GitHub
        return json.loads(resp.read().decode("utf-8"))


def is_newer(version: str, current: str | None = None) -> bool:
    def parts(v):
        out = []
        for chunk in str(v).replace("-", ".").split("."):
            try:
                out.append(int(chunk))
            except ValueError:
                out.append(0)
        return out
    a, b = parts(version), parts(current or __version__)
    n = max(len(a), len(b))
    return a + [0] * (n - len(a)) > b + [0] * (n - len(b))


def check(cfg: dict) -> dict | None:
    """Вернуть описание обновления, если последний релиз новее текущей версии."""
    if (cfg or {}).get("offline_mode") or (cfg or {}).get("check_updates") is False:
        return None
    api = _api(cfg)
    if not api:
        return None
    doc = _load_json(api)
    tag = str(doc.get("tag_name") or "").strip().lstrip("vV")
    if not tag or not is_newer(tag):
        return None
    assets = doc.get("assets") or []
    import os as _os
    _suf = ("-windows.zip", "-linux.zip") if _os.name == "nt" else ("-linux.zip", "-windows.zip")
    asset = next((a for a in assets if str(a.get("name", "")).lower().endswith(_suf)), None)
    if asset is None:
        return None
    digest = str(asset.get("digest") or "")
    if not digest.lower().startswith("sha256:"):
        raise RuntimeError("В релизе нет SHA-256 — обновление отклонено")
    name = str(asset.get("name") or "")
    repo = str((cfg or {}).get("update_repo") or "").strip().strip("/")
    official = repo == OFFICIAL_REPO
    sig_asset = next((a for a in assets if str(a.get("name", "")) == name + ".sig"), None)
    if official and sig_asset is None:
        raise RuntimeError("В официальном релизе нет подписи — обновление отклонено")
    return {
        "version": tag,
        "title": doc.get("name") or f"GRASINT {tag}",
        "notes": doc.get("body") or "",
        "created": doc.get("published_at") or "",
        "size": int(asset.get("size") or 0),
        "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else "",
        "url": asset.get("browser_download_url") or "",
        "file": name,
        "sig_url": (sig_asset or {}).get("browser_download_url") or "",
        "require_sig": official,
    }


def tree_map(root) -> dict[str, str]:
    root = Path(root)
    out = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name == ".grasint-version":
            continue
        rel = p.relative_to(root).as_posix()
        if rel.startswith((".venv/", "backups/", "cache/", "history/", "logs/", "runs/")):
            continue
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def tree_hash(root) -> str:
    rows = [f"{rel}:{sha}" for rel, sha in sorted(tree_map(root).items())]
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def download(body: dict, cfg: dict, progress=None, base_dir=None) -> Path:
    """Скачать архив, проверить размер и SHA-256, распаковать (или наложить дельту)."""
    source = body.get("url") or ""
    dest = paths.CACHE_DIR / "updates" / str(body.get("version") or "new")
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / ".update.zip.part"
    url = source
    if str(url).startswith(("http://", "https://")):
        with urlopen(url, timeout=30) as resp, tmp.open("wb") as out:  # noqa: S310
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(done / total)
    else:
        shutil.copyfile(url, tmp)
        if progress:
            progress(1.0)
    try:
        data = tmp.read_bytes()
        if body.get("size") and len(data) != int(body["size"]):
            raise ValueError("размер обновления не совпал")
        want = str(body.get("sha256") or "")
        if not want:
            raise ValueError("обновление без SHA-256 отклонено")
        if hashlib.sha256(data).hexdigest() != want:
            raise ValueError("SHA-256 обновления не совпал")
        sig_url = str(body.get("sig_url") or "")
        if sig_url.startswith(("http://", "https://")):
            with urlopen(sig_url, timeout=20) as resp:  # noqa: S310
                sig = resp.read(4096)
            _verify_signature(data, sig)
        elif body.get("require_sig"):
            raise ValueError("обновление без подписи отклонено")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    payload = dest / "payload"
    if payload.exists():
        shutil.rmtree(payload)
    if body.get("delta"):
        if not base_dir or not Path(base_dir).is_dir():
            tmp.unlink(missing_ok=True)
            raise ValueError("для дельты нужна папка предыдущей версии")
        if tree_hash(base_dir) != body.get("base_tree"):
            tmp.unlink(missing_ok=True)
            raise ValueError("базовая версия не совпадает с дельтой")
        shutil.copytree(base_dir, payload)
    else:
        payload.mkdir(parents=True)
    try:
        with zipfile.ZipFile(tmp) as z:
            root = payload.resolve()
            for name in z.namelist():
                target = (payload / name).resolve()
                if root != target and root not in target.parents:
                    raise ValueError("небезопасный путь в архиве")
            z.extractall(payload)
        for rel in body.get("deleted") or []:
            target = (payload / rel).resolve()
            if payload.resolve() in target.parents:
                try:
                    target.unlink()
                except OSError:
                    pass
    finally:
        tmp.unlink(missing_ok=True)
    return payload


def app_dir() -> Path:
    """Папка запущенного приложения: dist/GRASINT-arch или корень разработки."""
    return paths.BASE_DIR


def apply(payload_dir, target=None, keep_backup: bool = True) -> Path:
    """Скопировать payload поверх приложения с откатом при ошибке."""
    target = Path(target or app_dir())
    payload = Path(payload_dir)
    if not payload.is_dir():
        raise FileNotFoundError(payload)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = target.parent / f"{target.name}.backup-{stamp}"
    ignore = None
    if (target / "app.py").is_file() and (target / "dist").is_dir():
        # запуск из исходников: не копируем гигабайты моделей и рабочих данных
        ignore = shutil.ignore_patterns(
            "models", "data", "history", "logs", "cache", "runs", "reports",
            "backups", ".venv", "dist", "__pycache__")
    shutil.copytree(target, backup, ignore=ignore)
    try:
        shutil.copytree(payload, target, dirs_exist_ok=True)
        (target / ".grasint-version").write_text(f"updated {stamp}\n", encoding="utf-8")
    except Exception:
        log.exception("обновление не установилось — откатываю")
        shutil.rmtree(target, ignore_errors=True)
        backup.rename(target)
        raise
    if not keep_backup:
        shutil.rmtree(backup, ignore_errors=True)
    log.info("обновление установлено: %s → %s (backup %s)", payload, target, backup)
    return target


def backups(target=None) -> list[Path]:
    target = Path(target or app_dir())
    return sorted(target.parent.glob(f"{target.name}.backup-*"), reverse=True)


def restore(backup, target=None) -> Path:
    """Вернуть предыдущую папку приложения. Текущая сохраняется как before-restore."""
    target = Path(target or app_dir())
    backup = Path(backup)
    if not backup.is_dir():
        raise FileNotFoundError(backup)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    current = target.parent / f"{target.name}.before-restore-{stamp}"
    if target.exists():
        target.rename(current)
    try:
        backup.rename(target)
    except Exception:
        if current.exists() and not target.exists():
            current.rename(target)
        raise
    return current
