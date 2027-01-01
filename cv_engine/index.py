"""Fast incremental index builder: ingest -> identity -> embeddings -> dedup.

Two-stage pipeline: the build phase only identifies each document (name,
language, type) and computes a semantic embedding for it - both fast. The slow
full-profile LLM extraction happens lazily, only for shortlisted candidates,
during ranking.
"""
import hashlib
import json
import os
import re
import time
from collections import Counter
from pathlib import Path

from . import config
from . import dedup
from . import embed as embed_mod
from .extract import extract_identity_all, extract_profiles
from .pdf_utils import extract_text, iter_documents

INDEX_VERSION = 3


def _doc_id(path: str) -> str:
    return hashlib.sha1(path.encode("utf-8")).hexdigest()[:10]


# ---------------------------------------------------------------------------
# Build lock: lets the app detect a build that is already running (even from a
# closed/other tab) instead of silently starting a duplicate queued behind it.
# ---------------------------------------------------------------------------
def build_state():
    """Return {'started': float} if a build is believed to be running, else None.

    The lock stores "<pid> <timestamp>". All Streamlit tabs share one process,
    so a lock left by a *different* PID means the process that owned the build
    died (or the app was restarted) — treat it as stale immediately instead of
    making the user wait out the age threshold.
    """
    if not config.BUILD_LOCK.exists():
        return None
    try:
        pid_s, ts_s = config.BUILD_LOCK.read_text(encoding="utf-8").strip().split()
        pid, started = int(pid_s), float(ts_s)
    except Exception:
        return None
    if pid != os.getpid():
        return None
    if time.time() - started > config.BUILD_LOCK_STALE_S:
        return None
    return {"started": started}


def _write_lock():
    try:
        config.BUILD_LOCK.write_text(f"{os.getpid()} {time.time()}", encoding="utf-8")
    except Exception:
        pass


def start_build():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _write_lock()


def heartbeat_build():
    """Refresh the lock timestamp so long builds are not seen as stale."""
    _write_lock()


def finish_build():
    try:
        config.BUILD_LOCK.unlink()
    except OSError:
        pass


def _sig(p):
    st = p.stat()
    return (round(st.st_mtime, 2), st.st_size)


