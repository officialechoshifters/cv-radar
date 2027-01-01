"""Embedding helpers: a fast semantic pre-filter before the slow LLM scoring.

The old pipeline ran the LLM over every CV (minutes per CV). This module
embeds every CV once at build time (~100x faster than text generation) and
lets a brief be matched against the whole pool in seconds. The LLM then only
deep-scores the top-N shortlist.
"""
import numpy as np

from . import config
from .ollama_client import embed as _ollama_embed
from .ollama_client import list_models, pull_model


def _norm_name(name):
    """'bge-m3:latest' -> 'bge-m3' so tag matching is robust."""
    return name[:-len(":latest")] if name.endswith(":latest") else name


def model_available(model=None):
    model = _norm_name(model or config.EMBED_MODEL)
    return any(_norm_name(m) == model for m in list_models())


def ensure_embed_model(progress_cb=None):
    """Pull the embedding model once if missing. progress_cb(frac, label) optional."""
    model = config.EMBED_MODEL
    if model_available(model):
        return model
    if progress_cb:
        progress_cb(0.0, f"Downloading {model} (one-time, ~1.2 GB)...")
    for status, done, total in pull_model(model):
        if progress_cb and total:
            progress_cb(min(done / total, 1.0),
                        f"Downloading {model}: {int(100 * done / total)}%")
    return model


def _normalise(vec):
    a = np.asarray(vec, dtype=np.float32)
    n = float(np.linalg.norm(a))
    if n > 0:
        a = a / n
    return a


def embed_texts(texts, model=None, progress_cb=None):
    """Return L2-normalised vectors, one per input text.

    progress_cb(done, total, label) is called once per API batch.
    """
    model = model or config.EMBED_MODEL
    total = len(texts)
    out = []
    for i in range(0, total, config.EMBED_BATCH):
        chunk = texts[i:i + config.EMBED_BATCH]
        if progress_cb:
            progress_cb(min(i + len(chunk), total), total,
                        f"Embedding CVs ({min(i + len(chunk), total)}/{total})")
        vecs = _ollama_embed(chunk, model)
        for v in vecs:
            out.append(_normalise(v))
    return out


def cosine_sim(a, b):
    """Cosine similarity between two (ideally normalised) vectors."""
    return float(np.dot(np.asarray(a, dtype=np.float32),
                        np.asarray(b, dtype=np.float32)))


def embed_docs(records, progress_cb=None, model=None, checkpoint_cb=None):
    """Fill record['embedding'] for every record with readable text (in place).

    Batches are applied one at a time and checkpoint_cb() (if given) is called
    after each, so an interrupted build can resume without re-embedding.
    """
    model = model or config.EMBED_MODEL
    target = [r for r in records if (r.get("text") or "").strip()]
    texts = [(r["text"] or "")[:config.EMBED_DOC_CHARS] for r in target]
    total = len(target)
    for i in range(0, total, config.EMBED_BATCH):
        chunk = target[i:i + config.EMBED_BATCH]
        done = min(i + len(chunk), total)
        if progress_cb:
            progress_cb(done, total, f"Embedding CVs ({done}/{total})")
        vecs = _ollama_embed(texts[i:i + config.EMBED_BATCH], model)
        for r, v in zip(chunk, vecs):
            r["embedding"] = _normalise(v).tolist()
        if checkpoint_cb:
            checkpoint_cb()
    return records
