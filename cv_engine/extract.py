"""Pass 1: classify each document and extract a structured profile via Ollama."""
from . import config
from .ollama_client import chat_json

SYSTEM = """You are an expert executive-search CV analyst. You read CVs, cover letters and documents from high-value interim-manager candidates and extract structured, factual profiles. You never invent facts. Implicit competencies are inferences clearly supported by the text, each with a one-line justification.

Answer ONLY with a single valid JSON object, no commentary."""

USER_TEMPLATE = """Below are {n} documents from an executive interim-management recruiter's database. Each document is preceded by its id in square brackets, e.g. [DOC_7].

You are a meticulous executive-search analyst. For EACH document extract a rich, precise, factual profile.

SEARCH THE WHOLE TEXT before writing that something is missing: information is often in headers, footers, logos, compact tables, different fonts or languages. A field is missing ONLY if it appears nowhere in the text. In particular, EDUCATION is almost always present in a CV (degree, university, graduation year) — it may be in a different font, a header/footer or a short section, but it is there: extract it. LANGUAGES are likewise almost always listed — often in a compact section at the top or bottom, in a header/footer or a different font (e.g. "Lingue: Italiano madrelingua, Inglese C1", "Languages: French (C2)"): extract EVERY language with its level into languages_spoken; never leave it empty when the text lists languages. Never write "Not stated" or "Not present" when the information exists.

For EACH document output one entry in a top-level JSON array named "documents", using EXACTLY these fields:
- "id": the document id as given
- "doc_type": "cv" | "cover_letter" | "other"  (cv = curriculum vitae/resume of a person; cover_letter = a letter of presentation only; other = anything that is not a CV or a cover letter, e.g. reports, presentations, bank statements, equity research)
- "person_name": the person's full name if identifiable, else ""
- "language": main language of the document, lowercase, e.g. "italian", "english", "french"
- "current_title": most senior current or last role title, else ""
- "current_company": the current (or last) employer's name, else ""
- "seniority": one of "C-level" | "Director" | "Senior Manager" | "Manager" | "Specialist" | "Unknown"
- "years_experience": estimated total years of professional experience (integer, 0 if not derivable)
- "industries": array of industries the person has worked in (max 10)
- "key_skills": array of concrete skills or competences (max 20)
- "languages_spoken": array of objects {{"language": str, "level": str}} with levels basic/intermediate/fluent/native (max 10)
- "education": array of objects {{"degree": str, "field": str, "institution": str, "year": str}} (max 8)
- "certifications": array of professional certifications, e.g. "CFA", "PMP", "CAIA", "CPA" (max 8)
- "work_history": array of objects {{"company": str, "title": str, "start": "YYYY" or "YYYY-MM" or "", "end": "YYYY" or "YYYY-MM" or "present", "years": number (round to 0.5), "company_type": one of "multinational" | "large" | "sme" | "startup" | "consulting" | "unknown", "industry": str, "leadership_scope": str, "achievements": str}} - one entry per role, newest first. Extract the company name and the time spent in EVERY role you can see (max 15)
- "achievements": array of notable achievements, keep quantitative details (max 10)
- "interim_experience": true or false - has the person worked as interim manager, consultant, or on short-term / turnaround mandates?
- "leadership_scope": one line describing leadership scope, e.g. "managed 300 people across 4 countries; P&L EUR 50m", else ""
- "company_experience": object with "management_consulting", "multinational" and "sme", each 0 or 1 - 1 if the person has EVER worked in that type of company (a management-consulting firm; a multinational / large structured group; a small or medium enterprise)
- "implicit_competencies": array of max {implicit_max} objects {{"competency": str, "justification": str}} - competences NOT explicitly written in the CV but clearly implied by achievements or roles (e.g. "led an ERP implementation" implies "process analysis"). Only include solid inferences, each justified in one line.
- "contact": object with "email", "phone" and "location" ("" if absent)

The documents may be in Italian, French, English or other languages. Write free text fields (person_name, titles, achievements, justifications, education) in the language of the document, but keep the fixed field names given.

Documents:
{block}"""


