# CV Radar 🛰️

Local AI tool that reads a recruiter's brief in plain words, judges every CV in your
folder against it, and ranks the candidates **worst-to-best** — the way your secretary
used to, but on your own machine. No CV ever leaves your computer.

## What it does

1. **Ingest** — reads every PDF / DOCX / TXT in a folder (macOS `._*` junk files are ignored).
2. **Extract** — a local LLM (Ollama) reads each document and extracts a structured profile:
   name, title, seniority, industries, skills, languages, achievements, leadership scope…
   plus **implicit competencies** the CV never states ("led an ERP implementation" →
   "process analysis"), each with a one-line justification you can veto.
   Non-CV files (equity research, bank statements, presentations) are detected and set aside.
3. **Deduplicate** — finds exact/near duplicates (same CV twice) and **translation pairs**
   (the same person's CV in English *and* Italian), merging them into one candidate.
4. **Judge** — you type the brief in plain words; the AI extracts **essential / important /
   nice-to-have** criteria (in the brief's language), then scores every candidate against
   every criterion with quoted evidence.
5. **Rank** — **one more essential beats everything below it**; then
   **important = 3 pts, nice-to-have = 1 pt** (3 nice-to-haves ≈ 1 important).

## Setup

**Windows**

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
```

**macOS** — one script does everything (venv + packages + models):

```bash
bash setup_mac.sh
```

New to the app on a Mac? Follow **[MAC_START.md](MAC_START.md)** — a full
beginner guide, from an empty Mac to a ranked list (install, CVs, prompt).

See **[SETUP_MAC.md](SETUP_MAC.md)** for moving an existing Windows
installation to a Mac (what to copy, what to leave behind).

Install [Ollama](https://ollama.com) and pull a model (recommended for this machine —
RTX 5070 8GB / 32GB RAM):

```bash
ollama pull qwen3:8b
```

## Run

```bash
# Windows
.venv/Scripts/python -m streamlit run app.py
# macOS
.venv/bin/python -m streamlit run app.py
```

On macOS you can instead double-click **`run_app.command`** (the app) or
**`build_index_gui.command`** (the popup index builder) — the equivalents of
`.bat` files.

1. Make sure the **CV folder** in the sidebar points at your CVs.
2. Click **Build / refresh index** (first run analyzes every CV — takes a while,
   afterwards it's incremental).
3. Write a brief and click **Rank candidates**.

## The Skill Collector 🧲 (Skills.xlsx bell-curve engine)

`Skills.xlsx` is the recruiter's own skill catalogue — 9 areas: **Industry,
Function, Issue, Education, International experience, Languages, Experience
years, Experience type, Soft skills**. The collector turns it into a grading
engine that checks **every CV in every area**:

```bash
# 1) Grade the whole pool once (fast, no LLM): extract what each CV shows in
#    each area and compute a bell curve per area. Cached in data/.
.venv/Scripts/python scripts/collector.py --score

# 2) Run a brief through the collector (cross-referenced + ranked)
.venv/Scripts/python scripts/collector.py --brief data/brief_collector.txt --excel
```

Brief files use plain sections — `GENERAL:`, then `ESSENTIAL:`, `IMPORTANT:`,
`NICE TO HAVE:` with one requirement per line. Requirements may carry
`(min 10 years)` / `(max C1)` markers, or an explicit `[Function]` prefix;
the skill area is otherwise detected from the words, and every requirement is
**cross-referenced against every skill type** (e.g. "10+ years as CFO in
fashion retail, French, MBA, M&A" → Years, Function, Industry, Languages,
Education, Issue). Every CV is then graded on a **bell curve per area**
(van der Waerden normal scores: most candidates mid-curve, few at the
extremes) with min/max markers honored — below a minimum scores 0, exceeding
a maximum is fine. Ranking follows the same rule as the LLM path: one more
**essential** beats everything below it; important = 3 pts, nice-to-have = 1 pt.

In the app, the **🧲 Skill collector** tab does the same thing with a form:
fill in the general idea, add essential / important / nice-to-have rows
(area dropdown, min/max boxes), hit **Run collector** — results show the
per-requirement scores, the cross-reference table, the bell-curve
distributions, and an Excel download (`collector_report.xlsx` with Collector /
Bell curves / Pool / Taxonomy sheets).

## Files

- `app.py` — Streamlit UI (rank / collector / duplicates / index tabs)
- `cv_engine/pdf_utils.py` — file discovery + text extraction
- `cv_engine/extract.py` — LLM profile extraction (pass 1)
- `cv_engine/dedup.py` — duplicate + translation detection & merging (pass 2)
- `cv_engine/criteria.py` — brief → criteria extraction
- `cv_engine/scoring.py` — candidate scoring + ranking math (pass 3)
- `cv_engine/skills.py` — Skills.xlsx taxonomy + per-CV skill extraction +
  bell-curve grading + the collector engine (no LLM needed)
- `cv_engine/index.py` — incremental index cache (`data/index.json`)
- `cv_engine/ollama_client.py` — JSON-mode Ollama client
- `scripts/collector.py` — collector CLI (score the pool / run a brief / Excel)
- `data/brief_collector.txt` — sample collector brief

## Configuration

Everything lives in `cv_engine/config.py`: model name, batch sizes, per-document text
budgets, duplicate thresholds. Defaults work well for ~400 CVs; larger pools can raise
`SCORE_BATCH` / `EXTRACT_BATCH_CHARS` (cost: quality) or lower them (cost: time).

The shortlist is chosen by a **hybrid pre-filter**: embedding similarity to the brief
**plus** a small boost for CVs that use the brief's own vocabulary
(`PREFILTER_KEYWORD_*`), so a strong candidate whose wording differs from the brief is
not silently dropped before the AI ever sees it. `PRE_FILTER_TOP_N` (default 60) is
how many candidates get the slow AI deep-score; raise it for a more thorough sweep.

## Known limits

- **Scanned PDFs** (no text layer) are detected and reported in the index tab but not
  ranked. OCR (e.g. `pytesseract`) is a future step.
- Legacy `.doc` (binary Word) files are not supported — save as `.docx` or PDF.
- Profile extraction **and scoring** read **the whole document** (education,
  certifications, contact and recent roles can sit anywhere in a CV — last
  pages, different fonts, headers/footers). Only rare multi-hundred-KB scans are
  capped at a head+tail window so they fit the model's context.
- The pre-filter **embeds the whole document** too (`EMBED_DOC_CHARS`, ~30k chars,
  within bge-m3's 8192-token context). A short head window used to hide deep
  content — e.g. a CFO whose CV leads with a cover letter — and silently cut
  strong candidates before the AI ever scored them.
