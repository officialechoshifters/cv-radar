"""Quick inspection of the saved ranking results."""
import json
from pathlib import Path

results = Path("data/last_results.json")
d = json.loads(results.read_text(encoding="utf-8"))
ranked = d["ranked"]

n_path = sum(1 for r in ranked if (r.get("name") or "").startswith("C:"))
n_fit0 = sum(1 for r in ranked if (r.get("overall_fit") or 0) == 0)
n_fail = sum(1 for r in ranked if "Scoring failed" in (r.get("summary_reason") or ""))

dups = {}
for r in ranked:
    key = (r.get("name") or "").strip().lower()
    if key:
        dups.setdefault(key, []).append(r.get("rank"))
dups = {k: v for k, v in dups.items() if len(v) > 1}

print(f"Candidates ranked: {len(ranked)}")
print(f"Names that are file paths (no name extracted): {n_path}")
print(f"Candidates with overall_fit coerced to 0 (model returned null): {n_fit0}")
print(f"Candidates where scoring failed entirely (stub at bottom): {n_fail}")
print("Duplicate names across ranks:", dups if dups else "none")
print()
print("Top 10:")
for r in ranked[:10]:
    print(f"  #{r.get('rank')}  {(r.get('name') or '?')[:40]:<40} "
          f"Ess {r.get('essentials_met')}  Imp {r.get('important_met')}  "
          f"Nic {r.get('nice_met')}  Fit {r.get('overall_fit')}")