def load_index():
    if not config.INDEX_FILE.exists():
        return None
    try:
        return json.loads(config.INDEX_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_index(idx):
    config.INDEX_FILE.write_text(json.dumps(idx, ensure_ascii=False, indent=1),
                                 encoding="utf-8")


# ---------------------------------------------------------------------------
# Build checkpoint: lets an interrupted build RESUME instead of restarting.
# After every identity batch and embedding batch the in-progress docs are
# written to disk, so a stopped build can continue where it left off.
# ---------------------------------------------------------------------------
def save_checkpoint(docs):
    """Persist in-progress build docs (interrupted builds resume from here)."""
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        config.CHECKPOINT_FILE.write_text(
            json.dumps({"version": INDEX_VERSION, "ts": time.time(),
                        "docs": list(docs)}, ensure_ascii=False, indent=1),
            encoding="utf-8")
    except Exception:
        pass


def load_checkpoint():
    if not config.CHECKPOINT_FILE.exists():
        return None
    try:
        return json.loads(config.CHECKPOINT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def clear_checkpoint():
    try:
        config.CHECKPOINT_FILE.unlink()
    except OSError:
        pass


def checkpoint_stats():
    """Return (total, identified, embedded) from the resume checkpoint, or None.

    Lets the UI show "resuming from checkpoint — 20/416 identified" so a long
    build never looks stuck.
    """
    ckpt = load_checkpoint()
    if not ckpt:
        return None
    docs = ckpt.get("docs") or []
    return (len(docs),
            sum(1 for d in docs if "doc_type" in d),
            sum(1 for d in docs if "embedding" in d))


def build_running_elsewhere():
    """True if another process (e.g. a CLI build) holds a fresh build lock.

    All Streamlit tabs share one process, so a fresh lock owned by a *different*
    PID means a build is actively running outside this app - the UI should warn
    instead of starting a duplicate.
    """
    if not config.BUILD_LOCK.exists():
        return False
    try:
        pid_s, ts_s = config.BUILD_LOCK.read_text(encoding="utf-8").strip().split()
        pid, started = int(pid_s), float(ts_s)
    except Exception:
        return False
    if pid == os.getpid():
        return False
    return time.time() - started < config.BUILD_LOCK_STALE_S


def build_index(folder, model, progress_cb=None, force=False):
    """Fast incremental build: read -> identity pass -> embeddings -> dedup.

    Resumable: an interrupted build leaves a checkpoint, and the next run picks
    up where it stopped (already-identified / already-embedded docs are kept).
    Full profile extraction is deliberately NOT done here - it happens lazily
    for shortlisted candidates during ranking (see enrich_profiles).

    Returns the index dict and saves it to data/index.json.
    """
    folder = Path(folder)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    # Resume from an interrupted build's checkpoint, else the last index.
    ckpt = load_checkpoint()
    old = (ckpt if ckpt else None) or load_index() or {"docs": [], "version": 0}
    old_by_path = {d["path"]: d for d in old["docs"]}
    # A version bump means the stored docs may hold embeddings computed under
    # an older pipeline (e.g. a shorter text window) — force re-embedding.
    version_changed = (old.get("version") or 0) != INDEX_VERSION

    paths = [p for p in iter_documents(folder)]
    todo = []
    for p in paths:
        rel = str(p)
        sig = _sig(p)
        prev = old_by_path.get(rel)
        if force or prev is None or (prev.get("mtime"), prev.get("size")) != sig:
            todo.append(p)

    for i, p in enumerate(todo):
        if progress_cb:
            progress_cb(i, len(todo), f"Reading {p.name}")
        text, ok, err = extract_text(p)
        old_by_path[str(p)] = {
            "id": _doc_id(str(p)),
            "path": str(p),
            "mtime": _sig(p)[0],
            "size": _sig(p)[1],
            "text": text if ok else "",
            "error": err if not ok else None,
        }

    keep = {str(p) for p in paths}
    old_by_path = {k: v for k, v in old_by_path.items() if k in keep}

    # Scanned/empty PDFs are flagged so the index stats stay truthful.
    for d in old_by_path.values():
        if not (d.get("text") or "").strip() and not d.get("error"):
            d["needs_ocr"] = True

    def _save():
        save_checkpoint(old_by_path.values())

    # Persist the read texts too, so a crash during reading is not lost.
    if todo:
        _save()

    # Progress labels carry live counts so a long build never looks stuck
    # (e.g. "Identifying ... — 120/416 identified · 0/416 embedded").
    def cb(done, total, label):
        if progress_cb:
            n_id = sum(1 for d in old_by_path.values() if "doc_type" in d)
            n_emb = sum(1 for d in old_by_path.values() if "embedding" in d)
            progress_cb(done, total,
                        f"{label} — {n_id}/{len(old_by_path)} identified · "
                        f"{n_emb}/{len(old_by_path)} embedded")

    # 1) Identity pass - only docs not yet identified (slow; checkpointed).
    need_identity = [d for d in old_by_path.values()
                     if (d.get("text") or "").strip() and not d.get("error")
                     and "doc_type" not in d]
    if need_identity:
        extract_identity_all(need_identity, model, cb, checkpoint_cb=_save)
        _save()

    # 2) Embeddings - docs not yet embedded, or re-embed all when the index
    #    version changed (embeddings may come from an older text window).
    need_emb = [d for d in old_by_path.values()
                if (d.get("text") or "").strip()
                and (version_changed or not d.get("embedding"))]
    if need_emb:
        embed_mod.ensure_embed_model()
        embed_mod.embed_docs(need_emb, cb, checkpoint_cb=_save)
        _save()

    docs = sorted(old_by_path.values(), key=lambda d: d["path"])
    candidates, report, stats = dedup.build_candidates(docs)
    idx = {
        "version": INDEX_VERSION,
        "docs": docs,
        "candidates": candidates,
        "report": report,
        "stats": stats,
        "built_at": time.time(),
    }
    save_index(idx)
    clear_checkpoint()
    return idx


def rank_by_similarity(idx, qvec, top_n):
    """Rank all CV candidates by cosine similarity to a query vector.

    Returns (top_ids, scored) where scored is [(id, sim)] best-first across the
    whole pool. Pure math - no LLM calls.
    """
    docs = {d["id"]: d for d in idx["docs"]}
    scored = []
    for c in idx["candidates"]:
        if not c.get("is_cv") or c.get("needs_ocr"):
            continue
        d = docs.get(c["id"])
        v = d and d.get("embedding")
        if v is None:
            continue
        scored.append((c["id"], embed_mod.cosine_sim(qvec, v)))
    scored.sort(key=lambda x: x[1], reverse=True)
    return [i for i, _ in scored[:top_n]], scored


# Words that add no signal when matching a brief to a CV (en/it/fr). Generic
# role words like "management"/"experience" appear in nearly every CV, so they
# are dropped too — they cannot rescue a borderline candidate.
_PREFILTER_STOPWORDS = frozenset("""
the a an and or of to in on at by for with from this that these those as is are
was were be been being have has had do does did will would should could may might
must not no nor but so if then than too very just can all any both each few more
most other some such only own same which what when where who whom whose why how
il lo la gli le i un uno una del della dei delle di per che non in su con da come
più meno molto poco anche tra fra se ma ancora già solo sempre ogni tutto tutti
tutta tutte due tre quattro anno anni esperienza lavoro lavorative azienda aziende
società societa gruppo imprese impresa clienti mercati prodotti prodotto servizi
servizio diretta responsabilità gestione team
le la les un une des du de et ou pour avec dans sur par est sont au aux en ce
cette ces plus moins très bien
tres
reporting management experience leadership
""".split())


def _query_terms(query, max_terms=None):
    """High-signal vocabulary from a brief+criteria query (en/it/fr).

    Keeps alphabetic words of length >= 4 that appear at least twice in the
    query — the brief and criteria descriptions repeat the key requirements,
    so repetition marks what is genuinely stressed — minus stopwords and
    generic CV words. Used by the hybrid prefilter to credit CVs that use the
    brief's own vocabulary (pure cosine similarity alone can silently drop
    them: a real CFO candidate ranked #65 by similarity yet #2 when scored).
    """
    max_terms = max_terms or config.PREFILTER_KEYWORD_MAX_TERMS
    toks = re.findall(r"[A-Za-zÀ-ÿ]{4,}", query.lower())
    counts = Counter(toks)
    terms = [w for w, n in counts.most_common(max_terms * 2)
             if n >= 2 and w not in _PREFILTER_STOPWORDS]
    return terms[:max_terms]


def prefilter(idx, query, top_n):
    """Hybrid pre-filter: cosine similarity + brief-vocabulary coverage.

    Embedding similarity can rank a strong candidate low because the CV's
    wording differs from the brief's, even when it hits every requirement.
    The shortlist is therefore picked by similarity PLUS a small boost per
    high-signal brief term found in the CV text, rescuing exactly those
    borderline candidates (validated on the real pool: a CFO candidate moved
    from #65 to inside the top-60 without displacing any pure-sim top-40).

    Returns (top_ids, scored) where scored is [(id, sim)] best-first across
    the whole pool — pure similarity, unchanged for display.
    """
    qvec = embed_mod.embed_texts([query])[0]
    terms = _query_terms(query)
    _, scored = rank_by_similarity(idx, qvec, len(idx.get("candidates") or []))
    if not terms:
        return [i for i, _ in scored[:top_n]], scored
    docs = {d["id"]: d for d in idx["docs"]}
    hybrid = []
    for cid, sim in scored:
        text = (docs.get(cid) or {}).get("text") or ""
        hits = sum(1 for t in terms if t in text.lower())
        hybrid.append((cid, sim + config.PREFILTER_KEYWORD_WEIGHT
                       * min(hits, config.PREFILTER_KEYWORD_MAX_HITS)))
    hybrid.sort(key=lambda x: x[1], reverse=True)
    return [i for i, _ in hybrid[:top_n]], scored


def enrich_profiles(idx, doc_ids, model, progress_cb=None):
    """Extract full structured profiles for the given doc ids (shortlist only).

    Refreshes candidates/report/stats from the enriched docs and saves the
    index, so profiles are cached for future briefs. Returns the index.
    """
    docs_by_id = {d["id"]: d for d in idx["docs"]}
    targets = [docs_by_id[i] for i in doc_ids if i in docs_by_id]
    if not targets:
        return idx
    # Skip only if everything already has a full profile WITH the current
    # schema (profile_version); older profiles are re-extracted lazily.
    if all("key_skills" in (t.get("profile") or {})
           and (t.get("profile") or {}).get("profile_version")
           == config.EXTRACT_PROFILE_VERSION for t in targets):
        return idx
    extract_profiles(targets, model, progress_cb)
    idx["candidates"], idx["report"], idx["stats"] = dedup.build_candidates(idx["docs"])
    save_index(idx)
    return idx