IDENTITY_SYSTEM = """You are an expert CV analyst. You only identify WHO each document belongs to and its language - never any other detail, never any analysis. Answer ONLY with a single valid JSON object, no commentary."""

IDENTITY_USER_TEMPLATE = """Below are {n} documents from an executive interim-management recruiter's database. Each document is preceded by its id in square brackets, e.g. [DOC_7].

For EACH document output one entry in a top-level JSON array named "documents", using EXACTLY these fields:
- "id": the document id as given
- "doc_type": "cv" | "cover_letter" | "other"  (cv = curriculum vitae/resume of a person; cover_letter = a letter of presentation only; other = anything that is not a CV or a cover letter)
- "person_name": the person's full name if identifiable, else ""
- "language": main language of the document, lowercase, e.g. "italian", "english", "french"
- "current_title": most senior current or last role title (max 8 words), else ""

Keep every answer short. Write names and titles in the language of the document.

Documents:
{block}"""


def build_block(docs):
    """docs: list of (doc_id, truncated_text)."""
    parts = []
    for doc_id, text in docs:
        parts.append(f"[{doc_id}]\n{text}")
    return "\n\n---\n\n".join(parts)


def _window(text):
    """Whole-document reading window for full-profile extraction.

    The collector reads the ENTIRE document so nothing is missed: education,
    certifications, contact and recent roles can sit anywhere in a CV (last
    pages, different fonts, headers/footers). The only exception is a
    pathological over-cap scan (rare multi-hundred-KB file) which falls back to
    a head + tail window with a marker, so it still fits the model's context.
    """
    text = (text or "").strip()
    cap = config.EXTRACT_MAX_DOC_CHARS
    if len(text) <= cap:
        return text  # the whole document
    head, tail = config.EXTRACT_HEAD_CHARS, config.EXTRACT_TAIL_CHARS
    return text[:head] + "\n\n[... middle omitted ...]\n\n" + text[-tail:]


def extract_batch(docs, model):
    """One LLM call for a batch of (doc_id, text) tuples."""
    user = USER_TEMPLATE.format(
        n=len(docs),
        block=build_block(docs),
        implicit_max=config.EXTRACT_IMPLICIT_MAX,
    )
    data = chat_json(SYSTEM, user, model,
                     num_ctx=config.EXTRACT_NUM_CTX,
                     max_output_tokens=config.EXTRACT_MAX_OUTPUT_TOKENS,
                     timeout=config.EXTRACT_TIMEOUT,
                     keep_alive=config.KEEP_ALIVE)
    entries = data.get("documents") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError("Model output did not contain a 'documents' array")
    return entries


def extract_all(records, model, progress_cb=None):
    """Run extraction over all records (in place) with batching + per-doc retry.

    `records` are dicts with at least: id, path, text, error, mtime, size.
    Filled fields: doc_type, person_name, language, profile fields,
    implicit_competencies, contact, needs_ocr.
    """
    pending = []
    for r in records:
        text = (r.get("text") or "").strip()
        if not text or r.get("error"):
            # Nothing for the LLM to read.
            r["doc_type"] = "other"
            r["person_name"] = ""
            r["language"] = ""
            r["profile"] = {}
            r["implicit_competencies"] = []
            r["contact"] = {}
            r["needs_ocr"] = (not text) and not r.get("error")
            continue
        pending.append(r)

    # Build batches by accumulated characters.
    batches = []
    current, total = [], 0
    for r in pending:
        t = _window(r.get("text"))
        if total + len(t) > config.EXTRACT_BATCH_CHARS and current:
            batches.append(current)
            current, total = [], 0
        current.append((r["id"], t))
        total += len(t)
    if current:
        batches.append(current)

    done = set()
    for bi, batch in enumerate(batches):
        if progress_cb:
            progress_cb(bi, len(batches), f"Extracting profiles (batch {bi + 1}/{len(batches)})")
        try:
            entries = extract_batch(batch, model)
        except Exception:
            entries = []
        by_id = {str(e.get("id")): e for e in entries if isinstance(e, dict)}
        # Retry any missing documents individually.
        for doc_id, _ in batch:
            if doc_id in by_id:
                _merge_into_record(by_id[doc_id], _find_record(pending, doc_id))
                done.add(doc_id)
            else:
                try:
                    entries2 = extract_batch([(doc_id, _window(_find_record(pending, doc_id)["text"]))], model)
                    if entries2 and isinstance(entries2[0], dict):
                        _merge_into_record(entries2[0], _find_record(pending, doc_id))
                        done.add(doc_id)
                except Exception:
                    _mark_failed(_find_record(pending, doc_id))

    for r in pending:
        if r["id"] not in done and not r.get("needs_ocr"):
            _mark_failed(r)
    return records


