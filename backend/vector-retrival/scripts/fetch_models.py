"""Download the pre-exported ONNX cross-encoder + tokenizer into models/ (gitignored)."""
import sys
from pathlib import Path

from huggingface_hub import hf_hub_download

REPO = sys.argv[1] if len(sys.argv) > 1 else "cross-encoder/quora-distilroberta-base"
out = Path(__file__).parents[1] / "models" / REPO.split("/")[1]
for f in ("onnx/model.onnx", "tokenizer.json"):
    print(hf_hub_download(REPO, f, local_dir=out))
