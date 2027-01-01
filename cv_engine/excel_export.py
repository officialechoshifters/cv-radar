"""Excel (.xlsx) export of the ranked candidate list.

Layout per the user's spec:
- three general columns right after Language: Essential met, Important met and
  Nice-to-have met, each shown as "met/total" (how many of the category's
  criteria the candidate met out of the max), like the JSON's
  essentials_met / important_met / nice_met,
- "Company experience (/3)" + comment: 1 point each for having worked in
  management consulting, in a multinational / large structured group, and in a
  small or medium enterprise (this score also counts toward the overall
  ranking, see scoring.rank_candidates),
- one score column ("X%") per skill criterion (0% when the skill is missing),
- one comment column per skill stating what the candidate actually did
  (e.g. "C2", "5 years in retail (Safilo)"),
- a final "Everything else" column with notable extras the brief did not ask
  for (profile title, key skills, languages, implied competencies, achievements).
"""
import io

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill


def criteria_order(criteria):
    """All criteria in display order: essential, important, nice-to-have."""
    out = []
    for key in ("essential", "important", "nice_to_have"):
        out.extend(criteria.get(key) or [])
    return out


def skill_score(verdict):
    """Score as percentage (0-100) for a criterion verdict, with safe fallbacks.

    Prefers the model's 0-100 'score'; falls back to met/not-met (100 or 0)
    for results produced before scoring became score-based.
    """
    if not isinstance(verdict, dict):
        return 0
    s = verdict.get("score")
    if s is None:
        return 100 if verdict.get("met") else 0
    try:
        s = float(s)
    except (TypeError, ValueError):
        return 100 if verdict.get("met") else 0
    return max(0.0, min(100.0, s))


def skill_comment(verdict):
    """Short 'what they did' comment for a criterion verdict."""
    if not isinstance(verdict, dict):
        return ""
    return verdict.get("comment") or verdict.get("evidence") or ""


def met_count(verds, crits):
    """How many of the criteria in `crits` the candidate met (verdict met=1)."""
    n = 0
    for c in crits:
        v = verds.get(c.get("id"))
        if isinstance(v, dict) and v.get("met"):
            n += 1
    return n


def met_totals(r, criteria):
    """(essential, important, nice) met/total strings for one candidate row."""
    verds = r.get("criteria") or {}
    return tuple(
        f"{met_count(verds, criteria.get(k) or [])}/{len(criteria.get(k) or [])}"
        for k in ("essential", "important", "nice_to_have")
    )


def company_score(r):
    """0-3 company-experience score: consulting + multinational + SME.

    Independent of scoring.rank_candidates so the Excel is robust to older
    JSON that predates the company_experience field (missing -> 0).
    """
    ce = r.get("company_experience")
    if not isinstance(ce, dict):
        return 0
    return sum(1 for k in ("management_consulting", "multinational", "sme")
               if ce.get(k) in (1, "1", True))


def _company_mix(p):
    """Short 'multinational · SME · consulting' summary from the profile flags."""
    ce = p.get("company_experience") or {}
    labels = []
    if ce.get("management_consulting") in (1, "1", True):
        labels.append("consulting")
    if ce.get("multinational") in (1, "1", True):
        labels.append("multinational")
    if ce.get("sme") in (1, "1", True):
        labels.append("SME")
    return ", ".join(labels)


def extra_text(c):
    """'Everything else' column: profile bits the brief did not ask for."""
    p = c.get("profile") or {}
    bits = []
    if p.get("current_title"):
        bits.append(p["current_title"])
    if p.get("current_company"):
        bits.append(f"now at {p['current_company']}")
    if p.get("seniority") and p.get("seniority") != "Unknown":
        bits.append(p["seniority"])
    # Work history: company + duration, newest first.
    for role in (p.get("work_history") or [])[:5]:
        if not isinstance(role, dict):
            continue
        comp = (role.get("company") or "").strip()
        if not comp:
            continue
        yrs = role.get("years")
        if isinstance(yrs, str):
            try:
                yrs = float(yrs)
            except (TypeError, ValueError):
                yrs = None
        bit = f"{comp}" + (f" ({yrs:g}y)" if isinstance(yrs, (int, float)) else "")
        bits.append(bit)
    mix = _company_mix(p)
    if mix:
        bits.append(f"company mix: {mix}")
    bits.extend(p.get("certifications") or [])
    bits.extend(p.get("key_skills") or [])
    for lang in p.get("languages_spoken") or []:
        bits.append(f"{lang.get('language', '')} ({lang.get('level', '')})".strip())
    for im in c.get("implicit") or []:
        if isinstance(im, dict) and im.get("competency"):
            bits.append(f"implied: {im['competency']}")
    bits.extend((p.get("achievements") or [])[:3])
    seen, uniq = set(), []
    for b in bits:
        b = (b or "").strip()
        if b and b.lower() not in seen:
            seen.add(b.lower())
            uniq.append(b)
    return " · ".join(uniq[:25])


