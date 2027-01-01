"""Pass 3: score candidates against criteria and rank worst-to-best.

Ranking math (per the recruiter's spec):
- Essential count dominates: one more essential beats any number of non-essentials.
- Important = 3 points, Nice-to-have = 1 point (3 nice-to-haves ~ 1 important).
- Final order: essentials_met DESC, then weighted DESC, then overall_fit DESC, then company_score DESC.

Each criterion verdict now carries a percentage score (0-100%) plus a short
comment on what the candidate actually did (e.g. "C2", "5 years in retail
(Safilo)"). For quantifiable skills the brief may specify a minimum (below it
-> 0%, above it scaled up to 100%) or a maximum (at/above it -> 100%, below
it proportional).
"""
import re

from . import config
from .ollama_client import chat_json

SYSTEM = """You are an expert executive-search consultant who ranks interim-manager candidates against a client brief. You judge evidence strictly, quote the CV, and never invent facts. Answer ONLY with a single valid JSON object, no commentary."""

USER_TEMPLATE = """You must evaluate {n} candidates against brief-derived criteria.

CRITERIA (E = essential must-have, I = important, N = nice-to-have; 3 nice-to-haves are worth about 1 important):
{criteria_block}

For EACH candidate judge EVERY criterion with a PERCENTAGE SCORE (0-100%) and a short COMMENT:
- "score": 0-100 integer percentage. Use the full scale — the distribution across candidates should be spread, not clustered:
  * 0% = the skill is missing entirely, or the candidate is below the required minimum.
  * 10-20% = a weak or incidental trace (mentioned once, no depth, no duration).
  * 25-40% = partial: real but limited experience with clear gaps in depth, duration, seniority or industry fit.
  * 50-60% = solidly meets the requirement: credible, relevant experience of reasonable depth and duration. This is the DEFAULT for a candidate who genuinely has the skill.
  * 70-80% = strong: clearly above the requirement — more depth, longer tenure, more seniority, closer industry match than typical.
  * 85-100% = EXCEPTIONAL and rare: only for the very best candidates in this batch on that criterion — long, senior, directly on-target experience with measurable impact.
  * CALIBRATE THE WHOLE BATCH: scores should spread across the full 0-100% range. The median should land around 50-60%. At most ~10% of your scores may be 85%+ — if more, you are inflating: demote the weakest high scores. When in doubt, score 50-60, not 80+. A realistic batch visibly spans from 0% to ~90% with very few 100%.
- "comment": 2-10 words in {brief_language} stating what the candidate actually did or has, e.g. "C2", "5 years in retail (Safilo)", "MBA Bocconi", or "Not present" when the skill is completely missing (score must be 0).
- "met": 1 if the candidate meets the criterion (score >= 50%) AND the evidence is solid and unambiguous; 0 otherwise. For essentials be strict: partial, uncertain or borderline evidence counts as 0 even at score 50%.
- Quantifiable thresholds (only for criteria tagged "(minimum: ...)" or "(maximum: ...)" in the criteria list):
  * MINIMUM (e.g. at least B2 English, 10+ years): below the minimum -> score 0% (met 0) regardless of partial evidence. At the minimum -> 50%. The further above the minimum, the higher, up to 100% at the top of the scale (e.g. min B2: B2=50%, C1=75%, C2=100%).
  * MAXIMUM (e.g. max 5 years, no more than C1): at or above the maximum -> 100% (met 1); exceeding the maximum is fine, it still gets 100%. Below the maximum -> score proportional to how close the value is to the maximum (e.g. max 5 years: 1 yr ~ 20%, 2.5 yrs ~ 50%, 4 yrs ~ 80%). Missing entirely -> 0%.
- LANGUAGE criteria (e.g. "Languages: French", "Italian fluency"): score > 0 ONLY if that language is explicitly listed in a languages/language section of the CV with a proficiency level (e.g. "Languages: Italian native, English C1", "Lingue: Francese B2"). Working in a country, for a company headquartered there, dealing with its tax authority, or at a foreign subsidiary is NOT evidence of speaking its language. If the language is not explicitly listed with a level, score 0, met 0, comment "Not present", evidence "Not stated".
- Use BOTH what the CV states explicitly AND its implied competences.
- "evidence" MUST be a verbatim quote from the candidate text (in its original language) supporting the score: no paraphrases, no reconstructions. If you cannot find a verbatim phrase that supports a positive score, the score must be 0 and evidence "Not stated". Never write "Not stated" while giving a positive score, and never invent a quote that is not in the text.
- "evidence": quote the exact supporting phrase from the candidate text (in its original language). Search the WHOLE text before writing "Not stated": facts are often set in a different font, a header/footer, a logo or a compact section. This matters most for EDUCATION - a degree, university and graduation year are almost always present (e.g. "MBA Bocconi", "Laurea in Economia", "BSc"), so only write "Not present"/"Not stated" for education if no degree or institution appears anywhere in the text. Never miss a present fact; never invent an absent one.
- Weigh each skill by WHERE and HOW LONG it was applied, not just whether it is mentioned: company size and type (multinational / large structured group vs SME vs small firm), industry, seniority of the role and duration in years. Equal years of finance in automotive outweighs fashion or pharma (attention to detail); CEO of a multinational counts for more than CEO of a small company; longer tenure in the target industry scores higher. Put company name and years in comment and evidence (e.g. "8 yrs FP&A at Stellantis", "CFO of a 40-person plant").
- "company_experience": for EACH candidate also output: {{"management_consulting": 0 or 1, "multinational": 0 or 1, "sme": 0 or 1}} - 1 if the candidate demonstrably worked in that setting (a management-consulting firm or consulting mandate; a multinational / large structured group; a small or medium enterprise), else 0. Base it only on explicit companies, industries and roles.
- "company_comment": 2-10 words in {brief_language} summarising the company landscape, e.g. "15 yrs MNC (Stellantis, P&G) · 4 yrs SME · 2 yrs McKinsey".
- "summary_reason": 2-3 sentences, written in {brief_language}, explaining the candidate's fit and where they fall short.
- "strengths": up to 3 short strengths tied to the brief.
- "risks": up to 2 concerns (e.g. missing seniority, no French, no interim experience).
- "overall_fit": integer 1-10 — calibrate strictly too: 10 is exceptional (reserve for the top ~10% of the batch), 9 is excellent, 7-8 is solid, 5-6 partial, below 5 weak. Avoid clustering at 9-10; a realistic batch spreads from ~4 to ~9.

Return JSON (put overall_fit, summary_reason, strengths, risks and company_experience INSIDE each entry, never at the top level): {{"scores": [{{"id": str, "criteria": {{"E1": {{"met": 0 or 1, "score": 0-100, "comment": "...", "evidence": "..."}}}}, "overall_fit": integer 1-10, "summary_reason": "...", "strengths": [...], "risks": [...], "company_experience": {{"management_consulting": 0 or 1, "multinational": 0 or 1, "sme": 0 or 1}}}}, ...]}}

CANDIDATES (id [language] then text):
{block}"""


