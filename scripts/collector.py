"""Skill Collector CLI — bell-curve grading of the whole pool + brief scoring.

Usage:
    .venv/Scripts/python scripts/collector.py --score
        Extract what every CV shows in each of the 9 skill areas (from
        Skills.xlsx) and grade the pool on a bell curve per area. Cached in
        data/candidate_skills.json + data/pool_scores.json.

    .venv/Scripts/python scripts/collector.py --brief data/brief_collector.txt [--top 25] [--excel]
        Run the collector: cross-reference each essential / important /
        nice-to-have requirement against every skill type, score every
        candidate (bell curve + min/max markers), and print the final ranking.

Brief file format (plain text, sections optional):

    GENERAL:
    <the general idea, free text>

    ESSENTIAL:
    - 10+ years as CFO in manufacturing (min 10 years)
    - French at least B2 (min B2)
    - MBA

    IMPORTANT:
    - M&A experience
    - ...

    NICE TO HAVE:
    - ...

Requirements may carry (min X) / (max X) markers; the skill area is detected
automatically from the words (or set explicitly with a [Function] prefix).
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from cv_engine import config
from cv_engine import index as index_mod
from cv_engine import skills as skills_mod


def _fmt(dt):
    dt = int(dt)
    h, rem = divmod(dt, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def load_candidates():
    idx = index_mod.load_index()
    if not idx or idx.get("version") != index_mod.INDEX_VERSION:
        print("No current index found — build it first with scripts/build_index.py.")
        sys.exit(1)
    return [c for c in idx["candidates"] if c.get("is_cv") and not c.get("needs_ocr")]


def _extract_markers(text):
    """Return (min_value, max_value) from "(min 10 years)" / "(max C1)" markers."""
    min_v = max_v = None
    for m in re.finditer(r"\((min|max)(?:imum)?\s*[:=]?\s*([^()]*)\)", text):
        val = m.group(2).strip()
        if m.group(1) == "min":
            min_v = val or min_v
        else:
            max_v = val or max_v
    if min_v is None or max_v is None:
        m = re.search(r"\b(min|max)(?:imum)?\s*[:=]?\s*([0-9A-Za-z .+\-]+?)\s*$", text)
        if m:
            val = m.group(2).strip()
            if m.group(1) == "min" and min_v is None:
                min_v = val
            elif max_v is None:
                max_v = val
    return min_v, max_v


def parse_brief(text):
    """Parse a brief file into {"general": str, "items": [...]}."""
    general_lines, items, current = [], [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        up = line.upper()
        if re.match(r"^GENERAL\s*:?\s*$", up):
            current = "general"
            continue
        m = re.match(r"^(ESSENTIALS?|IMPORTANTS?|NICE\s*[- ]*TO\s*HAVE|NICE)\s*:?\s*$", up)
        if m:
            key = m.group(1).lower()
            current = "essential" if key.startswith("essential") else \
                ("important" if key.startswith("important") else "nice_to_have")
            continue
        if current == "general":
            general_lines.append(line)
            continue
        if current is None:
            continue
        # strip a bullet / numbered-list marker only ("- ", "1. ", "1) ") —
        # never digits glued to the text ("10+ years" must keep its 10)
        text_item = re.sub(r"^\s*(?:[-*•▪◦]|\d+[.)])\s+", "", line).strip()
        if not text_item:
            continue
        area = None
        am = re.match(r"^\[([A-Za-z ]+)\]\s*(.*)$", text_item)
        if am and am.group(1).strip().lower() in {a.lower() for a in skills_mod.AREAS}:
            area = next(a for a in skills_mod.AREAS if a.lower() == am.group(1).strip().lower())
            text_item = am.group(2).strip()
        min_v, max_v = _extract_markers(text_item)
        # strip the marker text itself from the requirement text
        text_item = re.sub(r"\((?:min|max)(?:imum)?\s*[:=]?\s*[^()]*\)", "", text_item)
        text_item = re.sub(r"\s*\b(?:min|max)(?:imum)?\s*[:=]?\s*[^()]*$", "", text_item).strip()
        text_item = re.sub(r"\s+", " ", text_item)
        if text_item:
            items.append({"text": text_item, "level": current, "area": area,
                          "min_value": min_v, "max_value": max_v})
    return {"general": "\n".join(general_lines).strip(), "items": items}


def write_excel(payload, path):
    """Write collector_report.xlsx: Collector / Bell curves / Pool / Taxonomy."""
    from cv_engine.excel_export import collector_write_excel
    return collector_write_excel(payload, path)


def main():
    ap = argparse.ArgumentParser(description="Skill collector (Skills.xlsx bell-curve engine).")
    ap.add_argument("--score", action="store_true", help="Extract skills + bell curves for the whole pool")
    ap.add_argument("--brief", metavar="FILE", help="Path to a collector brief text file")
    ap.add_argument("--top", type=int, default=25, help="Rows to print (default 25)")
    ap.add_argument("--excel", action="store_true", help="Write data/collector_report.xlsx")
    ap.add_argument("--force", action="store_true", help="Re-extract skills, ignoring the cache")
    args = ap.parse_args()

    if not args.score and not args.brief:
        ap.print_help()
        return 1

    t0 = time.time()
    candidates = load_candidates()
    print(f"Pool: {len(candidates)} CV candidates", flush=True)

    if args.score or not skills_mod.load_pool_scores():
        pool = skills_mod.score_pool(candidates, force=args.force)
        print(f"\n✔ Skills extracted + bell curves computed in {_fmt(time.time() - t0)}s")
        print(f"{'Area':<14} {'min':>5} {'p25':>5} {'median':>6} {'mean':>6} "
              f"{'p75':>5} {'max':>5}   (raw values across the pool)")
        for a in skills_mod.AREAS:
            st = pool["stats"][a]
            print(f"{a:<14} {st['min']:>5} {st['p25']:>5} {st['median']:>6} "
                  f"{st['mean']:>6} {st['p75']:>5} {st['max']:>5}")
        if not args.brief:
            return 0
    else:
        pool = skills_mod.load_pool_scores()
        print(f"✔ Using cached pool scores ({len(pool['raw'])} candidates)")

    if not args.brief:
        return 0

    text = Path(args.brief).read_text(encoding="utf-8")
    parsed = parse_brief(text)
    if not parsed["items"]:
        print("Brief file has no requirements — use ESSENTIAL:/IMPORTANT:/NICE TO HAVE: sections.")
        return 1

    def cb(done, total, label):
        print(f"   {label}", flush=True)

    payload = skills_mod.run_collector(parsed["general"], parsed["items"],
                                       candidates, pool=pool, progress_cb=cb)
    items, ranked = payload["items"], payload["ranked"]

    print(f"\n✔ Collector ran in {_fmt(time.time() - t0)}s — {len(items)} requirements, "
          f"{len(ranked)} candidates scored.")
    print("\n=== REQUIREMENTS (cross-referenced against every skill type) ===")
    for i, it in enumerate(items, 1):
        refs = {a: v for a, v in it["cross"].items() if v}
        ref_str = "; ".join(f"{a}: {', '.join(v)}" for a, v in refs.items()) or "—"
        mm = (f"  [min {it.get('min_s') or it['min_value']}]" if it["min_value"] else "") + \
             (f"  [max {it.get('max_s') or it['max_value']}]" if it["max_value"] else "")
        print(f"  R{i} [{it['level']:<11}] {it['text'][:70]}{mm}")
        print(f"       area={it['area']}  →  {ref_str[:150]}")

    print(f"\n=== RANKED (top {min(args.top, len(ranked))}) ===")
    hdr = f"{'#':>3}  {'Name':<28} {'Ess':>3} {'Wt':>3} {'Avg':>4}  "
    hdr += " ".join(f"{it['text'][:18]:<20}" for it in items)
    print(hdr)
    for r in ranked[:args.top]:
        name = (r.get("name") or "?")[:28]
        line = f"{r['rank']:>3}  {name:<28} {r['essentials_met']:>3} " \
               f"{r['weighted']:>3} {r['avg_score']:>4}  "
        for i, it in enumerate(items):
            v = r["criteria"].get(f"R{i + 1}", {})
            line += f"{str(v.get('score', 0)) + ('*' if v.get('met') else ''):<20}"
        print(line.rstrip())

    if args.excel:
        path = write_excel(payload, config.DATA_DIR / "collector_report.xlsx")
        print(f"\n✔ Excel written to {path}")
    print(f"\n✔ Results saved to {skills_mod.COLLECTOR_RESULTS_FILE}")
    print(f"Total: {_fmt(time.time() - t0)}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