def build_table(results, criteria):
    """One row per candidate with score + comment columns per skill.

    Column layout: Rank, Name, Language, then "Essential met" / "Important met" /
    "Nice-to-have met" as "met/total", then "Company experience (/3)" + comment,
    then per criterion "<label> (%)" and "<label> — comment", then
    "Everything else (not asked)", "Fit (1-10)", "Why".
    """
    crit = criteria_order(criteria)
    cols = ["Rank", "Name", "Language",
            "Essential met", "Important met", "Nice-to-have met",
            "Company experience (/3)", "Company experience — comment"]
    for c in crit:
        label = c.get("label") or c.get("id", "?")
        cols.append(f"{label} (%)")
        cols.append(f"{label} — comment")
    cols += ["Everything else (not asked)", "Fit (1-10)", "Why"]

    rows = []
    for r in results:
        verds = r.get("criteria") or {}
        row = [r.get("_rank") or r.get("rank", ""),
               r.get("name", ""),
               r.get("language", "")]
        row.extend(met_totals(r, criteria))
        row.append(company_score(r))
        row.append((r.get("company_comment") or "")[:200])
        for c in crit:
            v = verds.get(c.get("id"))
            row.append(skill_score(v))
            row.append(skill_comment(v))
        row += [extra_text(r),
                r.get("overall_fit", ""),
                (r.get("summary_reason") or "")[:400]]
        rows.append(row)
    return pd.DataFrame(rows, columns=cols)


def write_excel(results, criteria, path):
    """Write the ranked list to an .xlsx file (path string or file-like)."""
    df = build_table(results, criteria)
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Ranking")
        ws = writer.sheets["Ranking"]
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F4E78")
        ws.freeze_panes = "A2"
        wrap_cols = {i for i, col in enumerate(df.columns, 1)
                     if col.endswith("comment") or col.startswith("Everything")
                     or col == "Why"}
        for i, col in enumerate(df.columns, 1):
            width = df[col].astype(str).str.len().max() + 2 if len(df) else 12
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = \
                max(8, min(70, width))
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if cell.column in wrap_cols:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
    return path