def criteria_block(criteria):
    lines = []
    for key, prefix in (("essential", "E"), ("important", "I"), ("nice_to_have", "N")):
        for i, c in enumerate(criteria.get(key) or [], 1):
            cid = c.get("id") or f"{prefix}{i}"
            line = f"- [{cid}] {c.get('label', '')}: {c.get('description', '')}"
            if c.get("min_value"):
                line += f" (minimum: {c['min_value']})"
            if c.get("max_value"):
                line += f" (maximum: {c['max_value']})"
            lines.append(line)
    return "\n".join(lines)


def _expected_criteria(criteria):
    """All criterion ids (E/I/N) the model must return a verdict for."""
    out = []
    for key in ("essential", "important", "nice_to_have"):
        for c in criteria.get(key) or []:
            if c.get("id"):
                out.append(c["id"])
    return out


# ---------------------------------------------------------------------------
# Language-verdict grounding (anti-hallucination guard)
#
# The scoring model repeatedly invents language skills: it gave "French" to a
# candidate whose CV says only "Italian Native - English Proficient" (quoting
# "French Proficient" verbatim from thin air), inferred fluency from working
# at a French company / with the French tax authority ("French group LVMH" ->
# French 100), and scored positive while writing evidence "Not stated" dozens
# of times per run. The prompt rules above reduce this; the deterministic
# guards below make it impossible: a positive language score must be backed by
# the candidate's own text (a language name near a language keyword) or by the
# extracted profile's languages_spoken, and any verdict whose evidence admits
# absence while scoring positive is zeroed (self-contradiction).
# ---------------------------------------------------------------------------

