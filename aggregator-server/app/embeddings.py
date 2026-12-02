"""Local text embeddings for cross-source matching (no API, runs on the server CPU).

Multilingual model, so Bulgarian and English messages about the same fact still match.
Downloaded once (~220 MB) into the data volume on first use.
"""

import logging
import os
import threading

from . import config

log = logging.getLogger("embeddings")

MODEL = os.environ.get("EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
DIMENSIONS = 384
_model = None
_lock = threading.Lock()


def embed(text: str) -> list[float]:
    global _model
    with _lock:
        if _model is None:
            from fastembed import TextEmbedding  # imported lazily: heavy

            cache = config.DATA_DIR / "models"
            cache.mkdir(parents=True, exist_ok=True)
            log.info("loading embedding model %s (first run downloads it)", MODEL)
            _model = TextEmbedding(model_name=MODEL, cache_dir=str(cache))
        vector = next(iter(_model.embed([text[:2000]])))
    return [float(x) for x in vector]


def to_pgvector(vector: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vector) + "]"
