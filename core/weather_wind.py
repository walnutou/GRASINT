"""Скорость ветра по фото: голова SkyFinder (WspdM)."""
import threading
from pathlib import Path

import numpy as np

from .paths import HEADS_ASSETS, MODELS_DIR

MODEL_PATH = MODELS_DIR / "weather_wind.pt"
FALLBACK_PATH = HEADS_ASSETS / "weather_wind.pt"


class WindHead:
    def __init__(self, payload):
        import torch

        self._torch = torch
        self.mean = float(payload.get("target_mean", 0.0))
        self.std = float(payload.get("target_std", 1.0))
        self.q80 = float(payload.get("q80", 3.0))
        self.metrics = payload.get("metrics") or {}
        self.net = self._build(int(payload.get("input_dim", 512)))
        self.net.load_state_dict(payload["state_dict"])
        self.net.eval()

    @staticmethod
    def _build(dim):
        import torch.nn as nn

        return nn.Sequential(
            nn.Linear(dim, 512), nn.GELU(), nn.Dropout(0.2),
            nn.Linear(512, 256), nn.GELU(), nn.Dropout(0.2),
            nn.Linear(256, 1),
        )

    def predict(self, embedding):
        torch = self._torch
        x = np.asarray(embedding, dtype=np.float32)
        if x.ndim == 1:
            x = x[None, :]
        x = x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-6)
        with torch.no_grad():
            y = self.net(torch.from_numpy(x)).numpy().reshape(-1)[0]
        ms = max(0.0, float(y * self.std + self.mean))
        return {"ms": ms, "low": max(0.0, ms - self.q80), "high": ms + self.q80,
                "q80": self.q80, "p": 0.6}


_lock = threading.Lock()
_state = {"loaded": False, "head": None}


def load(path=None):
    from . import build_flags as features
    if not features.allow_noncommercial():
        return None
    with _lock:
        if _state["loaded"]:
            return _state["head"]
        _state["loaded"] = True
        candidates = [Path(path)] if path else [MODEL_PATH, FALLBACK_PATH]
        for p in candidates:
            if not p.exists():
                continue
            try:
                import torch

                payload = torch.load(p, map_location="cpu", weights_only=False)
                _state["head"] = WindHead(payload)
                return _state["head"]
            except Exception:  # noqa: BLE001
                _state["head"] = None
        return None