_LANG_TERMS = {
    "french": re.compile(r"\b(?:french|fran[çc]ais|francese|franz[oö]sisch)\b", re.I),
    "italian": re.compile(r"\b(?:italian|italiano|italien|itali[aä]ns?ch)\b", re.I),
    "english": re.compile(r"\b(?:english|inglese|anglais|englisch)\b", re.I),
    "german": re.compile(r"\b(?:german|deutsch|tedesco|allemand|alem[aá]n)\b", re.I),
    "spanish": re.compile(r"\b(?:spanish|espa[nñ]ol|spagnolo|espagnol)\b", re.I),
    "portuguese": re.compile(r"\b(?:portuguese|portugu[eê]s|portoghese)\b", re.I),
    "dutch": re.compile(r"\b(?:dutch|nederlands|olandese|n[eé]erlandais)\b", re.I),
    "chinese": re.compile(r"\b(?:chinese|mandarin|cinese|chinois)\b", re.I),
    "japanese": re.compile(r"\b(?:japanese|giapponese|japonais)\b", re.I),
    "arabic": re.compile(r"\b(?:arabic|arabo|arabe)\b", re.I),
    "russian": re.compile(r"\b(?:russian|russo|russe)\b", re.I),
    "polish": re.compile(r"\b(?:polish|polacco|polonais)\b", re.I),
    "hungarian": re.compile(r"\b(?:hungarian|ungherese|hongrois)\b", re.I),
    "romanian": re.compile(r"\b(?:romanian|rumeno|roumain)\b", re.I),
    "greek": re.compile(r"\b(?:greek|greco|grec)\b", re.I),
    "turkish": re.compile(r"\b(?:turkish|turco|turc)\b", re.I),
    "swedish": re.compile(r"\b(?:swedish|svedese|su[eé]dois)\b", re.I),
    "norwegian": re.compile(r"\b(?:norwegian|norvegese|norv[eé]gien)\b", re.I),
    "danish": re.compile(r"\b(?:danish|danese|danois)\b", re.I),
    "finnish": re.compile(r"\b(?:finnish|finlandese|finnois)\b", re.I),
    "czech": re.compile(r"\b(?:czech|ceco|tch[eè]que)\b", re.I),
    "korean": re.compile(r"\b(?:korean|coreano|cor[eé]en)\b", re.I),
    "hindi": re.compile(r"\b(?:hindi)\b", re.I),
}

# Keywords that mark a language mention as an actual language claim (a
# languages section) rather than a country/company reference. Includes skill
# phrasings ("reading and writing"), CEFR levels and common exam names, in
# the languages the CVs are written in (EN/IT/FR/DE/ES).
_LANG_CONTEXT = re.compile(
    r"\b(?:language|languages|lingue?|langues?|fluent|fluently|fluente|"
    r"fluentemente|native|mother\s*tongue|proficien\w*|speak\w*|spoken|"
    r"read\w*|writ\w*|listening|parlato|parlata|parl[eé]|parl[eé]e|courant|"
    r"courante|[ée]crit|[ée]crite|lecture|scritto|scritta|lettura|scrittura|"
    r"compren\w*|niveau|level|bilingue|bilingual|madrelingua|maternel\w*|"
    r"C1|C2|B2|B1|A2|A1|TOEFL|IELTS|DELF|DALF|CAE|FCE)\b", re.I)

# Evidence strings that admit the fact is absent while (illegitimately) a
# positive score was given — a self-contradiction the model sometimes emits.
_ABSENT_EVIDENCE = re.compile(
    r"\bnot (?:stated|present|mentioned|found|listed)\b|\babsent\b|"
    r"\bnon (?:indicato|presente|menzionato)\b|n[ée]ant|non mentionn[ée]", re.I)

# A description is about language only if it says so within its first words
# ("Fluency in French", "French language proficiency", "Speaks B2 English").
_LANG_CLAIM = re.compile(
    r"\b(?:language|fluen\w*|proficien\w*|speak\w*|parl\w*|langue|lingua|"
    r"madrelingua|linguistic)\b", re.I)

