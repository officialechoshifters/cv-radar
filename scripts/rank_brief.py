"""Rank the candidate pool against a client brief, from the terminal.

Usage:
    .venv/Scripts/python scripts/rank_brief.py --brief data/brief_interim_cfo.txt [--top 40] [--model qwen3:8b] [--save]

Pipeline (identical to the app's "Rank candidates" flow):
    brief -> criteria (essential/important/nice-to-have) -> semantic pre-filter
    -> deep-score top N -> enrich profiles for the shortlist -> print ranked table.

With --save, also writes data/last_results.json in the exact format the app
restores on load, so opening the browser app afterwards shows these results.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Windows consoles default to cp1252, which cannot encode arrows/emoji.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from cv_engine import config
from cv_engine import criteria as criteria_mod
from cv_engine import index as index_mod
from cv_engine.ollama_client import ensure_model_loaded
from cv_engine import scoring as scoring_mod


class _Tee:
    """Write to several streams at once (terminal + log file)."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):
        for st in self.streams:
            st.write(s)

    def flush(self):
        for st in self.streams:
            st.flush()


def _write_results(brief, criteria, results, model, pool_size):
    """Persist results in the exact format the app restores on load."""
    payload = {
        "brief": brief,
        "criteria": criteria,
        "ranked": results,
        "model": model,
        "pool_size": pool_size,
        "timestamp": time.time(),
    }
    config.RESULTS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                   encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Rank the pool against a client brief.")
    ap.add_argument("--brief", required=True, help="Path to a UTF-8 text file with the brief")
    ap.add_argument("--top", type=int, default=config.PRE_FILTER_TOP_N,
                    help=f"Candidates deep-scored (default {config.PRE_FILTER_TOP_N})")
    ap.add_argument("--model", default=config.DEFAULT_MODEL,
                    help=f"Ollama model (default {config.DEFAULT_MODEL})")
    ap.add_argument("--save", action="store_true",
                    help="Write data/last_results.json so the app restores these results")
    ap.add_argument("--excel", action="store_true",
                    help="Also write data/last_results.xlsx with per-skill scores and comments")
    ap.add_argument("--worst-first", action="store_true",
                    help="Print worst-to-best instead of best-first")
    ap.add_argument("--log", metavar="FILE",
                    help="also append progress to FILE (useful when run detached)")
    args = ap.parse_args()

    if args.log:
        try:
            Path(args.log).parent.mkdir(parents=True, exist_ok=True)
            _fh = open(args.log, "a", encoding="utf-8")
            sys.stdout = _Tee(sys.stdout, _fh)
            sys.stderr = _Tee(sys.stderr, _fh)
        except OSError as e:
            print(f"WARNING: cannot write log {args.log}: {e}", flush=True)

    t_start = time.time()

    idx = index_mod.load_index()
    if not idx:
        print("No index found — build it first with scripts/build_index.py.")
        return 1
    if idx.get("version") != index_mod.INDEX_VERSION:
        print("Index is from an old pipeline — rebuild it with scripts/build_index.py.")
        return 1
    built = time.strftime("%Y-%m-%d %H:%M", time.localtime(idx.get("built_at", 0)))
    print(f"Index: {idx['stats']['documents']} files → {idx['stats']['candidates']} "
          f"candidates (built {built})")

    brief = Path(args.brief).read_text(encoding="utf-8").strip()
    if not brief:
        print("Brief file is empty.")
        return 1
    print(f"Brief ({len(brief)} chars): {brief.splitlines()[0][:110]}...")

    candidates = [c for c in idx["candidates"]
                  if c.get("is_cv") and not c.get("needs_ocr")]

    # 0) Warm the model so the criteria phase timing is honest (no first-call load)
    print("Warming model...", flush=True)
    ensure_model_loaded(args.model)

    # 1) Criteria
    t = time.time()
    criteria = criteria_mod.extract_criteria(brief, args.model)
    dt = time.time() - t
    print(f"\n✔ Criteria extracted in {dt:.1f}s — "
          f"{len(criteria['essential'])} essential / {len(criteria['important'])} "
          f"important / {len(criteria['nice_to_have'])} nice-to-have "
          f"[brief language: {criteria.get('brief_language', '?')}]")
    for key in ("essential", "important", "nice_to_have"):
        for c in criteria.get(key) or []:
            print(f"   [{c.get('id')}] {c.get('label', '')}: "
                  f"{(c.get('description') or '')[:100]}")

    # 2) Semantic pre-filter (fast, no LLM generation)
    t = time.time()
    query = brief + "\n\n" + "\n".join(
        f"{c.get('label', '')}: {c.get('description', '')}"
        for key in ("essential", "important", "nice_to_have")
        for c in criteria.get(key) or [])
    top_ids, all_scored = index_mod.prefilter(idx, query, args.top)
    sim_by_id = dict(all_scored)
    shortlist = [c for c in candidates if c["id"] in set(top_ids)]
    print(f"\n✔ Pre-filtered {len(candidates)}-person pool in {time.time() - t:.1f}s "
          f"→ deep-scoring top {len(shortlist)}")

    # 3) Deep scoring (the slow pass)
    t = time.time()
    def cb(done, total, label):
        print(f"   {label} ({done}/{total})", flush=True)

    results = scoring_mod.score_all(shortlist, criteria, args.model, progress_cb=cb)
    dt_score = time.time() - t
    print(f"\n✔ Deep-scored {len(results)} candidates in {dt_score:.1f}s "
          f"({dt_score / max(len(results), 1):.1f}s per candidate)")

    # Persist the ranking BEFORE the slow profile pass, so an interrupted run
    # never loses the scores the user waited for (final save overwrites this).
    if args.save:
        _write_results(brief, criteria, results, args.model, len(candidates))
        print("   (ranking saved to disk — profiles still enriching)", flush=True)

    # 4) Full profiles for the shortlist leaders (cached into the index)
    t = time.time()
    index_mod.enrich_profiles(idx, [c["id"] for c in results[:config.PROFILE_TOP_N]],
                              args.model, progress_cb=cb)
    dt_prof = time.time() - t
    print(f"✔ Enriched profiles for top {min(config.PROFILE_TOP_N, len(results))} "
          f"in {dt_prof:.1f}s")

    # Attach the same fields the app reads (implicit, profile, pool_sim).
    by_id = {c["id"]: c for c in idx["candidates"]}
    for r in results:
        nc = by_id.get(r["id"])
        if nc:
            r["implicit"] = nc.get("implicit", [])
            r["profile"] = nc.get("profile", {})
        r["pool_sim"] = round(sim_by_id.get(r["id"], 0.0), 3)

    # 5) Print table (score_all already returns best-first, like the app)
    order = results if not args.worst_first else results[::-1]
    print(f"\n=== RANKED ({'worst first' if args.worst_first else 'best first'}) ===")
    print(f"{'#':>2}  {'Name':<26} {'Ess':>3} {'Wt':>3} {'Cmp':>3} {'Fit':>3} {'Sim':>5}  "
          f"{'Lang':<9}  Reason")
    for r in order:
        name = (r.get("name") or "?")[:26]
        reason = (r.get("summary_reason") or "").replace("\n", " ")[:64]
        print(f"{r.get('rank', 0):>2}  {name:<26} "
              f"{r.get('essentials_met', 0):>3} {r.get('weighted', 0):>3} "
              f"{r.get('company_score', 0):>3} "
              f"{r.get('overall_fit', 0):>3} {str(r.get('pool_sim', '')):>5}  "
              f"{(r.get('language') or '')[:9]:<9}  {reason}")

    if args.save:
        _write_results(brief, criteria, results, args.model, len(candidates))
        print(f"\n✔ Saved to {config.RESULTS_FILE} — open the app to browse these "
              f"results there (it auto-restores them).")

    if args.excel:
        from cv_engine import excel_export
        path = excel_export.write_excel(results, criteria, config.EXCEL_FILE)
        print(f"✔ Excel written to {path} — per-skill scores as % with comments, "
              f"plus an 'everything else' column.")

    print(f"\nTotal: {time.time() - t_start:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
