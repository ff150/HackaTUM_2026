from pathlib import Path

import joblib


class Calibrator:
    """Maps raw cross-encoder probability to a calibrated score. Identity until calibrate_gate.py fits one."""

    def __init__(self, model=None):
        self.model = model

    @classmethod
    def load(cls, path: str) -> "Calibrator":
        return cls(joblib.load(path) if Path(path).exists() else None)

    def __call__(self, scores: list[float]) -> list[float]:
        return list(map(float, self.model.predict(scores))) if self.model is not None and scores else list(scores)
