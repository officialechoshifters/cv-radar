"""Pass 2: detect duplicates and EN/IT (or any-language) translation pairs.

Strategy:
- Same normalized person name + different languages  -> translation pair (merge).
- Same normalized person name + same language + high text similarity -> duplicate/version.
- Different names but near-identical normalized text -> duplicate (renamed files).
"""
from collections import defaultdict
from itertools import combinations

from . import config
from .pdf_utils import jaccard, normalize_text, shingles


def normalize_name(name):
    if not name:
        return ""
    tokens = normalize_text(name, 30)
    drop = {"cv", "curriculum", "vitae", "resume", "dr", "dott", "ing", "dottore",
            "mr", "mrs", "ms", "prof", "professor", "sig"}
    toks = [t for t in tokens if t not in drop]
    return " ".join(sorted(set(toks)))


def _fingerprint(rec):
    """Precomputed shingle set for a record (cached on the record)."""
    if rec.get("_fp") is None:
        rec["_fp"] = shingles(normalize_text(rec["text"], config.MAX_FINGERPRINT_TOKENS))
    return rec["_fp"]


def _sim(a, b):
    return jaccard(_fingerprint(a), _fingerprint(b))


def _norm(r):
    return {
        "id": r["id"],
        "path": r["path"],
        "mtime": r.get("mtime", 0),
        "size": r.get("size", 0),
        "doc_type": (r.get("doc_type") or "other"),
        "name": r.get("person_name") or "",
        "norm": normalize_name(r.get("person_name") or ""),
        "lang": (r.get("language") or "").lower().strip(),
        "text": r.get("text") or "",
        "profile": r.get("profile") or {},
        "implicit": r.get("implicit_competencies") or [],
        "error": r.get("extract_error"),
        "needs_ocr": bool(r.get("needs_ocr")),
        "_fp": None,
    }


def find_groups(recs):
    """Return list of (kind, a, b) edges where kind in {"duplicate", "translation"}."""
    groups = []
    by_norm = defaultdict(list)
    for r in recs:
        if r["norm"]:
            by_norm[r["norm"]].append(r)

    for members in by_norm.values():
        if len(members) < 2:
            continue
        by_lang = defaultdict(list)
        for m in members:
            by_lang[m["lang"]].append(m)
        langs = sorted(by_lang)
        # Cross-language pairs = translation.
        for la, lb in combinations(langs, 2):
            if not la or not lb:
                continue
            for a in by_lang[la]:
                for b in by_lang[lb]:
                    groups.append(("translation", a, b))
        # Same-language pairs = duplicate/version when text is similar.
        for lang in langs:
            ms = by_lang[lang]
            if len(ms) < 2:
                continue
            for a, b in combinations(ms, 2):
                if _sim(a, b) >= config.SAME_NAME_DUP_JACCARD:
                    groups.append(("duplicate", a, b))

    # Cross-name near-duplicate scan (renamed files) for CVs only.
    used = {r["id"] for _, a, b in groups for r in (a, b)}
    rest = [r for r in recs if r["id"] not in used and r["doc_type"] == "cv"]
    for i in range(len(rest)):
        for j in range(i + 1, len(rest)):
            a, b = rest[i], rest[j]
            if a["id"] in used or b["id"] in used:
                continue
            la, lb = len(a["text"]), len(b["text"])
            if la < 80 or lb < 80:
                continue
            if abs(la - lb) / max(la, lb) > 0.2:
                continue
            if _sim(a, b) >= config.DUPLICATE_JACCARD:
                groups.append(("duplicate", a, b))
                used.add(a["id"])
                used.add(b["id"])
    return groups


def _union_find(recs, groups):
    parent = {r["id"]: r["id"] for r in recs}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for _, a, b in groups:
        union(a["id"], b["id"])
    comps = defaultdict(list)
    for r in recs:
        comps[find(r["id"])].append(r)
    return comps


def _best_of(members):
    """Keep the most recent, then the longest text."""
    return max(members, key=lambda m: (m["mtime"], len(m["text"])))


def build_candidates(records):
    """records: extracted doc dicts. Returns (candidates, report, stats)."""
    recs = [_norm(r) for r in records]
    groups = find_groups(recs)
    comps = _union_find(recs, groups)

    candidates = []
    report = []
    for members in comps.values():
        if len(members) == 1:
            candidates.append(_to_candidate(members[0], []))
            continue

        members = sorted(members, key=lambda m: (m["mtime"], len(m["text"])), reverse=True)
        langs = {m["lang"] for m in members if m["lang"]}
        is_translation = len(langs) > 1
        kind = "translation" if is_translation else "duplicate"
        keep = _best_of(members)
        files = [m["path"] for m in members]
        report.append({
            "kind": kind,
            "files": files,
            "keep": keep["path"],
            "note": "EN/IT (or other language) versions of the same person, merged into one candidate"
                    if is_translation else "Duplicate/old version of the same CV, merged into one candidate",
        })
        candidates.append(_to_candidate(keep, members))

    n_dup = sum(1 for r in report if r["kind"] == "duplicate")
    n_trans = sum(1 for r in report if r["kind"] == "translation")
    stats = {
        "documents": len(records),
        "candidates": len(candidates),
        "duplicate_groups": n_dup,
        "translation_groups": n_trans,
        "non_cv": sum(1 for c in candidates if not c["is_cv"]),
        "needs_ocr": sum(1 for c in candidates if c["needs_ocr"]),
    }
    return candidates, report, stats


def _to_candidate(keep, members):
    """Build a single candidate from a kept doc (+ optional merged members)."""
    if members:
        other_texts = []
        for m in members:
            if m["id"] != keep["id"] and m["text"] and m["lang"] and m["lang"] != keep["lang"]:
                other_texts.append(f"\n\n[{m['lang'].upper()} VERSION - {m['path']}]\n{m['text']}")
        text = keep["text"] + "".join(other_texts)
        files = [m["path"] for m in members]
        lang = keep["lang"] if len({m["lang"] for m in members if m["lang"]}) <= 1 else "multilingual"
    else:
        text = keep["text"]
        files = [keep["path"]]
        lang = keep["lang"]
    is_cv = any(m["doc_type"] == "cv" for m in members) if members else (keep["doc_type"] == "cv")
    return {
        "id": keep["id"],
        "name": keep["name"] or keep["path"],
        "language": lang,
        "doc_type": "cv" if is_cv else keep["doc_type"],
        "is_cv": is_cv,
        "files": files,
        "text": text,
        "profile": keep["profile"],
        "implicit": keep["implicit"],
        "needs_ocr": keep["needs_ocr"],
        "error": keep["error"],
    }
