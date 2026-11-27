"""Загрузка голов погоды, обученных `tools/train_weather.py`.

Головы работают на том же эмбеддинге CLIP ViT-B/32, который уже считается на вкладке «Погода».
Файл модели: `models/weather_heads.pt` (около 2 МБ). Если его нет — вкладка работает без голов.
"""
import threading
from pathlib import Path

import numpy as np

from .paths import HEADS_ASSETS, MODELS_DIR

MODEL_PATH = MODELS_DIR / "weather_heads.pt"
FALLBACK_PATH = HEADS_ASSETS / "weather_heads.pt"
GROUPS = {
    "weather": ["sunny", "clouds", "fog", "storm", "snow", "rain"],
    "season": ["spring", "summer", "autumn", "winter"],
    "time": ["daylight", "night", "sunrisesunset", "dawndusk", "midday"],
}


class Heads:
    def __init__(self, payload):
        import torch

        self._torch = torch
        self.attributes = list(payload["attributes"])
        temps = payload.get("temperatures")
        self.temperatures = np.asarray(temps if temps is not None else np.ones(len(self.attributes)), dtype=np.float32)
        ths = payload.get("thresholds")
        self.thresholds = np.asarray(ths if ths is not None else np.full(len(self.attributes), 0.5), dtype=np.float32)
        self.metrics = payload.get("metrics") or {}
        self.group_temperatures = payload.get("group_temperatures") or {}
        self.net = self._build(int(payload.get("input_dim", 512)), len(self.attributes))
        self.net.load_state_dict(payload["state_dict"])
        self.net.eval()

    @staticmethod
    def _build(dim, n):
        import torch.nn as nn

        return nn.Sequential(
            nn.Linear(dim, 512), nn.GELU(), nn.Dropout(0.15),
            nn.Linear(512, 512), nn.GELU(), nn.Dropout(0.15),
            nn.Linear(512, n),
        )

    def predict(self, embedding):
        """{атрибут: вероятность}. embedding — numpy (512,) или (1, 512)."""
        torch = self._torch
        x = np.asarray(embedding, dtype=np.float32)
        if x.ndim == 1:
            x = x[None, :]
        x = x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-6)
        with torch.no_grad():
            logits = self.net(torch.from_numpy(x)).numpy()
        probs = 1.0 / (1.0 + np.exp(-(logits / self.temperatures[None, :])))
        return {a: float(p) for a, p in zip(self.attributes, probs[0], strict=False)}

    def group_probs(self, probs, group):
        """Нормированные вероятности группы с температурной калибровкой."""
        names = GROUPS.get(group, [])
        q = np.asarray([probs.get(a, 0.0) for a in names], dtype=np.float32)
        q = np.clip(q, 1e-8, 1.0)
        q = q / max(float(q.sum()), 1e-6)
        t = float(self.group_temperatures.get(group, 1.0))
        q = np.power(q, 1.0 / max(t, 0.05))
        q = q / max(float(q.sum()), 1e-6)
        return {a: float(v) for a, v in zip(names, q, strict=False)}


_lock = threading.Lock()
_state = {"loaded": False, "heads": None}


def load(path=None):
    """Heads или None, если модель ещё не обучена."""
    with _lock:
        if _state["loaded"]:
            return _state["heads"]
        _state["loaded"] = True
        candidates = [Path(path)] if path else [MODEL_PATH, FALLBACK_PATH]
        for p in candidates:
            if not p.exists():
                continue
            try:
                import torch

                payload = torch.load(p, map_location="cpu", weights_only=False)
                _state["heads"] = Heads(payload)
                return _state["heads"]
            except Exception:  # noqa: BLE001
                _state["heads"] = None
        return None
