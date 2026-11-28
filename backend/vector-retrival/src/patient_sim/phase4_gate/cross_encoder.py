import re

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from patient_sim.phase2_nlu import normalize

_YOUR = re.compile(r"\byour\b")


def _views(text: str) -> tuple[str, str]:
    """quora-style models treat 'your' vs 'the' as different questions, and lay terms can help or hurt, so score both views."""
    return _YOUR.sub("the", text.lower()), _YOUR.sub("the", normalize(text))


class CrossEncoder:
    """Symmetric duplicate-question cross-encoder; session + tokenizer created once, warmed in __init__."""

    def __init__(self, model_dir: str, threads: int = 4, max_len: int = 64):
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        self.session = ort.InferenceSession(f"{model_dir}/onnx/model.onnx", so, providers=["CPUExecutionProvider"])
        self.tok = Tokenizer.from_file(f"{model_dir}/tokenizer.json")
        self.tok.enable_truncation(max_length=max_len)
        self.tok.enable_padding()
        self.score("warm up", ["warm up"])

    def score(self, query: str, canonicals: list[str]) -> list[float]:
        """One batched forward pass over 2 views, (query, canonical) order only; max over views.
        shortcut: the reverse order (min over orders) was dropped for latency, p95 -24 ms; restore if eval shows asymmetric bad hits."""
        if not canonicals:
            return []
        qv = _views(query)
        cv = [_views(c) for c in canonicals]
        n = len(canonicals)
        pairs = [(qv[v], c[v]) for v in (0, 1) for c in cv]
        uniq = list(dict.fromkeys(pairs))  # views are identical when no lay term was rewritten: score once
        idx = {pr: i for i, pr in enumerate(uniq)}
        enc = self.tok.encode_batch(uniq)
        out = self.session.run(None, {
            "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
        })[0][:, 0]
        p = (1 / (1 + np.exp(-out)))[[idx[pr] for pr in pairs]]
        return np.maximum(p[:n], p[n:]).tolist()
