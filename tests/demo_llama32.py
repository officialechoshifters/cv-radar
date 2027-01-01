"""Quality demo: run the REAL pipeline (extraction -> dedup -> criteria -> scoring -> ranking)
on a handful of real CVs using llama3.2, so the user can judge model quality.

Run:  .venv/Scripts/python tests/demo_llama32.py [model] [n_cvs]
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Make progress prints visible even when stdout is piped
sys.stdout.reconfigure(line_buffering=True)

from cv_engine import config
from cv_engine import scoring as scoring_mod
from cv_engine.criteria import extract_criteria
from cv_engine.dedup import build_candidates
from cv_engine.extract import extract_all
from cv_engine.pdf_utils import extract_text, iter_documents

MODEL = sys.argv[1] if len(sys.argv) > 1 else "llama3.2"

BRIEF = (
    "Interim CEO for a French luxury modelling company. "
    "Essentials: 10+ years as CEO/CFO/senior manager, at least intermediate French, "
    "worked in at least 3 different fashion companies. "
    "Important: expert in communications, history of improving margins, good education. "
    "Nice to have: worked in France or in French fashion companies."
)

WANT = [
    "CV Andrea Colombo ENG.pdf", "CV Andrea Colombo ITA.pdf",          # translation pair
    "200620 CV - Giorgio Pizzorni - Italiano.pdf",                      # Italian
    "20230116 Roberto Magni CV English .pdf",                           # English
    "2025 ITA CV Giuseppe Caruso .pdf",                                 # Italian
    "10596668_cv_CVFRoppoli-Eng2023.pdf",                               # English
    "10493057_cv_AgolzerArturoCV_ITA.pdf",                              # Italian
    "20180101 Pagella Paolo - CV English.pdf",                          # English
    "20210224 CV ENG Andrea Mascellani.pdf",                            # English
]

N = int(sys.argv[2]) if len(sys.argv) > 2 else len(WANT)
WANT = WANT[:N]

t0 = time.time()

# 1. Pick the wanted files from the pool
by_name = {p.name: p for p in iter_documents(config.DEFAULT_CV_FOLDER)}
files = [by_name[n] for n in WANT if n in by_name]
missing = [n for n in WANT if n not in by_name]
print(f"[demo] using {len(files)} real CVs (model={MODEL})")
if missing:
    print(f"[demo] WARNING: not found in pool: {missing}")
colombo_in_want = [n for n in WANT if "Colombo" in n]
if len(colombo_in_want) != 2:
    raise SystemExit("[demo] ABORT: both Colombo files (ENG + ITA) must be in the pool - the dedup demo needs the pair")
if colombo_in_want and any(n in missing for n in colombo_in_want):
    raise SystemExit("[demo] ABORT: a Colombo file is missing from the pool - the dedup demo needs both")

# 2. Extract raw text
records = []
for p in files:
    text, ok, err = extract_text(p)
    records.append({
        "id": str(p.resolve()), "path": str(p), "mtime": p.stat().st_mtime,
        "text": text if ok else "", "error": err if not ok else None,
    })
print(f"[demo] text extracted in {time.time()-t0:.0f}s")
for r in records:
    print(f"  {Path(r['path']).name[:44]:44s} {len(r['text'])} chars")

# 3. LLM profile extraction
t1 = time.time()
print("\n[demo] == EXTRACT (profiles) ==")
extract_all(records, MODEL, progress_cb=lambda d, t, l: print(f"  {d}/{t} {l}"))
print(f"[demo] extraction done in {time.time()-t1:.0f}s")
for r in records:
    print(f"  [{r.get('doc_type')}] {r.get('person_name')} / lang={r.get('language')}")

# 4. Dedup: should merge the Colombo EN/IT pair
t2 = time.time()
cands, _, stats = build_candidates(records)
print(f"\n[demo] == DEDUP ==  ({time.time()-t2:.0f}s)")
print(f"[demo] {len(records)} docs -> {len(cands)} candidates "
      f"({stats['duplicate_groups']} dup groups, {stats['translation_groups']} translation groups)")
for c in cands:
    merged = f"  MERGED {len(c['files'])} files" if len(c["files"]) > 1 else ""
    print(f"  - {c['name']}  lang={c['language']}  is_cv={c['is_cv']}{merged}")

# 5. Criteria from the brief
print("\n[demo] == CRITERIA ==")
t3 = time.time()
criteria = extract_criteria(BRIEF, MODEL)
print(f"[demo] criteria in {time.time()-t3:.0f}s")
for k in ("essential", "important", "nice_to_have"):
    for c in criteria.get(k, []):
        print(f"   [{c.get('id')}] ({k[:4]}) {c.get('label')}: {c.get('description')}")

# 6. Score + rank
print("\n[demo] == SCORE + RANK ==")
t4 = time.time()
ranked = scoring_mod.score_all(cands, criteria, MODEL,
                               progress_cb=lambda d, t, l: print(f"  {d}/{t} {l}"))
print(f"[demo] scored {len(ranked)} candidates in {time.time()-t4:.0f}s\n")

print("===== RANKING (rank 1 = best; worst at bottom) =====")
for c in ranked:
    reason = (c.get("summary_reason") or "").replace("\n", " ")
    print(f"#{c['rank']:2d} E={c['essentials_met']} pts={c['weighted']:3d} "
          f"fit={c.get('overall_fit')}  {c['name'][:32]}")
    print(f"     {reason[:250]}")
    print()

total = time.time() - t0
print(f"[demo] TOTAL: {total:.0f}s for {len(records)} docs, {len(ranked)} candidates")
print("NOTE: rank 1 = best candidate. The app displays this and can flip to worst-first.")
