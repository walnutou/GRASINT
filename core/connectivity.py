"""Проверка интернета без requests: офлайн-режим перехватывает только requests."""
from __future__ import annotations

import socket


def internet_ok(timeout: float = 3.0) -> bool:
    for host in ("google.com", "1.1.1.1"):
        try:
            s = socket.create_connection((host, 443 if host != "1.1.1.1" else 53), timeout=timeout)
            s.close()
            return True
        except OSError:
            continue
    return False
