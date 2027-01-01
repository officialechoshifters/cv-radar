"""Unit tests for dedup + ranking math. Run:  .venv/Scripts/python tests/test_units.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cv_engine import dedup, scoring
from cv_engine import embed as embed_mod
from cv_engine import index as index_mod
from cv_engine.pdf_utils import jaccard, normalize_text, shingles

PASS = 0
FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}")


print("== similarity helpers ==")
check("identical text jaccard ~1", jaccard(shingles(normalize_text("a b c d e f g")),
                                           shingles(normalize_text("a b c d e f g"))) == 1.0)
check("different text jaccard 0",
      jaccard(shingles(normalize_text("alpha beta gamma delta")),
              shingles(normalize_text("one two three four five"))) == 0.0)
check("name normalization", dedup.normalize_name("Dr. Mario Rossi, ing.") == dedup.normalize_name("Rossi Mario"))

print("== dedup: duplicates ==")
base = {
    "id": "1", "path": "a.pdf", "mtime": 100, "size": 1, "doc_type": "cv",
    "person_name": "Mario Rossi", "language": "italian",
    "text": "Mario Rossi. CFO with 20 years experience in fashion and retail. Led turnaround of a textile company. MBA Bocconi.",
    "profile": {}, "implicit_competencies": [], "needs_ocr": False,
}
dup = dict(base, id="2", path="a-copy.pdf", mtime=100, size=1, text=base["text"])
check("identical -> duplicate edge", len(dedup.find_groups([dedup._norm(base), dedup._norm(dup)])) == 1)

print("== dedup: translation pair ==")
it = dict(base, id="1", language="italian")
en = dict(base, id="2", path="a-en.pdf", language="english",
          text="Mario Rossi. CFO with 20 years experience in fashion and retail. Led turnaround. MBA.")
groups = dedup.find_groups([dedup._norm(it), dedup._norm(en)])
check("EN/IT same name -> translation edge", any(k == "translation" for k, _, _ in groups))

print("== dedup: same name, same lang, low similarity ==")
other = dict(base, id="3", path="b.pdf", text="Completely different CV text about a sales manager in pharma with no overlap words whatsoever here.")
groups = dedup.find_groups([dedup._norm(base), dedup._norm(other)])
check("low similarity same name -> no duplicate", not any(k == "duplicate" for k, _, _ in groups))

print("== dedup: build_candidates merges ==")
recs = [dict(base, id="1", path="a.pdf", language="italian"),
        dict(base, id="2", path="a-en.pdf", language="english")]
cands, report, stats = dedup.build_candidates(recs)
check("translation merged into 1 candidate", len(cands) == 1 and stats["candidates"] == 1)
check("report says translation", report[0]["kind"] == "translation")
check("both files kept", len(cands[0]["files"]) == 2)
check("merged text has both versions", "ITALIAN" in cands[0]["text"].upper() or len(cands[0]["text"]) > len(base["text"]))

print("== ranking math ==")
criteria = {
    "essential": [{"id": "E1"}, {"id": "E2"}],
    "important": [{"id": "I1"}, {"id": "I2"}],
    "nice_to_have": [{"id": "N1"}],
}
scored = [
    {"id": "A", "criteria": {"E1": {"met": 1}, "E2": {"met": 1}, "I1": {"met": 1}, "I2": {"met": 1}, "N1": {"met": 1}}, "overall_fit": 7},
    {"id": "B", "criteria": {"E1": {"met": 1}, "E2": {"met": 0}, "I1": {"met": 1}, "I2": {"met": 1}, "N1": {"met": 1}}, "overall_fit": 9},
    {"id": "C", "criteria": {"E1": {"met": 0}, "E2": {"met": 0}, "I1": {"met": 1}, "I2": {"met": 1}, "N1": {"met": 1}}, "overall_fit": 10},
]
ranked = scoring.rank_candidates(scored)
check("essentials dominate (A beats B despite lower fit)", ranked[0]["id"] == "A" and ranked[1]["id"] == "B")
check("weighted 3:1", scored[2]["weighted"] == 3 * 2 + 1)
check("essentials count recorded", scored[0]["essentials_met"] == 2 and scored[1]["essentials_met"] == 1)
check("rank assigned", [r["rank"] for r in ranked] == [1, 2, 3])

print("== company experience /3 score ==")
tie_a = {"id": "X", "criteria": {"E1": {"met": 1}}, "overall_fit": 7,
         "company_experience": {"management_consulting": 1, "multinational": 1, "sme": 1}}
tie_b = {"id": "Y", "criteria": {"E1": {"met": 1}}, "overall_fit": 9,
         "company_experience": {"management_consulting": 0, "multinational": 0, "sme": 0}}
tie_c = {"id": "Z", "criteria": {"E1": {"met": 1}}, "overall_fit": 5}  # missing field
ranked2 = scoring.rank_candidates([tie_a, tie_b, tie_c])
check("company_score /3 computed",
      tie_a["company_score"] == 3 and tie_b["company_score"] == 0 and tie_c["company_score"] == 0)
check("overall_fit breaks the tie before company score",
      [r["id"] for r in ranked2] == ["Y", "X", "Z"])
check("fit first: 10/10 beats 9/10 in the same points bucket",
      [r["id"] for r in scoring.rank_candidates([
          {"id": "low_fit", "criteria": {"E1": {"met": 1}},
           "overall_fit": 9, "company_experience": {"multinational": 1}},
          {"id": "high_fit", "criteria": {"E1": {"met": 1}},
           "overall_fit": 10, "company_experience": {}}])] == ["high_fit", "low_fit"])
check("string '1' company values count",
      scoring.rank_candidates([{"id": "W", "criteria": {"E1": {"met": 1}},
                                "company_experience": {"sme": "1"}}])[0]["company_score"] == 1)

print("== score/met reconciliation (model self-contradictions) ==")
rec = scoring.rank_candidates([{
    "id": "A",
    "criteria": {
        "E1": {"met": 0, "score": 50},  # strict-essential at 50: both legal, keep 0
        "E2": {"met": 1, "score": 25},  # below 50 met must be 0
        "E3": {"met": 0, "score": 70},  # above 50 met must be 1
        "N1": {"met": 0, "score": 70},  # the observed case (score 70 / met 0)
        "N2": {"met": 1, "score": 70},  # already consistent, untouched
    },
    "overall_fit": 8,
}])[0]
check("score 70 / met 0 promoted to met 1", rec["criteria"]["N1"]["met"] == 1)
check("score 70 / met 0 promoted on essentials too", rec["criteria"]["E3"]["met"] == 1)
check("score 25 / met 1 demoted to met 0", rec["criteria"]["E2"]["met"] == 0)
check("score 50 / met 0 kept (essentials strictness)", rec["criteria"]["E1"]["met"] == 0)
check("consistent verdict untouched", rec["criteria"]["N2"]["met"] == 1)
check("counts follow reconciled met values",
      rec["essentials_met"] == 1 and rec["important_met"] == 0 and rec["nice_met"] == 2
      and rec["weighted"] == 2)
legacy = scoring.rank_candidates([{"id": "L",
                                   "criteria": {"N1": {"met": 0, "evidence": "Not stated"}},
                                   "overall_fit": 5}])[0]
check("legacy verdicts without score untouched", legacy["criteria"]["N1"]["met"] == 0)
str_score = scoring.rank_candidates([{"id": "S",
                                      "criteria": {"N1": {"met": 0, "score": "70"}},
                                      "overall_fit": 5}])[0]
check("string scores reconciled too", str_score["criteria"]["N1"]["met"] == 1)

print("== overall_fit clamped to the share of essentials met ==")
def _fit_crit(met_ess, tot_ess):
    return {f"E{i}": {"met": 1} for i in range(1, met_ess + 1)} | \
           {f"E{i}": {"met": 0} for i in range(met_ess + 1, tot_ess + 1)}
fit_cases = scoring.rank_candidates([
    {"id": "F1", "criteria": _fit_crit(4, 8), "overall_fit": 9},   # 50% -> cap 8
    {"id": "F2", "criteria": _fit_crit(6, 8), "overall_fit": 9},   # 75% -> no clamp
    {"id": "F3", "criteria": _fit_crit(1, 2), "overall_fit": 5},   # 50% -> cap 8, raw kept
    {"id": "F4", "criteria": _fit_crit(1, 1), "overall_fit": 9},   # 100% -> no clamp
    {"id": "F5", "criteria": _fit_crit(0, 2), "overall_fit": 6},   # 0% -> cap 4
    {"id": "F6", "criteria": {"I1": {"met": 1}, "N1": {"met": 1}},
     "overall_fit": 7},                                              # no essentials -> untouched
])
fits = {s["id"]: s["overall_fit"] for s in fit_cases}
check("4/8 essentials: fit 9 capped to 8 (solid, not excellent)", fits["F1"] == 8)
check("6/8 essentials: fit 9 kept", fits["F2"] == 9)
check("1/2 essentials: fit 5 kept (already under cap)", fits["F3"] == 5)
check("1/1 essentials: fit 9 kept", fits["F4"] == 9)
check("0/2 essentials: fit 6 capped to 4 (weak)", fits["F5"] == 4)
check("no essential verdicts: fit untouched", fits["F6"] == 7)
# tie-break: within an (ess, wt) bucket, clamping must not raise anyone — the
# honestly-rated peer still sorts below only via the (now capped) fit.
tb = scoring.rank_candidates([
    {"id": "T1", "criteria": _fit_crit(4, 8) | {"I1": {"met": 1}, "N1": {"met": 1}},
     "overall_fit": 9},
    {"id": "T2", "criteria": _fit_crit(4, 8) | {"I1": {"met": 1}, "N1": {"met": 1}},
     "overall_fit": 7},
])
check("tie-break order preserved under clamping",
      [s["id"] for s in tb] == ["T1", "T2"] and tb[0]["overall_fit"] == 8)

print("== embeddings math ==")
v = embed_mod._normalise([3.0, 4.0])
check("L2 normalise to unit length", abs(float(__import__("numpy").linalg.norm(v)) - 1.0) < 1e-6)
check("cosine identical = 1", abs(embed_mod.cosine_sim(v, v) - 1.0) < 1e-6)
check("cosine orthogonal ~ 0", abs(embed_mod.cosine_sim([1.0, 0.0], [0.0, 1.0])) < 1e-6)
check("cosine opposite = -1", abs(embed_mod.cosine_sim([1.0, 0.0], [-1.0, 0.0]) + 1.0) < 1e-6)

print("== prefilter ranking (pure math) ==")
docs = [
    {"id": "1", "path": "a.pdf", "text": "x", "embedding": embed_mod._normalise([1.0, 0.0, 0.0]).tolist()},
    {"id": "2", "path": "b.pdf", "text": "y", "embedding": embed_mod._normalise([0.0, 1.0, 0.0]).tolist()},
    {"id": "3", "path": "c.pdf", "text": "z", "embedding": embed_mod._normalise([0.9, 0.1, 0.0]).tolist()},
]
cands = [
    {"id": "1", "is_cv": True, "needs_ocr": False},
    {"id": "2", "is_cv": True, "needs_ocr": False},
    {"id": "3", "is_cv": True, "needs_ocr": False},
]
fake_idx = {"docs": docs, "candidates": cands}
qvec = embed_mod._normalise([1.0, 0.0, 0.0])
top, scored = index_mod.rank_by_similarity(fake_idx, qvec, 2)
check("best match first", top[0] == "1" and scored[0][0] == "1")
check("second match correct", top[1] == "3")
check("worst last", scored[-1][0] == "2")
check("top_n respected", len(top) == 2)

print("== prefilter hybrid: brief-vocabulary boost ==")
# Terms extraction: repeated non-stopwords kept, stopwords dropped.
_terms = index_mod._query_terms("finance finance controlling controlling governance governance the the and and")
check("query terms keep repeated keywords", "finance" in _terms and "controlling" in _terms)
check("query terms drop stopwords", "the" not in _terms and "and" not in _terms)
# Same embedding (identical similarity), but one CV uses the brief's words:
# the keyword-rich CV must win the tie at top_n=1.
_hdocs = [
    {"id": "1", "path": "a.pdf", "text": "finance controlling governance profitability manufacturing",
     "embedding": embed_mod._normalise([1.0, 0.0, 0.0]).tolist()},
    {"id": "2", "path": "b.pdf", "text": "unrelated sales territory text",
     "embedding": embed_mod._normalise([1.0, 0.0, 0.0]).tolist()},
]
_hcands = [
    {"id": "1", "is_cv": True, "needs_ocr": False},
    {"id": "2", "is_cv": True, "needs_ocr": False},
]
_hidx = {"docs": _hdocs, "candidates": _hcands}
from unittest import mock as _mock
with _mock.patch.object(embed_mod, "embed_texts",
                        return_value=[embed_mod._normalise([1.0, 0.0, 0.0])]):
    _htop, _hscored = index_mod.prefilter(_hidx, "finance finance controlling controlling governance governance", 1)
check("keyword-rich CV wins the similarity tie", _htop == ["1"])
check("scored list still reports pure similarity", abs(dict(_hscored)["2"] - 1.0) < 1e-9)
# Stopword-only query: no boost, falls back to pure similarity ordering.
with _mock.patch.object(embed_mod, "embed_texts",
                        return_value=[embed_mod._normalise([1.0, 0.0, 0.0])]):
    _stop_top, _ = index_mod.prefilter(_hidx, "the and or of in", 1)
check("stopword-only query falls back to pure similarity", _stop_top == ["1"])

print("== build checkpoint round-trip ==")
import os, tempfile, time
from cv_engine import config as config_mod
from unittest import mock
with mock.patch.object(config_mod, "CHECKPOINT_FILE",
                       Path(tempfile.gettempdir()) / "ckpt_test.json"):
    index_mod.save_checkpoint([{"id": "1", "path": "a.pdf", "doc_type": "cv",
                                "person_name": "Mario", "embedding": [0.1, 0.2]}])
    ck = index_mod.load_checkpoint()
    check("checkpoint round-trips docs", ck is not None and ck["docs"][0]["person_name"] == "Mario")
    check("checkpoint keeps version", ck["version"] == index_mod.INDEX_VERSION)
    index_mod.clear_checkpoint()
    check("checkpoint cleared", not config_mod.CHECKPOINT_FILE.exists())

print("== checkpoint_stats + build_running_elsewhere ==")
ckpt_docs = [
    {"id": "1", "path": "a.pdf", "doc_type": "cv", "person_name": "Mario", "embedding": [0.1]},
    {"id": "2", "path": "b.pdf", "doc_type": "cv", "person_name": "Anna"},
    {"id": "3", "path": "c.pdf"},
]
with mock.patch.object(config_mod, "CHECKPOINT_FILE",
                       Path(tempfile.gettempdir()) / "ckpt_stats_test.json"):
    index_mod.save_checkpoint(ckpt_docs)
    tot, n_id, n_emb = index_mod.checkpoint_stats()
    check("checkpoint_stats counts identified/embedded", (tot, n_id, n_emb) == (3, 2, 1))
    index_mod.clear_checkpoint()
    check("checkpoint_stats None when no checkpoint", index_mod.checkpoint_stats() is None)

# Lock written by a *different* pid -> build running elsewhere (fresh lock).
with mock.patch.object(config_mod, "BUILD_LOCK",
                       Path(tempfile.gettempdir()) / "lock_elsewhere_test.json"), \
     mock.patch.object(index_mod, "os") as mo:
    mo.getpid.return_value = 4242
    config_mod.BUILD_LOCK.write_text(f"9999 {time.time()}", encoding="utf-8")
    check("fresh lock from other pid -> running elsewhere", index_mod.build_running_elsewhere())
    config_mod.BUILD_LOCK.write_text(f"9999 {time.time() - config_mod.BUILD_LOCK_STALE_S - 10}",
                                     encoding="utf-8")
    check("stale lock from other pid -> not running", not index_mod.build_running_elsewhere())
    config_mod.BUILD_LOCK.unlink()

print("== two-stage: score_all parallel path ==")
from unittest.mock import patch
import cv_engine.scoring as scoring_mod2

with patch.object(scoring_mod2, "score_batch", return_value=[{"id": "A", "criteria": {"E1": {"met": 1}}, "overall_fit": 8}]) as mb:
    out = scoring_mod2.score_all(
        [{"id": "A", "is_cv": True, "needs_ocr": False, "name": "A", "text": "t"}],
        {"essential": [{"id": "E1", "label": "x"}], "important": [], "nice_to_have": [], "brief_language": "english"},
        "qwen3:8b", concurrency=2)
check("parallel score_all returns ranked result", len(out) == 1 and out[0]["id"] == "A" and out[0]["rank"] == 1)
check("score_batch called once (single batch)", mb.call_count == 1)

print("== identity pass: checkpoint_cb fires ==")
from cv_engine import extract as extract_mod
hits = []
recs = [{"id": str(i), "text": "Mario Rossi CV executive " * 30, "error": None} for i in range(3)]
with patch.object(extract_mod, "chat_json", return_value={"documents": [{"id": "0", "doc_type": "cv", "person_name": "Mario", "language": "italian", "current_title": "CEO"}]}):
    extract_mod.extract_identity_all(recs, "qwen3:8b", concurrency=1,
                                     checkpoint_cb=lambda: hits.append(1))
check("identity applied in place", recs[0]["person_name"] == "Mario" and recs[0]["doc_type"] == "cv")
check("identity defaults for missing", recs[1]["doc_type"] == "other" and recs[1]["person_name"] == "")
check("checkpoint_cb fired per batch", len(hits) >= 1)

print("== skill scores (%) + excel export ==")
from cv_engine import excel_export
check("score 0-100 used as-is", excel_export.skill_score({"score": 75}) == 75)
check("score capped at 100", excel_export.skill_score({"score": 150}) == 100)
check("score floored at 0", excel_export.skill_score({"score": -2}) == 0)
check("met fallback -> 100", excel_export.skill_score({"met": 1}) == 100)
check("not met fallback -> 0", excel_export.skill_score({"met": 0}) == 0)
check("missing skill -> 0", excel_export.skill_score({}) == 0 and excel_export.skill_score(None) == 0)
check("comment from verdict", excel_export.skill_comment({"comment": "C2", "evidence": "x"}) == "C2")
check("comment falls back to evidence", excel_export.skill_comment({"evidence": "5 yrs"}) == "5 yrs")

scoring_criteria = {
    "essential": [{"id": "E1", "label": "English", "description": "at least B2", "min_value": "B2"}],
    "important": [{"id": "I1", "label": "Turnaround", "description": "max 5 years"}],
    "nice_to_have": [],
}
blk = scoring.criteria_block(scoring_criteria)
check("criteria block shows min threshold", "minimum: B2" in blk)
check("criteria block mentions score/comment guidance", "PERCENTAGE SCORE" in scoring.USER_TEMPLATE)
# Regression: the template must not contain unescaped braces that break .format()
try:
    scoring.USER_TEMPLATE.format(
        n=1, criteria_block=blk, brief_language="english",
        block=scoring.build_block([{"id": "A", "language": "it", "name": "M", "text": "x"}], 100))
    _fmt_ok = True
except Exception:
    _fmt_ok = False
check("scoring USER_TEMPLATE formats without error", _fmt_ok)

# Regression: the model sometimes puts overall_fit / summary_reason /
# strengths / risks at the TOP LEVEL of the response (observed in ~80% of live
# scoring calls). score_batch must fold them into the single entry instead of
# treating the entry as truncated (which scored ~3/4 of candidates 0%).
from unittest.mock import patch as _patch
_trunc_criteria = {"essential": [{"id": "E1"}], "important": [], "nice_to_have": []}
_top_tail_resp = {
    "scores": [{"id": "A", "criteria": {"E1": {"met": 1, "score": 80, "comment": "C2"}}}],
    "overall_fit": 7,
    "summary_reason": "Solid fit.",
    "strengths": ["E1"],
    "risks": ["no French"],
    "company_experience": {"management_consulting": 1, "multinational": 0, "sme": 1},
    "company_comment": "2 yrs BCG, 10 yrs SME",
}
with _patch.object(scoring_mod2, "chat_json", return_value=_top_tail_resp):
    _got = scoring_mod2.score_batch([{"id": "A", "name": "A", "text": "t"}], _trunc_criteria, "m")[0]
check("top-level tail fields folded into entry",
      _got.get("overall_fit") == 7 and _got.get("summary_reason") == "Solid fit." \
      and _got["criteria"]["E1"]["score"] == 80
      and _got.get("company_experience", {}).get("management_consulting") == 1
      and _got.get("company_comment") == "2 yrs BCG, 10 yrs SME")

# Multi-entry responses keep their own entry-level tail fields (template shape).
_multi_resp = {"scores": [
    {"id": "A", "criteria": {"E1": {"met": 1}}, "overall_fit": 8, "summary_reason": "r1"},
    {"id": "B", "criteria": {"E1": {"met": 0}}, "overall_fit": 5, "summary_reason": "r2"},
]}
with _patch.object(scoring_mod2, "chat_json", return_value=_multi_resp):
    _two = scoring_mod2.score_batch(
        [{"id": "A", "name": "A", "text": "t"}, {"id": "B", "name": "B", "text": "t"}],
        _trunc_criteria, "m")
check("multi-entry keeps per-entry tail fields",
      _two[0]["overall_fit"] == 8 and _two[1]["overall_fit"] == 5
      and _two[0]["summary_reason"] == "r1")

# Truncated single entry (complete criteria, tail keys missing at BOTH levels)
# must still raise so _score_batch_work retries / falls back.
with _patch.object(scoring_mod2, "chat_json",
                   return_value={    "scores": [{"id": "A", "criteria": {"E1": {"met": 1, "score": 80, "comment": "C2"}}}]}):
    try:
        scoring_mod2.score_batch([{"id": "A", "name": "A", "text": "t"}], _trunc_criteria, "m")
        _trunc_raised = False
    except ValueError:
        _trunc_raised = True
check("truncated scoring entry still raises ValueError", _trunc_raised)

# Regression: the model can drop whole sections of the verdict map — a live
# 2-candidate batch came back with ONLY the essential criteria for both, so
# the Excel showed 0/7 important with empty comment cells. An entry missing
# any expected criterion id must raise like a truncated entry so
# _score_batch_work retries each candidate alone.
_crit_17 = {
    "essential": [{"id": "E1"}],
    "important": [{"id": "I1"}, {"id": "I2"}],
    "nice_to_have": [{"id": "N1"}],
}
_partial_resp = {"scores": [
    {"id": "A", "criteria": {"E1": {"met": 1, "score": 80}}, "overall_fit": 8, "summary_reason": "r"},
    {"id": "B", "criteria": {"E1": {"met": 1, "score": 80}}, "overall_fit": 8, "summary_reason": "r"},
]}
with _patch.object(scoring_mod2, "chat_json", return_value=_partial_resp):
    try:
        scoring_mod2.score_batch(
            [{"id": "A", "name": "A", "text": "t"}, {"id": "B", "name": "B", "text": "t"}],
            _crit_17, "m")
        _incomplete_raised = False
    except ValueError:
        _incomplete_raised = True
check("incomplete criteria map raises ValueError", _incomplete_raised)

# And if the retry still omits criteria, the work-level fallback writes them
# explicitly (score 0 / "Not present") instead of leaving the row silently
# empty in the Excel export.
with _patch.object(scoring_mod2, "chat_json", return_value=_partial_resp):
    _got = scoring_mod2._score_batch_work(
        [{"id": "A", "name": "A", "text": "t"}], _crit_17, "m")[0]
_filled = _got["criteria"]
check("missing verdicts filled as 0 / Not present",
      _filled.get("I1", {}).get("score") == 0
      and _filled.get("I1", {}).get("met") == 0
      and _filled.get("I1", {}).get("comment") == "Not present"
      and _filled.get("N1", {}).get("score") == 0)

crit = {
    "essential": [{"id": "E1", "label": "English"}],
    "important": [{"id": "I1", "label": "Finance"}],
    "nice_to_have": [{"id": "N1", "label": "MBA"}],
}
rows = [{
    "id": "A", "name": "Mario", "language": "italian", "rank": 1,
    "criteria": {"E1": {"score": 100, "comment": "C2", "met": 1},
                  "I1": {"score": 80, "comment": "5 years at Safilo", "met": 1},
                  "N1": {"score": 0, "comment": "Not present", "met": 0}},
    "company_experience": {"management_consulting": 0, "multinational": 1, "sme": 1},
    "company_comment": "12 yrs MNC (Safilo), 3 yrs SME",
    "profile": {"key_skills": ["M&A", "restructuring"],
                 "languages_spoken": [{"language": "English", "level": "fluent"}],
                 "achievements": ["Cut costs 30%"]},
    "implicit": [{"competency": "process analysis"}],
    "overall_fit": 9, "summary_reason": "Strong CFO.",
}]
df = excel_export.build_table(rows, crit)
check("general met columns + company + one score/comment pair per skill",
      list(df.columns) == ["Rank", "Name", "Language", "Essential met",
                            "Important met", "Nice-to-have met",
                            "Company experience (/3)", "Company experience — comment",
                            "English (%)", "English — comment",
                            "Finance (%)", "Finance — comment",
                            "MBA (%)", "MBA — comment",
                            "Everything else (not asked)", "Fit (1-10)", "Why"])
check("met/total values correct",
      list(df.iloc[0][["Essential met", "Important met", "Nice-to-have met"]]) == ["1/1", "1/1", "0/1"])
check("company experience /3 value", df.iloc[0, 6] == 2)
check("company comment present", df.iloc[0, 7] == "12 yrs MNC (Safilo), 3 yrs SME")
check("score cell formatted as number", df.iloc[0, 8] == 100)
check("comment cell present", df.iloc[0, 9] == "C2")
extra = df.iloc[0, 14]
check("everything-else column has profile bits",
      "M&A" in extra and "process analysis" in extra and "English (fluent)" in extra)

import tempfile
p = Path(tempfile.gettempdir()) / "cvr_excel_test.xlsx"
excel_export.write_excel(rows, crit, p)
check("xlsx file written", p.exists() and p.stat().st_size > 0)
p.unlink()
b = excel_export.to_excel_bytes(rows, crit)
check("excel bytes non-empty", len(b) > 0 and b[:2] == b"PK")

print("== extract: reads the whole document ==")
from cv_engine import extract as extract_mod3
# Regression: the template gained several doubled-brace JSON examples; a stray
# single brace would only break at runtime, so pin that it still formats.
try:
    extract_mod3.USER_TEMPLATE.format(
        n=1, block=extract_mod3.build_block([("0", "CV text")]),
        implicit_max=config_mod.EXTRACT_IMPLICIT_MAX)
    _ext_fmt_ok = True
except Exception:
    _ext_fmt_ok = False
check("extract USER_TEMPLATE formats without error", _ext_fmt_ok)
long_text = "A" * 500 + "M" * 12000 + "Z" * 500
w = extract_mod3._window(long_text)
check("whole document kept (no head/tail cut)", w == long_text)
# Scoring uses the same whole-document philosophy (shared head+tail fallback).
check("scoring window reads the whole document",
      scoring_mod2._score_window(long_text) == long_text)
check("scoring window falls back head+tail over its own cap",
      scoring_mod2._score_window(
          "A" * 500 + "M" * (config_mod.SCORE_MAX_DOC_CHARS + 5000) + "Z" * 500
      ).startswith("A" * 100)
      and "[... middle omitted ...]"
      in scoring_mod2._score_window("A" * 500 + "M" * (config_mod.SCORE_MAX_DOC_CHARS + 5000) + "Z" * 500))
check("short text returned unchanged", extract_mod3._window("short cv text") == "short cv text")
# Over-cap scans still fall back to a head+tail window so they fit the context.
over_cap = "A" * 500 + "M" * (config_mod.EXTRACT_MAX_DOC_CHARS + 5000) + "Z" * 500
w2 = extract_mod3._window(over_cap)
check("over-cap scan falls back to head+tail window",
      w2.startswith("A" * 100) and w2.endswith("Z" * 100)
      and "[... middle omitted ...]" in w2
      and len(w2) < config_mod.EXTRACT_MAX_DOC_CHARS)

print("== extract: rich profile fields merged ==")
_rich_entry = {
    "id": "9", "doc_type": "cv", "person_name": "Lara", "language": "italian",
    "current_title": "CFO", "current_company": "Pirelli",
    "seniority": "C-level", "years_experience": 22,
    "industries": ["automotive"], "key_skills": ["M&A", "restructuring"],
    "languages_spoken": [{"language": "english", "level": "fluent"}],
    "education": [{"degree": "MBA", "institution": "Bocconi", "year": "1998"}],
    "certifications": ["CFA"],
    "work_history": [{"company": "Pirelli", "title": "CFO", "start": "2015",
                       "end": "present", "years": 9, "company_type": "multinational"}],
    "achievements": ["Cut costs 30%"], "interim_experience": True,
    "leadership_scope": "300 people across 4 countries",
    "company_experience": {"management_consulting": 0, "multinational": 1, "sme": 0},
    "implicit_competencies": [{"competency": "process analysis", "justification": "led ERP"}],
    "contact": {"email": "a@b.c", "phone": "+39", "location": "Milan"},
}
_rich_rec = {"id": "9", "path": "x.pdf", "text": "CV text", "error": None}
with patch.object(extract_mod3, "chat_json", return_value={"documents": [_rich_entry]}):
    extract_mod3.extract_all([_rich_rec], "qwen3:8b")
_pp = _rich_rec["profile"]
check("work_history company + duration stored",
      _pp.get("work_history", [{}])[0].get("company") == "Pirelli"
      and _pp["work_history"][0]["years"] == 9
      and _pp["work_history"][0]["company_type"] == "multinational")
check("education structured with institution", _pp["education"][0].get("institution") == "Bocconi")
check("certifications stored", _pp.get("certifications") == ["CFA"])
check("company_experience flags stored", _pp.get("company_experience", {}).get("multinational") == 1)
check("current_company stored", _pp.get("current_company") == "Pirelli")
check("profile_version stamped", _pp.get("profile_version") == config_mod.EXTRACT_PROFILE_VERSION)

print("== extract: stale profiles re-extracted, fresh kept ==")
_fresh = {"id": "1", "path": "a.pdf", "text": "CV a", "error": None,
          "profile": {"key_skills": ["x"], "profile_version": config_mod.EXTRACT_PROFILE_VERSION}}
_stale = {"id": "2", "path": "b.pdf", "text": "CV b", "error": None,
          "profile": {"key_skills": ["y"], "profile_version": 1}}
_rich2 = {"id": "2", "doc_type": "cv", "person_name": "New", "language": "en",
          "current_title": "CEO", "key_skills": ["z"],
          "company_experience": {"multinational": 1, "sme": 0, "management_consulting": 0}}
with patch.object(extract_mod3, "chat_json", return_value={"documents": [_rich2]}):
    extract_mod3.extract_profiles([_fresh, _stale], "qwen3:8b", concurrency=1)
check("fresh profile untouched", _fresh["profile"].get("key_skills") == ["x"])
check("stale profile re-extracted", _stale["profile"].get("current_title") == "CEO")

print("== excel: everything-else shows companies / certs / company mix ==")
_prof = {"current_title": "CFO", "current_company": "Pirelli",
         "work_history": [{"company": "Pirelli", "years": 9},
                           {"company": "Bocconi & Co", "years": 3}],
         "certifications": ["CFA"],
         "company_experience": {"multinational": 1, "sme": 1, "management_consulting": 0},
         "key_skills": ["M&A"]}
_extra = excel_export.extra_text({"profile": _prof})
check("extra has company + duration", "Pirelli (9y)" in _extra)
check("extra has company mix", "company mix: multinational, SME" in _extra)
check("extra has certification", "CFA" in _extra)
check("extra renders string years too",
      "Acme (9.5y)" in excel_export.extra_text({"profile": {
          "work_history": [{"company": "Acme", "years": "9.5"}],
          "company_experience": {}}}))

print("== language-verdict grounding (anti-hallucination) ==")
_lang_crit = {
    "essential": [{"id": "E1", "label": "Italian Fluency", "description": "Fluency in Italian."}],
    "important": [{"id": "I1", "label": "French Proficiency", "description": "French language proficiency."}],
    "nice_to_have": [{"id": "N1", "label": "English Language", "description": "Proficiency in English."}],
}
_lang_map = scoring._language_criteria(_lang_crit)
check("language criteria detected",
      _lang_map.get("I1") == ["french"] and _lang_map.get("E1") == ["italian"]
      and _lang_map.get("N1") == ["english"])
check("non-language criterion not detected",
      "E2" not in scoring._language_criteria({
          "essential": [{"id": "E2", "label": "Finance Setup",
                         "description": "FP&A and controlling for industrial plants."}],
          "important": [], "nice_to_have": []}))

# Enrico-style case: CV lists only Italian+English, mentions a French company /
# "French tax authorities". Model gave French 75 with fabricated evidence.
_enrico = {
    "id": "x", "text": "LANGUAGES: Italian Native - English Proficient. "
    "CFO responsible for the French tax authorities at Norpaper, Illzach France. "
    "MBA Bocconi.",
    "profile": {"languages_spoken": [{"language": "Italian", "level": "native"},
                                      {"language": "English", "level": "proficient"}]},
}
_s = {"criteria": {"E1": {"score": 100, "met": 1, "evidence": "Italian Native", "comment": "native"},
                    "I1": {"score": 75, "met": 1, "evidence": "French Proficient", "comment": "C1"},
                    "N1": {"score": 75, "met": 1, "evidence": "English Proficient", "comment": "C1"}}}
scoring._ground_verdicts(_enrico, _s, _lang_map)
check("hallucinated French zeroed (company/country mention only)",
      _s["criteria"]["I1"]["score"] == 0 and _s["criteria"]["I1"]["met"] == 0
      and _s["criteria"]["I1"]["evidence"] == "Not stated")
check("genuine Italian/English kept",
      _s["criteria"]["E1"]["score"] == 100 and _s["criteria"]["N1"]["score"] == 75)

# Genuine French claim in a languages section must be kept.
_fr = {"id": "y", "text": "Languages: French (C2), German (B1). 10 yrs at LVMH France.",
        "profile": {}}
_s2 = {"criteria": {"I1": {"score": 100, "met": 1, "evidence": "French (C2)", "comment": "C2"}}}
scoring._ground_verdicts(_fr, _s2, _lang_map)
check("real French claim kept", _s2["criteria"]["I1"]["score"] == 100)

# Profile fallback: languages_spoken lists French even if the (truncated) text
# does not show it.
_fr2 = {"id": "z", "text": "CFO, 20 yrs. No language section here.",
        "profile": {"languages_spoken": [{"language": "French", "level": "fluent"}]}}
_s3 = {"criteria": {"I1": {"score": 80, "met": 1, "evidence": "Fluent French", "comment": "C1"}}}
scoring._ground_verdicts(_fr2, _s3, _lang_map)
check("profile languages_spoken counts as evidence",
      _s3["criteria"]["I1"]["score"] == 80)

# Self-contradiction: positive score + evidence "Not stated" -> zeroed.
_s4 = {"criteria": {"E1": {"score": 50, "met": 1, "evidence": "Not stated", "comment": "implied"}}}
scoring._ground_verdicts(_enrico, _s4, {})
check("positive score with 'Not stated' evidence zeroed",
      _s4["criteria"]["E1"]["score"] == 0 and _s4["criteria"]["E1"]["met"] == 0)

# Lazy "Not stated" evidence but a REAL language claim in the text: kept.
_lazy = {"id": "w", "text": "Foreign languages: English & French: fluent oral and written. CFO 20 yrs.",
          "profile": {}}
_s5 = {"criteria": {"I1": {"score": 80, "met": 1, "evidence": "Not stated", "comment": "C1"}}}
scoring._ground_verdicts(_lazy, _s5, _lang_map)
check("real claim kept despite lazy 'Not stated' evidence",
      _s5["criteria"]["I1"]["score"] == 80)

# Fabricated quote ("French group LVMH" -> "Fluent in French") on an
# unclaimed language: zeroed even though the evidence is a quote.
_lvmh = {"id": "v", "text": "M&A at Loro Piana, merged by the French group LVMH. English: fluent, German: basic.",
          "profile": {}}
_s6 = {"criteria": {"I1": {"score": 100, "met": 1, "evidence": "Fluent in French", "comment": "C2"}}}
scoring._ground_verdicts(_lvmh, _s6, _lang_map)
check("French from 'French group LVMH' zeroed (fabricated quote)",
      _s6["criteria"]["I1"]["score"] == 0 and _s6["criteria"]["I1"]["met"] == 0)

print("== skills: taxonomy + bell curve + collector ==")
from cv_engine import skills as skills_mod

tax = skills_mod.load_skills()
check("taxonomy has 9 areas", set(tax) == set(skills_mod.AREAS))
check("industry hierarchy wired", any(e["level"] == 3 and e["parent"] for e in tax["Industry"]["entries"]))

# bell curve: monotonic, symmetric around 50, extremes at the tails
_raw = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
b = skills_mod.bell_scores(_raw)
check("bell scores monotonic with raw", b == sorted(b))
check("bell curve symmetric around 50", b[0] + b[-1] == 100 and b[4] + b[5] == 100)
check("median raw lands mid-curve", b[4] >= 40 and b[5] <= 60)
check("spread reaches the tails (small n => ~91/9)", b[-1] >= 85 and b[0] <= 15)

# ties share the same score
bt = skills_mod.bell_scores([3.0, 3.0, 7.0, 7.0, 7.0])
check("tied raw values share a bell score", bt[0] == bt[1] and bt[2] == bt[3] == bt[4])

# area detection
check("detect 10+ years -> Years", skills_mod.detect_area("10+ years as CFO in manufacturing") == "Years")
check("detect French -> Languages", skills_mod.detect_area("French at least B2") == "Languages")
check("detect MBA -> Education", skills_mod.detect_area("MBA from a top school") == "Education")
check("detect M&A -> Issue", skills_mod.detect_area("M&A and post-merger integration") == "Issue")
check("detect multinational -> Type", skills_mod.detect_area("large multinational group") == "Type")

# min/max parsing
check("min B2 -> 4", skills_mod._parse_minmax("B2", "Languages", "x") == 4)
check("min C1 -> 5", skills_mod._parse_minmax("C1", "Languages", "x") == 5)
check("min 10 years -> 10", skills_mod._parse_minmax("10 years", "Years", "x") == 10.0)
check("min MBA -> 4", skills_mod._parse_minmax("MBA", "Education", "x") == 4)

# cross-reference touches several areas at once
xr = skills_mod.cross_reference("10+ years as CFO in fashion retail, French, MBA, M&A")
check("cross-ref finds Industry", "3121 Fashion accessories" in xr["Industry"])
check("cross-ref finds Function", any("CFO" in f for f in xr["Function"]))
check("cross-ref finds Issue", any("M&A" in i for i in xr["Issue"]))
check("cross-ref finds Education", xr["Education"] == ["MBA"])
check("cross-ref finds Languages", "French" in xr["Languages"])
check("cross-ref finds Years", any("10" in y for y in xr["Years"]))

# candidate extraction on a synthetic CV
_fake_cv = {"id": "f1", "name": "Test CFO", "language": "english",
            "text": "Chief Financial Officer with 18 years experience in food and beverage and retail. "
                     "Led M&A and cost cutting, MBA Bocconi. Languages: English native, French C1. "
                     "Worked at a multinational, listed company.", "profile": {}}
sk = skills_mod.extract_candidate_skills(_fake_cv)
check("extract years ~18", 15 <= sk["Years"] <= 25)
check("extract education MBA", sk["Education"] == 4)
check("extract french level C1", any(l["language"] == "french" and l["level"] == 5 for l in sk["Languages"]))
check("extract industry food", any("FOOD" in i or "Food" in i for i in sk["Industry"]))
check("extract issue M&A", any("M&A" in i for i in sk["Issue"]))
check("extract type listed", any("Listed" in t for t in sk["Type"]))

# collector verdicts: min disqualifies, max ceiling honored, essentials dominate
_pool = {
    "raw": {"A": {"Years": 30.0, "Languages": 3.0, "Industry": 2.0},
            "B": {"Years": 5.0, "Languages": 6.0, "Industry": 2.0}},
    "bell": {"A": {"Years": 95, "Languages": 20, "Industry": 60},
              "B": {"Years": 10, "Languages": 90, "Industry": 60}},
    "skills": {"A": {"Years": 30.0, "Languages": [{"language": "french", "level": 6, "label": "French Native"}],
                        "Industry": ["3000 FOOD"]},
                "B": {"Years": 5.0, "Languages": [{"language": "french", "level": 2, "label": "French Basic"}],
                        "Industry": ["3000 FOOD"]}},
}
_items = [{"text": "10+ years experience", "level": "essential", "area": "Years",
           "min_value": "10 years", "max_value": None},
          {"text": "French", "level": "important", "area": "Languages",
           "min_value": "B2", "max_value": None}]
_payload = skills_mod.run_collector("test", _items,
                                    [{"id": "A", "name": "Ann"}, {"id": "B", "name": "Bob"}],
                                    pool=_pool, save=False)
_ra = next(r for r in _payload["ranked"] if r["id"] == "A")
_rb = next(r for r in _payload["ranked"] if r["id"] == "B")
check("below min -> score 0 and not met",
      _rb["criteria"]["R1"]["score"] == 0 and _rb["criteria"]["R1"]["met"] == 0)
check("at/above min keeps bell score", _ra["criteria"]["R1"]["score"] >= 50)
check("language min B2 honored (native=6 vs basic=2)",
      _ra["criteria"]["R2"]["met"] == 1 and _rb["criteria"]["R2"]["met"] == 0)
check("verdict comment carries evidence + marker status",
      "French C2" in _ra["criteria"]["R2"]["comment"]
      and "meets min" in _ra["criteria"]["R2"]["comment"]
      and "below min" in _rb["criteria"]["R1"]["comment"])
check("essentials dominate ranking", _payload["ranked"][0]["id"] == "A")
check("rank assigned", [_r["rank"] for _r in _payload["ranked"]] == [1, 2])

print("== identity pass: stalled batch rescued by per-doc fallback ==")
from cv_engine import extract as extract_mod2
recs2 = [{"id": "7", "text": "Mario Rossi CV executive ", "error": None}]

def _flaky_json(system, user, model, **kw):
    if getattr(_flaky_json, "first", True):
        _flaky_json.first = False
        raise RuntimeError("stalled batch (simulated timeout)")
    return {"documents": [{"id": "7", "doc_type": "cv", "person_name": "Mario",
                           "language": "italian", "current_title": "CEO"}]}

with patch.object(extract_mod2, "chat_json", side_effect=_flaky_json):
    extract_mod2.extract_identity_all(recs2, "qwen3:8b", concurrency=1)
check("stalled batch doc rescued by fallback",
      recs2[0]["person_name"] == "Mario" and recs2[0]["doc_type"] == "cv")

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