def _find_record(records, doc_id):
    for r in records:
        if r["id"] == doc_id:
            return r
    raise KeyError(doc_id)


def _merge_into_record(entry, record):
    profile = {
        "profile_version": config.EXTRACT_PROFILE_VERSION,
        "current_title": entry.get("current_title", ""),
        "current_company": entry.get("current_company", ""),
        "seniority": entry.get("seniority", "Unknown"),
        "years_experience": entry.get("years_experience", 0),
        "industries": entry.get("industries", []),
        "key_skills": entry.get("key_skills", []),
        "languages_spoken": entry.get("languages_spoken", []),
        "education": entry.get("education", []),
        "certifications": entry.get("certifications", []),
        "work_history": entry.get("work_history", []),
        "achievements": entry.get("achievements", []),
        "interim_experience": bool(entry.get("interim_experience")),
        "leadership_scope": entry.get("leadership_scope", ""),
        "company_experience": entry.get("company_experience") or {},
    }
    record["doc_type"] = entry.get("doc_type", "other")
    record["person_name"] = entry.get("person_name", "")
    record["language"] = entry.get("language", "")
    record["profile"] = profile
    record["implicit_competencies"] = entry.get("implicit_competencies", []) or []
    record["contact"] = entry.get("contact", {}) or {}
    record["needs_ocr"] = False


def _mark_failed(record):
    record["doc_type"] = "other"
    record["person_name"] = record.get("person_name") or ""
    record["profile"] = record.get("profile") or {}
    record["implicit_competencies"] = record.get("implicit_competencies") or []
    record["contact"] = record.get("contact") or {}
    record["extract_error"] = "LLM extraction failed"


# ---------------------------------------------------------------------------
# Fast identity pass + parallel shortlist profiles (two-stage pipeline)
# ---------------------------------------------------------------------------
def _char_batches(items, max_doc_chars, batch_chars):
    """Group (id, text) items into batches by accumulated chars."""
    batches = []
    current, total = [], 0
    for r in items:
        t = (r["text"] or "")[:max_doc_chars]
        if total + len(t) > batch_chars and current:
            batches.append(current)
            current, total = [], 0
        current.append((r["id"], t))
        total += len(t)
    if current:
        batches.append(current)
    return batches


