"""Sign release assets with the project's Ed25519 key.

The private key is kept outside the repository (default:
~/.config/GRASINT/release_ed25519.pem). For every file passed on the command
line a detached signature ``<file>.sig`` is written next to it.

Usage:
    python3 tools/sign_release.py dist/GRASINT-1.0.3-linux.zip
    python3 tools/sign_release.py --init          # create a new key
    python3 tools/sign_release.py --verify FILE   # check FILE.sig
"""
from __future__ import annotations

import argparse
import base64
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

DEFAULT_KEY = Path.home() / ".config" / "GRASINT" / "release_ed25519.pem"
PUBKEY_B64 = "byrveAymFz8EAaAOlAzBVRKZMueFNH9D6G2WO55ci4c="


def load_key(path: Path) -> Ed25519PrivateKey:
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def init_key(path: Path) -> None:
    if path.exists():
        raise SystemExit(f"key already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    path.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption()))
    os.chmod(path, 0o600)
    pub = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw)
    print(f"created {path}")
    print("PUBKEY_B64=" + base64.b64encode(pub).decode())


def verify(path: Path) -> None:
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBKEY_B64))
    key.verify(path.with_suffix(path.suffix + ".sig").read_bytes(), path.read_bytes())
    print(f"ok: {path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--key", default=os.environ.get("GRASINT_RELEASE_KEY", str(DEFAULT_KEY)))
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--verify", metavar="FILE")
    args = ap.parse_args()
    key_path = Path(args.key).expanduser()
    if args.init:
        init_key(key_path)
        return
    if args.verify:
        verify(Path(args.verify))
        return
    if not args.files:
        ap.error("no files to sign")
    key = load_key(key_path)
    for name in args.files:
        p = Path(name)
        sig = key.sign(p.read_bytes())
        out = p.with_suffix(p.suffix + ".sig")
        out.write_bytes(sig)
        print(f"signed: {out}")


if __name__ == "__main__":
    main()
