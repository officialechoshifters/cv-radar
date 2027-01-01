"""CV Radar — local AI ranking of interim-manager CVs via Ollama.

Run with:  streamlit run app.py
"""
import json
import time
from pathlib import Path

import streamlit as st

from cv_engine import config
from cv_engine import criteria as criteria_mod
from cv_engine import embed as embed_mod
from cv_engine import excel_export
from cv_engine import index as index_mod
from cv_engine import scoring as scoring_mod
from cv_engine import skills as skills_mod
from cv_engine.ollama_client import ensure_model_loaded, list_models, server_alive

st.set_page_config(page_title="CV Radar — Interim Manager Ranking", layout="wide")

# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------
st.session_state.setdefault("folder", str(config.DEFAULT_CV_FOLDER))
st.session_state.setdefault("model", config.DEFAULT_MODEL)
st.session_state.setdefault("index", None)          # built index dict
st.session_state.setdefault("results", None)        # ranked scored list
st.session_state.setdefault("criteria", None)       # criteria dict for last run
st.session_state.setdefault("brief", "")
st.session_state.setdefault("vetoes", {})           # {cand_id: {crit_id: False}}
st.session_state.setdefault("excluded", set())      # candidate ids excluded by user
st.session_state.setdefault("flash", None)          # one-shot status message
st.session_state.setdefault("top_n", config.PRE_FILTER_TOP_N)
st.session_state.setdefault("pool_size", 0)
st.session_state.setdefault("collector_items", [{"text": "", "level": "essential",
                                                   "area": "Auto", "min": "", "max": ""}])
st.session_state.setdefault("collector_results", None)
st.session_state.setdefault("collector_general", "")


# ---------------------------------------------------------------------------
# Callbacks (run BEFORE the rerun, so state is fresh when the UI recomputes)
# ---------------------------------------------------------------------------
def _apply_veto(cid, k):
    on = st.session_state.get(f"veto_{cid}_{k}", True)
    st.session_state.vetoes.setdefault(cid, {})[k] = on


def _apply_exclude(cid):
    on = st.session_state.get(f"excl_{cid}", False)
    if on:
        st.session_state.excluded.add(cid)
    else:
        st.session_state.excluded.discard(cid)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_index():
    if st.session_state.index is None:
        st.session_state.index = index_mod.load_index()
    return st.session_state.index


def crit_label(criteria, crit_id):
    """Look up the human label for a criterion id across the three lists."""
    for key in ("essential", "important", "nice_to_have"):
        for c in criteria.get(key) or []:
            if c.get("id") == crit_id:
                return c.get("label", "")
    return ""


def effective_score(c):
    """Recompute a candidate's score honoring user vetoes (unchecked = removed)."""
    vetoes = st.session_state.vetoes.get(c["id"], {})
    crit = c.get("criteria") or {}
    ess = imp = nic = 0
    for k, v in crit.items():
        if vetoes.get(k, True) is False:
            continue
        if not v.get("met"):
            continue
        if k.startswith("E"):
            ess += 1
        elif k.startswith("I"):
            imp += 1
        elif k.startswith("N"):
            nic += 1
    return ess, 3 * imp + nic, c.get("overall_fit", 0)


def save_results(results, criteria, brief):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "brief": brief,
        "criteria": criteria,
        "ranked": results,
        "model": st.session_state.model,
        "pool_size": st.session_state.pool_size,
        "timestamp": time.time(),
    }
    config.RESULTS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                   encoding="utf-8")