# Clause boundaries: a keyword and a language name separated by one of these
# belong to different statements (e.g. "English Proficient. CFO responsible
# for the French tax authorities" — the period keeps "Proficient" from
# vouching for "French"). Colons and semicolons are NOT boundaries, because
# "Languages: Italian; French" is a real list format.
_CLAUSE_BOUNDARY = re.compile(r"\.|\n|\r|\u2022|\u00b7|\|")


def _languages_in_criterion(c):
    """Canonical language names a criterion explicitly asks for, or [] ."""
    label = c.get("label") or ""
    desc = c.get("description") or ""
    found = [name for name, rx in _LANG_TERMS.items() if rx.search(label)]
    if not found:
        head = desc[:100]
        if _LANG_CLAIM.search(head):
            found = [name for name, rx in _LANG_TERMS.items() if rx.search(head)]
    return found


def _language_criteria(criteria):
    """Map criterion id -> [canonical language names] for language criteria."""
    out = {}
    for key in ("essential", "important", "nice_to_have"):
        for c in criteria.get(key) or []:
            cid = c.get("id")
            langs = _languages_in_criterion(c)
            if cid and langs:
                out[cid] = langs
    return out


def _is_language_claim(text, m):
    """True if the language word at match m is a genuine language claim.

    The language name must sit within ~30 chars of a language keyword
    ("language(s)", "fluent", a CEFR level, ...) with no clause boundary
    between them — i.e. they belong to the same phrase. This is what separates
    "Languages: French (C2)" / "Lingue: Italiano, Francese" from "...for the
    French tax authorities" or "LVMH France": the country/company mentions
    have no language keyword in their own clause.
    """
    s, e = m.start(), m.end()
    lo, hi = max(0, s - 60), min(len(text), e + 60)
    for kw in _LANG_CONTEXT.finditer(text[lo:hi]):
        kw_start, kw_end = kw.start() + lo, kw.end() + lo
        between = text[kw_end:s] if kw_start <= s else text[e:kw_start]
        if len(between) <= 30 and not _CLAUSE_BOUNDARY.search(between):
            return True
    return False


def _zero(v):
    v["score"] = 0
    v["met"] = 0
    v["comment"] = "Not present"
    v["evidence"] = "Not stated"


def _language_claimed(text, profile_langs, langs):
    """True if any of the canonical language names in `langs` is actually
    claimed: listed in the extracted profile's languages_spoken, or present in
    the raw text with a language keyword in the same clause."""
    rxs = [_LANG_TERMS[name] for name in langs]
    if any(any(rx.search(nm) for rx in rxs) for nm in profile_langs):
        return True
    return any(_is_language_claim(text, m)
               for rx in rxs for m in rx.finditer(text))


def _ground_verdicts(c, s, lang_crit):
    """Zero out verdicts the candidate text cannot support (anti-hallucination).

    Runs while the full candidate text is still in memory. Two deterministic
    guards on top of the LLM's output:
    1. A language criterion may only score above 0 if the language is actually
       claimed: in the extracted profile's languages_spoken, or in the raw text
       with a language keyword nearby (a languages section). "French tax
       authorities" or "LVMH France" are NOT language claims. This kills both
       fabricated quotes ("French Proficient" for someone who lists only
       Italian+English) and proficiency inferred from countries/companies.
    2. For non-language criteria, a verdict whose evidence explicitly admits
       absence ("Not stated", "Not present", ...) but carries a positive
       score is a self-contradiction: per the rubric a positive score requires
       a supporting quote, so the model's own admission is authoritative and
       the score is zeroed.
    """
    crit = s.get("criteria")
    if not isinstance(crit, dict):
        return
    text = c.get("text") or ""
    profile = c.get("profile") or {}
    profile_langs = [str(l.get("language") or "").lower()
                     for l in profile.get("languages_spoken") or []]
    for cid, v in crit.items():
        if not isinstance(v, dict):
            continue
        langs = lang_crit.get(cid)
        if langs:
            if (v.get("score") or 0) > 0 \
                    and not _language_claimed(text, profile_langs, langs):
                _zero(v)
        elif _ABSENT_EVIDENCE.search(str(v.get("evidence") or "")) \
                and (v.get("score") or 0) > 0:
            _zero(v)


