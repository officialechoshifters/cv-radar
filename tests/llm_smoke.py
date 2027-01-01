"""End-to-end smoke test: extract real CVs, build criteria from a brief, score.

Run:  .venv/Scripts/python tests/llm_smoke.py [model] [n_cvs]
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cv_engine import criteria as criteria_mod
from cv_engine import scoring as scoring_mod
from cv_engine.extract import extract_all
from cv_engine.pdf_utils import extract_text, iter_documents

from pathlib import Path
Path("data").mkdir(exist_ok=True)

MODEL = sys.argv[1] if len(sys.argv) > 1 else "llama3.2"
N = int(sys.argv[2]) if len(sys.argv) > 2 else 6

BRIEF = ("Interim CFO for a French fashion company. Essentials: 10+ years as CFO/senior "
         "manager, speaks at least intermediate French, worked in at least 3 different "
         "fashion companies. Important: turnaround experience, improving margins. "
         "Nice to have: good education, has worked in France.")

paths = [p for p in iter_documents(Path("CV for test"))
         if p.suffix.lower() in (".pdf", ".docx", ".txt")][:N]
print(f"model={MODEL}  docs={len(paths)}")
for p in paths:
    print("  -", p.name)

records = []
for i, p in enumerate(paths):
    text, ok, err = extract_text(p)
    records.append({
        "id": f"t{i:02d}", "path": str(p), "mtime": 0, "size": 0,
        "text": text if ok else "", "error": err if not ok else None,
    })

t0 = time.time()
print("\n== EXTRACT ==")
extract_all(records, MODEL)
print(f"extract done in {time.time()-t0:.0f}s")
for r in records:
    print(f"  {r['id']} [{r.get('doc_type')}] {r.get('person_name')} / {r.get('language')}")

print("\n== CRITERIA ==")
t0 = time.time()
criteria = criteria_mod.extract_criteria(BRIEF, MODEL)
print(f"criteria in {time.time()-t0:.0f}s")
for k in ("essential", "important", "nice_to_have"):
    print(f"  {k}: {[c.get('label') for c in criteria.get(k, [])]}")

print("\n== SCORE ==")
candidates = []
for r in records:
    if r.get("doc_type") == "cv":
        candidates.append({
            "id": r["id"], "name": r.get("person_name") or r["path"],
            "language": r.get("language", ""), "files": [r["path"]],
            "text": r["text"], "profile": r.get("profile", {}),
            "implicit": r.get("implicit_competencies", []),
            "is_cv": True, "needs_ocr": False,
        })
t0 = time.time()
ranked = scoring_mod.score_all(candidates, criteria, MODEL)
print(f"scored {len(ranked)} candidates in {time.time()-t0:.0f}s")
for c in ranked:
    print(f"  #{c['rank']} {c['name'][:30]:30s} E={c['essentials_met']} "
          f"score={c['weighted']} fit={c.get('overall_fit')} :: "
          f"{(c.get('summary_reason') or '')[:90]}")

with open("data/smoke_results.json", "w", encoding="utf-8") as f:
    json.dump({"criteria": criteria, "ranked": ranked}, f, ensure_ascii=False, indent=1)
print("\nsaved data/smoke_results.json")