def load_saved_results():
    if config.RESULTS_FILE.exists():
        try:
            return json.loads(config.RESULTS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None




# ---------------------------------------------------------------------------
# Skill Collector tab — brief (general idea + essentials/importants/nice) →
# cross-reference against every skill type in Skills.xlsx → bell-curve scores.
# ---------------------------------------------------------------------------
def _collector_area_options():
    return ["Auto"] + skills_mod.AREAS


def _add_collector_item():
    st.session_state.collector_items.append(
        {"text": "", "level": "essential", "area": "Auto", "min": "", "max": ""})


def _remove_collector_item(i):
    del st.session_state.collector_items[i]


_LEVEL_COLORS = {"essential": ":red[", "important": ":orange[", "nice_to_have": ":green["}
_LEVEL_LABELS = {"essential": "Essential", "important": "Important", "nice_to_have": "Nice to have"}


def render_collector(idx):
    st.header("🧲 Skill collector")
    st.caption("Write your brief the way you think it: a **general idea**, then "
               "**essentials**, **importants** and **nice-to-haves**. Every requirement "
               "is cross-referenced against every skill type in `Skills.xlsx` "
               "(Industry · Function · Issue · Education · International experience · "
               "Languages · Experience years · Experience type · Soft skills), and "
               "every CV is graded on a **bell curve per area** — most candidates "
               "land in the middle, the exceptional ones at the top. Min / max "
               "markers (`min 10 years`, `max C1`) are honored.")

    if not idx:
        st.info("Build the CV index first (sidebar).")
        return

    # ---- Pool status / (re)compute ----
    pool = skills_mod.load_pool_scores()
    if pool is None:
        st.warning("The pool has not been graded yet — run it once (fast, no LLM):")
        if st.button("📊 Grade the whole pool on a bell curve per area", type="primary"):
            cands = [c for c in idx["candidates"] if c.get("is_cv") and not c.get("needs_ocr")]
            bar = st.progress(0.0, text="Extracting skills from every CV...")
            def cb(done, total, label):
                bar.progress(min(done / max(total, 1), 1.0), text=label)
            try:
                skills_mod.score_pool(cands, progress_cb=cb)
                st.session_state.flash = "Pool graded — bell curves ready."
                st.rerun()
            except Exception as e:
                st.error(f"Pool scoring failed: {e}")
    else:
        st.success(f"Pool graded: **{len(pool['raw'])} candidates** on "
                   f"{len(skills_mod.AREAS)} skill areas (bell curves cached).")
        with st.expander("📈 Bell curves per area — pool distribution"):
            import pandas as _pd
            stats = pool.get("stats") or {}
            if stats:
                st.dataframe(_pd.DataFrame(stats).T, use_container_width=True)
            # histogram of bell scores per area (the actual bell shape)
            import numpy as _np
            for area in skills_mod.AREAS:
                vals = [pool["bell"][cid][area] for cid in pool["bell"]]
                counts, edges = _np.histogram(vals, bins=10, range=(0, 100))
                hist = _pd.Series(counts, index=[f"{int(edges[i])}-{int(edges[i + 1])}"
                                                  for i in range(10)])
                st.markdown(f"**{area}** — distribution of bell scores (1-100)")
                st.bar_chart(hist)

    # ---- Brief input ----
    st.subheader("Your brief")
    st.session_state.collector_general = st.text_area(
        "General idea", value=st.session_state.collector_general, height=90,
        placeholder="e.g. Interim CFO for an Italian industrial group — set up FP&A/controlling "
                    "for the plants, support the transformation plan, act as business partner to the CEO.")

    st.markdown("**Requirements** — one per row; the skill area is detected automatically "
                "(override with the dropdown). Markers like `(min 10 years)` or `(max C1)` "
                "go in the min / max boxes.")
    items = st.session_state.collector_items
    for i, item in enumerate(items):
        c1, c2, c3, c4, c5, c6 = st.columns([4.2, 1.3, 1.4, 1.0, 1.0, 0.5])
        with c1:
            item["text"] = st.text_input(
                "Requirement", key=f"col_{i}_text", value=item["text"],
                label_visibility="collapsed",
                placeholder="e.g. 10+ years as CFO in manufacturing")
        with c2:
            item["level"] = st.selectbox(
                "Level", list(_LEVEL_LABELS), key=f"col_{i}_level",
                index=list(_LEVEL_LABELS).index(item["level"])
                if item["level"] in _LEVEL_LABELS else 0, label_visibility="collapsed")
        with c3:
            item["area"] = st.selectbox(
                "Area", _collector_area_options(), key=f"col_{i}_area",
                index=_collector_area_options().index(item["area"])
                if item["area"] in _collector_area_options() else 0,
                label_visibility="collapsed")
        with c4:
            item["min"] = st.text_input("Min", key=f"col_{i}_min", value=item["min"],
                                         placeholder="min", label_visibility="collapsed")
        with c5:
            item["max"] = st.text_input("Max", key=f"col_{i}_max", value=item["max"],
                                         placeholder="max", label_visibility="collapsed")
        with c6:
            st.button("✕", key=f"col_{i}_del", on_click=_remove_collector_item, args=(i,))
    st.button("➕ Add requirement", on_click=_add_collector_item)

    run = st.button("🎯 Run collector", type="primary", disabled=pool is None)
    if run:
        # pull the latest widget values
        reqs = []
        for i, item in enumerate(items):
            text = st.session_state.get(f"col_{i}_text", "").strip()
            if not text:
                continue
            area = st.session_state.get(f"col_{i}_area", "Auto")
            reqs.append({"text": text,
                         "level": st.session_state.get(f"col_{i}_level", "essential"),
                         "area": area if area != "Auto" else "Auto",
                         "min_value": st.session_state.get(f"col_{i}_min", "") or None,
                         "max_value": st.session_state.get(f"col_{i}_max", "") or None})
        if not reqs:
            st.warning("Write at least one requirement, then click **Run collector** again.")
            return
        cands = [c for c in idx["candidates"] if c.get("is_cv") and not c.get("needs_ocr")]
        try:
            status = st.status("Cross-referencing requirements against every skill type...")
            payload = skills_mod.run_collector(st.session_state.collector_general,
                                               reqs, cands, pool=pool)
            st.session_state.collector_results = payload
            status.update(label=f"Done — {len(payload['ranked'])} candidates scored "
                                f"against {len(payload['items'])} requirements.",
                          state="complete")
            status.close()
            st.rerun()
        except Exception as e:
            st.error(f"Collector failed: {e}")

    payload = st.session_state.collector_results
    if not payload:
        if pool:
            st.info("Fill in your brief above and click **Run collector**.")
        return

    ranked, items = payload["ranked"], payload["items"]
    n_ess = sum(1 for it in items if it["level"] == "essential")
    st.divider()
    st.markdown(f"**{len(ranked)} candidates ranked** · {n_ess} essential / "
                f"{len(items) - n_ess} other requirements · ranking rule: one more "
                "**essential** beats everything below it; important = 3 pts, "
                "nice-to-have = 1 pt.")

    with st.expander("🔎 How each requirement was cross-referenced", expanded=False):
        for i, it in enumerate(items, 1):
            refs = {a: v for a, v in it["cross"].items() if v}
            ref_str = "; ".join(f"**{a}**: {', '.join(v)}" for a, v in refs.items()) or "—"
            mm = (f" · min={it['min_value']}" if it["min_value"] else "") + \
                 (f" · max={it['max_value']}" if it["max_value"] else "")
            st.markdown(f"`R{i}` [{it['level']}] {it['text']} — area **{it['area']}**{mm}")
            st.caption(ref_str)

    top_k = st.slider("Show top candidates", 5, 200,
                      value=min(25, max(5, len(ranked))))
    search = st.text_input("Filter by name", value="")

    import pandas as _pd
    rows = []
    for r in ranked[:top_k]:
        if search and search.lower() not in r["name"].lower():
            continue
        row = {"Rank": r["rank"], "Name": r["name"],
               "Essentials": f"{r['essentials_met']}/{n_ess}",
               "Weighted": r["weighted"], "Avg score": r["avg_score"]}
        for i, it in enumerate(items, 1):
            v = r["criteria"].get(f"R{i}", {})
            mark = "✓" if v.get("met") else "✗"
            row[f"R{i}"] = f"{v.get('score', 0)}% {mark}"
        rows.append(row)
    df = _pd.DataFrame(rows)
    st.dataframe(df, use_container_width=True, hide_index=True)

    xlsx = excel_export.collector_report_bytes(payload)
    st.download_button("⬇️ Download collector report (Excel)", xlsx,
                       file_name="collector_report.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    csv = df.drop(columns=[c for c in df.columns if c.startswith("R")], errors="ignore").to_csv(index=False)
    st.download_button("⬇️ Download summary (CSV)", csv.encode("utf-8"),
                       file_name="collector_summary.csv", mime="text/csv")

    st.divider()
    for r in ranked[:top_k]:
        with st.expander(f"#{r['rank']} · {r['name']}  —  essentials {r['essentials_met']}/{n_ess}, "
                         f"score {r['weighted']}, avg {r['avg_score']}"):
            col_l, col_r = st.columns([3, 2])
            with col_l:
                st.markdown("**Requirement verdicts**")
                for i, it in enumerate(items, 1):
                    v = r["criteria"].get(f"R{i}", {})
                    color = _LEVEL_COLORS.get(it["level"], "")
                    inner = (f"**{v.get('score', 0)}%** {'✓' if v.get('met') else '✗'} "
                             f"— {it['text']} (raw {v.get('raw', '')}, bell {v.get('bell', '')})")
                    if v.get("comment"):
                        inner += f" · *{v['comment']}*"
                    st.markdown(f"{color}{inner}]")
            with col_r:
                st.markdown("**Skill areas (raw → bell score)**")
                for a in skills_mod.AREAS:
                    raw = pool["raw"].get(r["id"], {}).get(a, "")
                    bell = pool["bell"].get(r["id"], {}).get(a, "")
                    summary = (r.get("skills") or {}).get(a, "")
                    st.markdown(f"- **{a}**: {raw} → {bell}  ·  {summary[:60]}")
                st.caption("Files: " + " · ".join(Path(f).name for f in r.get("files", []))[:120])


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------
with st.sidebar:
    st.title("🛰️ CV Radar")
    if st.session_state.flash:
        st.success(st.session_state.flash)
        st.session_state.flash = None
    alive = server_alive()
    models = list_models()
    if not alive:
        st.error("Ollama is not running. Start the Ollama app, then refresh.")
    else:
        st.success(f"Ollama online · {len(models)} model(s)")

    folder = st.text_input("CV folder", value=st.session_state.folder)
    st.session_state.folder = folder

    model_options = models or [config.DEFAULT_MODEL]
    default_model = st.session_state.model if st.session_state.model in model_options else model_options[0]
    model = st.selectbox("Ollama model", model_options,
                         index=model_options.index(default_model) if default_model in model_options else 0)
    st.session_state.model = model

    # Live progress of any in-flight build (this tab, another tab, or the CLI) —
    # surfaced from the checkpoint so a long build never looks stuck.
    ckpt_stats = index_mod.checkpoint_stats()
    if ckpt_stats:
        total, n_id, n_emb = ckpt_stats
        st.caption(f"📦 Resume checkpoint: **{n_id}/{total} identified** · "
                   f"{n_emb}/{total} embedded — an interrupted build continues "
                   "from here.")

    st.caption("Prefers a desktop window? Double-click **build_index_gui.bat** "
               "— it builds/resumes in a popup, no browser needed.")

    if st.button("🔄 Build / refresh index", use_container_width=True):
        if not alive:
            st.error("Ollama must be running to build the index.")
        elif (bs := index_mod.build_state()):
            started = bs["started"]
            since = time.strftime("%H:%M:%S", time.localtime(started))
            st.warning(f"A build is already running in this app (started {since}) — "
                       f"likely from the previous tab. It keeps running even if you "
                       f"close the page, so no need to start another. Wait for it to "
                       f"finish, or restart the app to cancel it.")
        elif index_mod.build_running_elsewhere():
            t, n_id, n_emb = index_mod.checkpoint_stats() or (0, 0, 0)
            st.warning(f"A build is running in another process (e.g. the CLI) — "
                       f"**{n_id}/{t} identified · {n_emb}/{t} embedded** so far. "
                       f"It resumes from the checkpoint, so don't start a duplicate; "
                       f"wait for it to finish.")
        else:
            try:
                index_mod.start_build()
                try:
                    ensure_model_loaded(model)
                    ckpt_stats = index_mod.checkpoint_stats()
                    if ckpt_stats:
                        total, n_id, n_emb = ckpt_stats
                        bar = st.progress(0.0, text=f"♻️ Resuming from checkpoint — "
                                                   f"{n_id}/{total} identified · "
                                                   f"{n_emb}/{total} embedded")
                    else:
                        bar = st.progress(0.0, text="Building from scratch...")
                    embed_mod.ensure_embed_model(lambda f, l: bar.progress(min(f, 1.0), text=l))
                    def cb(done, total, label):
                        index_mod.heartbeat_build()
                        bar.progress(min(done / max(total, 1), 1.0), text=label)
                    idx = index_mod.build_index(folder, model, progress_cb=cb, force=False)
                    st.session_state.index = idx
                    st.session_state.results = None
                    st.success(f"Index ready: {idx['stats']['documents']} files → "
                               f"{idx['stats']['candidates']} candidates · "
                               f"fast build (identify + embed only)")
                finally:
                    index_mod.finish_build()
            except Exception as e:
                st.error(f"Index build failed: {e}")

    with st.expander("⚙️ Pull a model"):
        pull_name = st.text_input("Model name", value="qwen3:8b")
        if st.button("Pull model", use_container_width=True):
            import requests
            bar = st.progress(0.0, text="Pulling...")
            try:
                with requests.post(config.OLLAMA_HOST + "/api/pull",
                                   json={"name": pull_name}, stream=True, timeout=(10, 3600)) as r:
                    for line in r.iter_lines():
                        if not line:
                            continue
                        d = json.loads(line)
                        if d.get("status") == "success":
                            bar.progress(1.0, text="Done")
                        elif d.get("total"):
                            bar.progress(d.get("completed", 0) / d["total"], text=d.get("status", ""))
                st.session_state.flash = f"Pulled {pull_name}. Refresh to see it in the list."
                st.rerun()
            except Exception as e:
                st.error(f"Pull failed: {e}")

    st.caption("Ranking rule: one more **essential** beats everything below it. "
               "Then **important = 3 pts**, **nice-to-have = 1 pt**. "
               "Ties are broken by overall **fit** (then company experience /3).")

# ---------------------------------------------------------------------------
# Main tabs
# ---------------------------------------------------------------------------
idx = get_index()

# Restore the last ranking from disk so a browser refresh keeps results.
saved = load_saved_results()
if (st.session_state.results is None and saved and saved.get("ranked") is not None
        and saved.get("model") == st.session_state.model):
    st.session_state.results = saved["ranked"]
    st.session_state.criteria = saved.get("criteria")
    st.session_state.brief = saved.get("brief", "")
    st.session_state.pool_size = saved.get("pool_size", 0)

tab_rank, tab_collector, tab_dupes, tab_index = st.tabs(
    ["🎯 Rank candidates", "🧲 Skill collector", "🔁 Duplicates & translations", "🗂️ CV index"])

with tab_rank:
    st.header("Rank your pool against a client brief")
    st.caption("Write the brief in plain words, any language. The whole pool is "
               "pre-filtered by semantic similarity plus brief-keyword coverage "
               "in seconds, then the AI judges the top candidates against "
               "essential / important / nice-to-have criteria and ranks them "
               "worst-to-best with a reason per candidate.")

    brief = st.text_area("Client brief",
                         value=st.session_state.brief,
                         height=120,
                         placeholder='e.g. "Interim CEO for a French modelling company. Essentials: 10+ years as CEO/CFO/senior manager, at least intermediate French, worked in 3+ different fashion companies. Preferred: communications expert, history of improving margins, has worked in France."')
    st.session_state.brief = brief

    top_n = st.slider("Deep-score top N candidates", 10, 150,
                      value=min(max(st.session_state.top_n, 10), 150),
                      help="The AI deep-scores the N most relevant candidates "
                           "(semantic similarity + how much of the brief's "
                           "vocabulary their CV uses). The rest of the pool "
                           "stays ordered by similarity below them.")
    st.session_state.top_n = top_n

    idx_ok = bool(idx and idx.get("version") == index_mod.INDEX_VERSION)
    if idx and not idx_ok:
        st.warning("Your index is from the old (slow) pipeline — rebuild it with the "
                   "sidebar button. The new build takes minutes, not hours.")

    if st.button("🎯 Rank candidates", type="primary", disabled=not (alive and idx_ok)):
        if not brief.strip():
            st.warning("Write a brief first.")
        else:
            try:
                ensure_model_loaded(model)
                status = st.status("Reading your brief...", expanded=True)
                try:
                    criteria = criteria_mod.extract_criteria(brief, model)
                    status.update(label=f"Criteria extracted: {len(criteria['essential'])} essential, "
                                        f"{len(criteria['important'])} important, "
                                        f"{len(criteria['nice_to_have'])} nice-to-have",
                                  state="running")
                    # Fast pre-filter: match the brief against the whole pool in seconds.
                    embed_mod.ensure_embed_model()
                    query = brief + "\n\n" + "\n".join(
                        f"{c.get('label', '')}: {c.get('description', '')}"
                        for key in ("essential", "important", "nice_to_have")
                        for c in criteria.get(key) or [])
                    candidates = [c for c in idx["candidates"]
                                  if c.get("is_cv") and not c.get("needs_ocr")]
                    top_ids, all_scored = index_mod.prefilter(idx, query, top_n)
                    shortlist = [c for c in candidates if c["id"] in set(top_ids)]
                    sim_by_id = dict(all_scored)
                    status.update(label=f"Pre-filtered the {len(candidates)}-person pool → "
                                        f"deep-scoring top {len(shortlist)}", state="running")
                    bar = st.progress(0.0, text="Scoring...")
                    def cb(done, total, label):
                        bar.progress(min(done / max(total, 1), 1.0), text=label)
                    results = scoring_mod.score_all(shortlist, criteria, model, progress_cb=cb)
                    # Full profiles for the top candidates only (cached for next time).
                    index_mod.enrich_profiles(idx, [c["id"] for c in results[:config.PROFILE_TOP_N]],
                                              model, progress_cb=cb)
                    by_id = {c["id"]: c for c in idx["candidates"]}
                    for r in results:
                        nc = by_id.get(r["id"])
                        if nc:
                            r["implicit"] = nc.get("implicit", [])
                            r["profile"] = nc.get("profile", {})
                        r["pool_sim"] = round(sim_by_id.get(r["id"], 0.0), 3)
                    st.session_state.results = results
                    st.session_state.criteria = criteria
                    st.session_state.pool_size = len(candidates)
                    save_results(results, criteria, brief)
                    status.update(label=f"Done — {len(results)} deep-scored out of {len(candidates)}.",
                                  state="complete")
                    st.rerun()
                finally:
                    status.close()
            except Exception as e:
                st.error(f"Ranking failed: {e}")

    results = st.session_state.results
    criteria = st.session_state.criteria

    if results and criteria:
        st.divider()
        n_ess = len(criteria["essential"])
        st.markdown(f"**{len(results)} candidates ranked** · criteria: "
                    f"{n_ess} essential / {len(criteria['important'])} important / "
                    f"{len(criteria['nice_to_have'])} nice-to-have")
        pool = st.session_state.pool_size
        st.caption(f"Top {len(results)} deep-scored by the AI from a {pool or '?'}-person pool "
                   f"(the rest were pre-filtered by semantic + keyword relevance). "
                   "Raise 'Deep-score top N' for a more thorough sweep.")

        worst_first = st.checkbox("Show worst first", value=False)
        search = st.text_input("Filter by name", value="")
        top_k = st.slider("Show top candidates", 5, 200,
                          value=min(config.DEFAULT_DETAIL_TOP, max(5, len(results))))

        # Apply user exclusions + vetoes, recompute order.
        display = []
        for c in results:
            if c["id"] in st.session_state.excluded:
                continue
            if search and search.lower() not in c["name"].lower():
                continue
            ess, weighted, fit = effective_score(c)
            display.append({**c, "_ess": ess, "_w": weighted, "_fit": fit})
        display.sort(key=lambda c: (-c["_ess"], -c["_w"], -c["_fit"],
                                    -scoring_mod.avg_criterion_score(c),
                                    -c.get("company_score", 0)),
                     reverse=worst_first)

        if worst_first:
            for i, c in enumerate(display):
                c["_rank"] = len(display) - i
        else:
            for i, c in enumerate(display):
                c["_rank"] = i + 1

        import pandas as pd
        crit_cols = excel_export.criteria_order(criteria)
        seen_labels = set()
        def _col_name(cr):
            cid = cr.get("id")
            label = cr.get("label") or cid
            if label in seen_labels:
                label = f"{label} ({cid})"  # avoid duplicate column names
            seen_labels.add(label)
            return f"{label} (%)"
        col_names = {cr.get("id"): _col_name(cr) for cr in crit_cols}
        rows = []
        for c in display[:top_k]:
            row = {
                "Rank": c["_rank"],
                "Name": c["name"],
                "Essentials": f"{c['_ess']}/{n_ess}",
                "Weighted score": c["_w"],
                "Fit (1-10)": c["_fit"],
                "Similarity": c.get("pool_sim", ""),
                "Language": c.get("language", ""),
            }
            verds = c.get("criteria") or {}
            for cr in crit_cols:
                cid = cr.get("id")
                row[col_names[cid]] = f"{excel_export.skill_score(verds.get(cid)):g}%"
            row["Why"] = (c.get("summary_reason") or "")[:160]
            rows.append(row)
        df = pd.DataFrame(rows)
        st.dataframe(df, use_container_width=True, hide_index=True)

        xlsx = excel_export.to_excel_bytes(display[:top_k], criteria)
        st.download_button("⬇️ Download ranked list (Excel)", xlsx,
                           file_name="ranked_candidates.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        csv = df.to_csv(index=False).encode("utf-8")
        st.download_button("⬇️ Download ranked list (CSV)", csv,
                           file_name="ranked_candidates.csv", mime="text/csv")

        st.divider()
        for c in display[:top_k]:
            with st.expander(f"#{c['_rank']} · {c['name']}  —  essentials {c['_ess']}/{n_ess}, "
                             f"score {c['_w']}, fit {c['_fit']}/10"):
                col_l, col_r = st.columns([3, 2])
                with col_l:
                    crit = c.get("criteria") or {}
                    st.markdown("**Criteria scores (%)**")
                    for k, v in crit.items():
                        veto_key = f"veto_{c['id']}_{k}"
                        st.checkbox("include",
                                    value=st.session_state.vetoes.get(c["id"], {}).get(k, True),
                                    key=veto_key, label_visibility="collapsed",
                                    on_change=_apply_veto, args=(c["id"], k))
                        score = excel_export.skill_score(v)
                        comment = excel_export.skill_comment(v)
                        st.markdown(f"`{k}` **{score:g}%** — {crit_label(criteria, k)}"
                                    + (f"  ·  *{comment}*" if comment else ""))
                        with st.expander("evidence", expanded=False):
                            st.caption(v.get("evidence") or "No evidence given")
                with col_r:
                    if c.get("implicit"):
                        st.markdown("**Implied competences** (not stated in CV)")
                        for im in c["implicit"][:6]:
                            st.markdown(f"- **{im.get('competency', '')}** — *{im.get('justification', '')}*")
                    st.markdown("**Strengths**")
                    for s in c.get("strengths") or []:
                        st.markdown(f"- {s}")
                    st.markdown("**Risks**")
                    for s in c.get("risks") or []:
                        st.markdown(f"- {s}")
                st.caption("Files: " + " · ".join(Path(f).name for f in c.get("files", [])))
                excl_key = f"excl_{c['id']}"
                st.checkbox("Exclude this candidate",
                            value=c["id"] in st.session_state.excluded,
                            key=excl_key, on_change=_apply_exclude, args=(c["id"],))
        # Restore section for excluded candidates.
        if st.session_state.excluded:
            with st.expander(f"⛔ Excluded ({len(st.session_state.excluded)})"):
                for c in results:
                    if c["id"] in st.session_state.excluded:
                        if st.button(f"Restore {c['name']}", key=f"restore_{c['id']}"):
                            st.session_state.excluded.discard(c["id"])
                            st.rerun()
    elif results == []:
        st.info("No candidates to rank — all CVs are excluded or unreadable.")
    elif idx:
        st.info("Type a brief above and click **Rank candidates**.")
    else:
        st.info("No index yet — build it from the sidebar first.")

with tab_collector:
    render_collector(idx)
with tab_dupes:
    if not idx:
        st.info("Build the index first.")
    else:
        report = idx.get("report") or []
        stats = idx.get("stats") or {}
        if not report:
            st.success("No duplicates or translation pairs detected. 🎉")
        else:
            st.markdown(f"**{len(report)} merged groups** — "
                        f"{stats.get('duplicate_groups', 0)} duplicates, "
                        f"{stats.get('translation_groups', 0)} EN/IT-style translation pairs.")
            rows = [{"Type": "🔁 " + r["kind"], "Kept": Path(r["keep"]).name,
                     "Files merged": len(r["files"]), "Note": r["note"]} for r in report]
            st.dataframe(rows, use_container_width=True, hide_index=True)
            for r in report:
                with st.expander(f"{'🔁' if r['kind']=='translation' else '📄'} {Path(r['keep']).name}"):
                    for f in r["files"]:
                        st.markdown(f"- {f}")

with tab_index:
    if not idx:
        st.info("Build the index first (sidebar).")
    else:
        stats = idx.get("stats") or {}
        st.markdown(f"**{stats.get('documents', 0)} files → {stats.get('candidates', 0)} candidates** · "
                    f"{stats.get('non_cv', 0)} non-CV · {stats.get('needs_ocr', 0)} scanned/empty PDFs (need OCR)")
        s = st.text_input("Search candidates", value="")
        cands = [c for c in idx["candidates"]
                 if not s or s.lower() in (c.get("name") or "").lower()]
        for c in cands:
            p = c.get("profile") or {}
            title = p.get("current_title") or "—"
            with st.expander(f"{c.get('name', '?')} · {title} · {c.get('language', '?')} · "
                             f"{'CV' if c.get('is_cv') else c.get('doc_type', '?')}"):
                st.json(c, expanded=False)