def _score_window(text):
    """Whole-document reading window for scoring (mirrors extract._window).

    Skill scores and the company /3 must be judged on the full CV, not a
    truncated head: education, certifications, contact and recent roles can sit
    anywhere. Only a pathological over-cap scan falls back to a head + tail
    window so a batch of two candidates still fits the 32k context.
    """
    text = (text or "").strip()
    cap = config.SCORE_MAX_DOC_CHARS
    if len(text) <= cap:
        return text  # the whole document
    head, tail = config.EXTRACT_HEAD_CHARS, config.EXTRACT_TAIL_CHARS
    return text[:head] + "\n\n[... middle omitted ...]\n\n" + text[-tail:]


def build_block(candidates, budget):
    parts = []
    for c in candidates:
        text = _score_window(c.get("text"))[:budget]
        parts.append(f"[{c['id']}] [{c.get('language', '?')}] {c.get('name', '')}\n{text}")
    return "\n\n---\n\n".join(parts)


def score_batch(candidates, criteria, model):
    user = USER_TEMPLATE.format(
        n=len(candidates),
        criteria_block=criteria_block(criteria),
        brief_language=criteria.get("brief_language", "english"),
        block=build_block(candidates, config.SCORE_MAX_DOC_CHARS),
    )
    data = chat_json(SYSTEM, user, model,
                     timeout=config.SCORE_TIMEOUT, keep_alive=config.KEEP_ALIVE,
                     num_ctx=config.SCORE_NUM_CTX,
                     max_output_tokens=config.SCORE_MAX_OUTPUT_TOKENS)
    scores = data.get("scores") if isinstance(data, dict) else data
    if not isinstance(scores, list):
        raise ValueError("Model output did not contain a 'scores' array")
    entries = [s for s in scores if isinstance(s, dict)]
    # The model sometimes emits the per-candidate tail fields (overall_fit /
    # summary_reason / strengths / risks) at the TOP level of the response
    # instead of inside each entry — live runs showed it in ~80% of calls, and
    # the tail-key guard below then misread every valid response as truncation,
    # so ~3/4 of candidates scored 0%. For a single-entry response the
    # top-level tail unambiguously belongs to that candidate, so fold it in.
    # (Multi-entry responses must follow the template; if they don't, the
    # guard below retries each candidate alone, whose single-entry response
    # this branch normalizes.)
    if isinstance(data, dict) and len(entries) == 1:
        for _k in ("overall_fit", "summary_reason", "strengths", "risks",
                   "company_experience", "company_comment"):
            if _k in data and _k not in entries[0]:
                entries[0][_k] = data[_k]
    by_id = {s.get("id"): s for s in entries}
    expected = _expected_criteria(criteria)
    for c in candidates:
        s = by_id.get(c["id"])
        # Truncated model output can parse as valid JSON while silently dropping
        # the per-candidate tail (overall_fit / reason / strengths / risks) — the
        # criteria map survives, so it cannot be the guard. Treat missing tail
        # fields as a failure so _score_batch_work retries the candidate alone
        # (a single candidate's output fits comfortably in the 32k window).
        if not isinstance(s, dict):
            raise ValueError(f"Scoring returned no entry for {c['id']}")
        # Truncation DROPS the tail keys entirely (rank_candidates already guards
        # against null values, which the model emits legitimately) — so test key
        # presence, not null checks, to avoid false positives.
        if not isinstance(s.get("criteria"), dict) or "overall_fit" not in s \
                or "summary_reason" not in s:
            raise ValueError(f"Scoring returned a truncated entry for {c['id']}")
        # The model can also drop whole sections of the verdict map (live run:
        # a 2-candidate batch came back with ONLY the essential criteria for
        # both candidates, so the Excel showed 0/7 important with empty comment
        # cells). Every expected criterion must be present — anything less is a
        # failed (truncated) entry and gets retried alone by _score_batch_work.
        missing = [cid for cid in expected if cid not in s["criteria"]]
        if missing:
            raise ValueError(f"Scoring returned an incomplete entry for {c['id']} "
                             f"(missing criteria: {', '.join(missing)})")
    return [by_id.get(c["id"]) for c in candidates]