def _run_batches(batches, call, model, progress_cb, concurrency, label,
                 checkpoint_cb=None):
    """Run `call(batch, model) -> {id: entry}` over batches in a thread pool.

    Returns the merged {id: entry} map. Individual batch failures are skipped
    (the caller decides what a missing id means). checkpoint_cb(), if given, is
    invoked after each batch completes so the caller can persist progress.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    total = len(batches)
    results = {}
    if concurrency <= 1 or total <= 1:
        for i, b in enumerate(batches):
            if progress_cb:
                progress_cb(i, total, f"{label} (batch {i + 1}/{total})")
            try:
                results.update(call(b, model))
            except Exception:
                pass
            if checkpoint_cb:
                checkpoint_cb()
    else:
        done = 0
        with ThreadPoolExecutor(max_workers=concurrency) as ex:
            futs = {ex.submit(call, b, model): i for i, b in enumerate(batches)}
            for f in as_completed(futs):
                try:
                    results.update(f.result())
                except Exception:
                    pass
                done += 1
                if progress_cb:
                    progress_cb(done, total,
                                f"{label} (batch {done}/{total}, parallel)")
                if checkpoint_cb:
                    checkpoint_cb()
    return results


def _identity_batch(batch, model):
    user = IDENTITY_USER_TEMPLATE.format(n=len(batch), block=build_block(batch))
    data = chat_json(IDENTITY_SYSTEM, user, model,
                     timeout=config.IDENTITY_TIMEOUT,
                     keep_alive=config.KEEP_ALIVE)
    entries = data.get("documents") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError("Model output did not contain a 'documents' array")
    return {str(e.get("id")): e for e in entries if isinstance(e, dict)}


def _apply_identity(record, entry):
    """Copy the identity fields of one model entry onto a record."""
    record["doc_type"] = entry.get("doc_type") or "other"
    record["person_name"] = entry.get("person_name") or ""
    record["language"] = entry.get("language") or ""
    record["profile"] = {"current_title": entry.get("current_title") or ""}


def extract_identity_all(records, model, progress_cb=None, concurrency=None,
                         checkpoint_cb=None):
    """Fast pass: fill doc_type / person_name / language / current_title only.

    Output per document is tiny (~30 tokens vs ~500 for a full profile), so the
    whole pool costs minutes instead of hours. Runs batched calls in parallel
    and applies each batch's results immediately, so a checkpoint_cb can
    persist progress batch-by-batch (interrupted builds resume).
    """
    concurrency = concurrency or config.IDENTITY_CONCURRENCY
    pending = [r for r in records
               if (r.get("text") or "").strip() and not r.get("error")]
    by_id = {r["id"]: r for r in pending}
    batches = _char_batches(pending, config.IDENTITY_MAX_DOC_CHARS,
                            config.IDENTITY_BATCH_CHARS)

    def apply_batch(batch, model):
        entries = _identity_batch(batch, model)
        for doc_id, e in entries.items():
            r = by_id.get(doc_id)
            if r is not None:
                _apply_identity(r, e)
        return entries

    _run_batches(batches, apply_batch, model, progress_cb, concurrency,
                 "Identifying people & languages", checkpoint_cb=checkpoint_cb)

    # Per-doc fallback: a batch that stalled and timed out would otherwise leave
    # its docs untyped and the final loop would downgrade real CVs to "other",
    # silently dropping them from the candidate pool. Retry each such doc alone.
    for r in pending:
        if "doc_type" in r:
            continue
        try:
            entries = _identity_batch(
                [(r["id"], (r["text"] or "")[:config.IDENTITY_MAX_DOC_CHARS])],
                model)
            e = entries.get(r["id"])
            if e:
                _apply_identity(r, e)
            if checkpoint_cb:
                checkpoint_cb()  # keep the checkpoint advancing during rescues
        except Exception:
            pass  # keep default "other" below; an OCR'd/re-typed doc is retried

    # Give every other record a consistent shape (empty/unreadable docs are
    # flagged needs_ocr so the index stats stay truthful).
    for r in records:
        if "doc_type" in r:
            continue
        r.setdefault("doc_type", "other")
        r.setdefault("person_name", "")
        r.setdefault("language", "")
        r["profile"] = r.get("profile") or {}
        if not (r.get("text") or "").strip() and not r.get("error"):
            r["needs_ocr"] = True
    return records


def _profile_batch(batch, model):
    entries = extract_batch(batch, model)
    return {str(e.get("id")): e for e in entries if isinstance(e, dict)}


def extract_profiles(records, model, progress_cb=None, concurrency=None):
    """Full structured profile extraction for a shortlist (parallel, 1 doc/call).

    Only runs for documents that do not already have a full profile. Records
    are updated in place.
    """
    concurrency = concurrency or config.PROFILE_CONCURRENCY
    pending = [r for r in records
               if (r.get("text") or "").strip() and not r.get("error")]
    todo = []
    for r in pending:
        prof = r.get("profile") or {}
        if ("key_skills" in prof
                and prof.get("profile_version") == config.EXTRACT_PROFILE_VERSION):
            continue  # already enriched with the current schema
        todo.append((r["id"], _window(r.get("text"))))
    batches = [[t] for t in todo]
    results = _run_batches(batches, _profile_batch, model, progress_cb,
                           concurrency, "Extracting detailed profiles")
    for r in pending:
        e = results.get(r["id"])
        if e:
            _merge_into_record(e, r)
    return records