def to_excel_bytes(results, criteria):
    """Serialise the table to .xlsx bytes for a download button."""
    buf = io.BytesIO()
    write_excel(results, criteria, buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Skill Collector export (Skills.xlsx bell-curve engine)
# ---------------------------------------------------------------------------
def collector_write_excel(payload, path):
    """Write a collector run to .xlsx: Collector / Bell curves / Pool / Taxonomy."""
    return _write_collector_excel(payload, path)


def collector_report_bytes(payload):
    """Serialise a collector run to .xlsx bytes: Collector / Bell curves / Pool / Taxonomy."""
    buf = io.BytesIO()
    _write_collector_excel(payload, buf)
    return buf.getvalue()


def _write_collector_excel(payload, path):
    from . import skills as skills_mod
    ranked = payload["ranked"]
    items = payload["items"]
    pool = skills_mod.load_pool_scores()
    stats = pool["stats"] if pool else {}
    name_by_id = {r["id"]: r["name"] for r in ranked}

    # ---- Collector sheet: rank + per-requirement scores (met colour-coded) ----
    cols = ["Rank", "Name", "Language", "Essentials met", "Important met",
            "Nice met", "Weighted", "Avg score"]
    for i in range(1, len(items) + 1):
        cols.append(f"R{i} (%)")
        cols.append(f"R{i} met")
        cols.append(f"R{i} — comment")
    for a in skills_mod.AREAS:
        cols.append(f"{a} (raw)")
        cols.append(f"{a} (bell)")
    rows = []
    for r in ranked:
        row = [r["rank"], r["name"], r["language"], r["essentials_met"],
               r["important_met"], r["nice_met"], r["weighted"], r["avg_score"]]
        for i in range(1, len(items) + 1):
            v = r["criteria"].get(f"R{i}", {})
            row.append(v.get("score", 0))
            row.append("✔" if v.get("met") else "✘")
            row.append(v.get("comment", ""))
        if pool:
            for a in skills_mod.AREAS:
                row.append(pool["raw"].get(r["id"], {}).get(a, ""))
                row.append(pool["bell"].get(r["id"], {}).get(a, ""))
        rows.append(row)
    df_rank = pd.DataFrame(rows, columns=cols)

    # ---- Bell curves sheet ----
    rows = []
    for a in skills_mod.AREAS:
        st = stats.get(a, {})
        rows.append({"Area": a, "Candidates": st.get("n", ""), "Min": st.get("min", ""),
                     "P25": st.get("p25", ""), "Median": st.get("median", ""),
                     "Mean": st.get("mean", ""), "P75": st.get("p75", ""),
                     "Max": st.get("max", ""), "Mean (nonzero)": st.get("mean_nonzero", "")})
    df_curve = pd.DataFrame(rows)

    # ---- Pool sheet: every candidate, every area (raw + bell), with names ----
    rows = []
    if pool:
        for cid, raw in pool["raw"].items():
            row = {"Candidate": cid, "Name": name_by_id.get(cid, "")}
            for a in skills_mod.AREAS:
                row[f"{a} raw"] = raw.get(a, "")
                row[f"{a} bell"] = pool["bell"].get(cid, {}).get(a, "")
            rows.append(row)
    df_pool = pd.DataFrame(rows)

    # ---- Taxonomy sheet ----
    rows = []
    for a in skills_mod.AREAS:
        for e in skills_mod.area_entries(a):
            rows.append({"Area": a, "Id": e.get("id", ""), "Label": e.get("label", ""),
                         "Level": e.get("level", 1), "Parent": e.get("parent", "")})
    df_tax = pd.DataFrame(rows)

    # ---- Requirements sheet: how each was cross-referenced ----
    rows = []
    for i, it in enumerate(items, 1):
        refs = {a: v for a, v in it["cross"].items() if v}
        rows.append({"Id": f"R{i}", "Level": it["level"], "Area": it["area"],
                     "Min": it.get("min_s") or it.get("min_value") or "",
                     "Max": it.get("max_s") or it.get("max_value") or "",
                     "Requirement": it["text"],
                     "Cross-referenced skills": "; ".join(
                         f"{a}: {', '.join(v)}" for a, v in refs.items())})
    df_reqs = pd.DataFrame(rows)

    # ---- Brief sheet ----
    df_brief = pd.DataFrame({"General idea": [(payload.get("general") or "")]})

    _GREEN = PatternFill("solid", fgColor="C6EFCE")
    _RED = PatternFill("solid", fgColor="FFC7CE")
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        df_rank.to_excel(writer, index=False, sheet_name="Collector")
        df_curve.to_excel(writer, index=False, sheet_name="Bell curves")
        df_pool.to_excel(writer, index=False, sheet_name="Pool")
        df_tax.to_excel(writer, index=False, sheet_name="Taxonomy")
        df_reqs.to_excel(writer, index=False, sheet_name="Requirements")
        df_brief.to_excel(writer, index=False, sheet_name="Brief")
        for sheet in writer.sheets:
            ws = writer.sheets[sheet]
            for cell in ws[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="1F4E78")
            ws.freeze_panes = "A2"
        ws = writer.sheets["Collector"]
        # colour the met columns and widen the score columns
        met_cols = [i + 1 for i, col in enumerate(df_rank.columns) if col.endswith(" met")]
        comment_cols = {i + 1 for i, col in enumerate(df_rank.columns) if col.endswith("comment")}
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                if cell.column in met_cols:
                    cell.fill = _GREEN if cell.value == "✔" else _RED
                if cell.column in comment_cols:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
                elif cell.column > 1 and cell.column <= len(cols):
                    cell.alignment = Alignment(vertical="top")
        widths = {"Rank": 6, "Name": 28, "Language": 10, "Essentials met": 10,
                  "Important met": 10, "Nice met": 10, "Weighted": 8, "Avg score": 8}
        for i, col in enumerate(df_rank.columns, 1):
            if col.endswith("comment"):
                ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = 48
                continue
            base = widths.get(col, 12)
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = \
                max(base, 8 + 2 * (col.startswith("R")))
        for sheet in ("Requirements", "Brief"):
            ws2 = writer.sheets[sheet]
            for col_cells in ws2.columns:
                letter = col_cells[0].column_letter
                ws2.column_dimensions[letter].width = \
                    max(18, min(90, max((len(str(c.value or "")) for c in col_cells), default=10) + 2))
    return path