def _score_batch_work(batch, criteria, model):
    """Score one batch, retrying failed members individually. No callbacks."""
    lang_crit = _language_criteria(criteria)
    try:
        scores = score_batch(batch, criteria, model)
    except Exception:
        scores = [None] * len(batch)
    merged = []
    for c, s in zip(batch, scores):
        if s is None:
            try:
                s = score_batch([c], criteria, model)[0]
            except Exception:
                s = None
        # Any non-dict here (None from a retry, or a malformed model value at
        # batch level) would crash _merge on .get after a long run — guard all.
        if not isinstance(s, dict):
            s = {"criteria": {}, "overall_fit": 0,
                 "summary_reason": "Scoring failed for this candidate.",
                 "strengths": [], "risks": [], "company_experience": {},
                 "company_comment": ""}
        m = _merge(c, s)
        # If a retry still dropped criteria, write them explicitly as not
        # present instead of leaving the candidate's row silently incomplete
        # in the Excel (observed: 0/7 important with empty comment cells).
        _fill_missing_criteria(m, criteria)
        # Anti-hallucination: zero language scores the CV cannot support
        # (e.g. "French" inferred from a French company), and self-
        # contradictions (positive score + evidence "Not stated").
        _ground_verdicts(c, m, lang_crit)
        merged.append(m)
    return merged


def _fill_missing_criteria(s, criteria):
    """Insert explicit 'not present' verdicts for criteria the model omitted.

    The model occasionally drops whole sections of the verdict map (live run:
    a 2-candidate batch returned only the essential criteria for both, so the
    Excel showed 0/7 important with empty comment cells). Missing verdicts are
    treated as failed output and retried individually, but if a retry still
    omits them, the candidate must not silently lose skills in the export —
    write the missing criteria as score 0 / met 0 / "Not present" so the row
    is self-consistent and the omission is visible.
    """
    crit = s.get("criteria")
    if not isinstance(crit, dict):
        crit = {}
        s["criteria"] = crit
    for cid in _expected_criteria(criteria):
        if cid not in crit or not isinstance(crit[cid], dict):
            crit[cid] = {"met": 0, "score": 0, "comment": "Not present",
                         "evidence": "Not stated"}


def score_all(candidates, criteria, model, progress_cb=None, concurrency=None):
    """Score candidates in parallel batches, retrying failures individually."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    concurrency = concurrency or config.SCORE_CONCURRENCY
    candidates = [c for c in candidates if c.get("is_cv") and not c.get("needs_ocr")]
    batches = [candidates[i:i + config.SCORE_BATCH]
               for i in range(0, len(candidates), config.SCORE_BATCH)]
    ordered = []
    if concurrency <= 1 or len(batches) <= 1:
        for bi, batch in enumerate(batches):
            if progress_cb:
                progress_cb(bi, len(batches), f"Scoring candidates (batch {bi + 1}/{len(batches)})")
            ordered.append(_score_batch_work(batch, criteria, model))
    else:
        done = 0
        by_index = {}
        with ThreadPoolExecutor(max_workers=concurrency) as ex:
            futs = {ex.submit(_score_batch_work, b, criteria, model): i
                    for i, b in enumerate(batches)}
            for f in as_completed(futs):
                by_index[futs[f]] = f.result()
                done += 1
                if progress_cb:
                    progress_cb(done, len(batches),
                                f"Scoring candidates (batch {done}/{len(batches)}, parallel)")
        ordered = [by_index[i] for i in range(len(batches))]
    results = [m for b in ordered for m in b]
    return rank_candidates(results)


def _merge(c, s):
    out = {
        "id": c["id"],
        "name": c["name"],
        "language": c.get("language", ""),
        "files": c.get("files", []),
        "profile": c.get("profile", {}),
        "implicit": c.get("implicit", []),
    }
    out.update({k: s.get(k) for k in ("criteria", "overall_fit", "summary_reason",
                                      "strengths", "risks", "company_experience",
                                      "company_comment")})
    return out


def _normalise_met(v):
    """Reconcile the model's score/met contradictions, in place.

    The rubric defines met as a function of score: met=1 iff score >= 50% and
    the evidence is solid, with essentials allowed to be strict (met=0) only at
    exactly 50%. The model sometimes contradicts itself — e.g. a nice-to-have
    with score 70 but met 0, or met 1 at score 25. Those slip past
    _ground_verdicts (the evidence is a real quote, not "Not stated") yet
    silently distort essentials_met / important_met / nice_met, the weighted
    points and the Excel met/total columns. Score 50 is deliberately left
    untouched: both met values are legitimate there (real strictness vs
    borderline pass). Verdicts without a numeric score (legacy format) are
    left alone.
    """
    sc = v.get("score")
    if isinstance(sc, str):
        try:
            sc = int(sc)
        except ValueError:
            return
    if not isinstance(sc, (int, float)):
        return
    if sc < 50 and v.get("met") == 1:
        v["met"] = 0
    elif sc > 50 and v.get("met") == 0:
        v["met"] = 1


def _clamp_fit(s, ess):
    """Cap overall_fit by the share of essentials (must-haves) the candidate met.

    The model sometimes awards "excellent"/"solid" to candidates who met few
    or none of the essential criteria — e.g. fit 9 with 4/8 essentials met, or
    fit 7 with 2/8. That inflates the displayed fit and, when it crosses a
    peer's, the ranking tie-break. The rubric anchors the labels to the
    must-haves (9-10 excellent, 7-8 solid, 5-6 partial, <5 weak) and says one
    more essential beats any number of non-essentials, so cap fit by the
    fraction of essentials met: <25% -> 4, 25-49% -> 6, 50-74% -> 8, >=75% ->
    10 (the raw fit is never raised, only lowered). Candidates with no
    essential verdicts are left alone.
    """
    verdicts = [v for v in ess if isinstance(v, dict)]
    if not verdicts:
        return
    met = sum(1 for v in verdicts if v.get("met"))
    cap = min(10, 4 + 2 * int(met / len(verdicts) * 4))
    s["overall_fit"] = min(s["overall_fit"], cap)


def rank_candidates(scored):
    """Compute counts and sort. `scored` is a list of dicts with a 'criteria' map.

    Runs two deterministic reconciliations of the model's output before
    counting: _normalise_met (score/met contradictions) and _clamp_fit
    (overall_fit inflated beyond what the met essentials allow).
    """
    for s in scored:
        crit = s.get("criteria") if isinstance(s.get("criteria"), dict) else {}
        for v in crit.values():
            if isinstance(v, dict):
                _normalise_met(v)
        ess = [v for k, v in crit.items() if k.startswith("E")]
        imp = [v for k, v in crit.items() if k.startswith("I")]
        nic = [v for k, v in crit.items() if k.startswith("N")]
        s["essentials_met"] = sum(1 for v in ess if isinstance(v, dict) and v.get("met"))
        s["important_met"] = sum(1 for v in imp if isinstance(v, dict) and v.get("met"))
        s["nice_met"] = sum(1 for v in nic if isinstance(v, dict) and v.get("met"))
        s["weighted"] = 3 * s["important_met"] + s["nice_met"]
        # Company-experience score /3: 1 point each for demonstrably having
        # worked in management consulting, in a multinational / large structured
        # group, and in a small or medium enterprise. The model returns it as a
        # {management_consulting, multinational, sme} 0/1 map; missing or
        # malformed values are treated as 0 (never crash the run).
        ce = s.get("company_experience")
        if not isinstance(ce, dict):
            ce = {}
        s["company_score"] = sum(
            1 for k in ("management_consulting", "multinational", "sme")
            if ce.get(k) in (1, "1", True)
        )
        # The model can omit overall_fit or return null (JSON null, not missing),
        # which `.get(k, 0)` does NOT guard against. Coerce before sorting — and
        # never let one malformed value crash the run after all batches scored.
        try:
            s["overall_fit"] = int(s.get("overall_fit") or 0)
        except (TypeError, ValueError):
            s["overall_fit"] = 0
        _clamp_fit(s, ess)
    scored.sort(key=lambda s: (-s["essentials_met"], -s["weighted"],
                               -s["overall_fit"],
                               -avg_criterion_score(s),
                               -s.get("company_score", 0)))
    for i, s in enumerate(scored, 1):
        s["rank"] = i
    return scored


def avg_criterion_score(s):
    """Mean of the per-criterion verdict scores (0-100) — evidence strength.

    Used as the final tie-break so candidates who meet the same bars rank by
    how strongly their CV evidences each criterion, instead of falling through
    to the (unrelated) pre-filter order.
    """
    vals = []
    for v in (s.get("criteria") or {}).values():
        if not isinstance(v, dict):
            continue
        sc = v.get("score")
        if sc is None:
            sc = 100 if v.get("met") else 0
        try:
            vals.append(float(sc))
        except (TypeError, ValueError):
            pass
    return sum(vals) / len(vals) if vals else 0.0
