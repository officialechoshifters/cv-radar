# Moving CV Radar from Windows to a Mac

Everything in this project except three small launch files is already
cross-platform (pure Python). The migration is mostly **"copy the right things,
let the caches regenerate"**.

---

## 1. What to copy

Copy the whole project folder **minus** these:

| Don't copy              | Why                                                             |
| ----------------------- | --------------------------------------------------------------- |
| `.venv/`                | Windows venv (`.venv\Scripts\*.exe`) — the binaries don't run on macOS. Recreate it. |
| `__pycache__/`, `*/__pycache__/` | Byte-compiled for Windows Python. Harmless, but pointless.      |
| `data/*.json`, `data/*.xlsx` | Caches keyed to **absolute Windows paths** (`C:\Users\hirsc\...`). Useless on a Mac; they regenerate. |
| `cv_ranking.db`         | Old SQLite database from an earlier version of the tool. No code reads it. |
| `data/list_procs.ps1`   | Windows PowerShell helper.                                       |
| `.freebuff/`            | Freebuff's own local state.                                      |
| `build_index_gui.bat`   | Windows batch file (see the `.command` files instead).           |

**Do copy:**

- every `.py` file (`app.py`, `cv_engine/`, `scripts/`, `tests/`)
- `requirements.txt`, `Skills.xlsx`
- `CV for test/` — your actual CVs (or copy them to any folder you like; the
  app's sidebar "CV folder" field points wherever you want)
- `data/*.txt` — your saved briefs (`brief_collector.txt`, `brief_real.txt`, …)
- `build_index_gui.bat` is safe to keep for the Windows machine; just ignore it on the Mac.

> Already present in `CV for test/`: ~390 AppleDouble `._*` files and two
> `.DS_Store` files. The app already ignores them (`cv_engine/pdf_utils.py:is_junk`),
> so you can leave them or clean them up with
> `find "CV for test" -name '._*' -delete`.

---

## 2. Install on the Mac

**Python 3.11 or newer** — https://www.python.org/downloads/macos/ (the
python.org installer bundles Tk, which the index-builder window needs; the
Homebrew build needs `brew install python-tk` as well).

**Ollama** — either
`brew install --cask ollama` or https://ollama.com/download/mac, then open the
Ollama app once.

Then, from Terminal in the project folder:

```bash
bash setup_mac.sh
```

That one script creates `.venv`, installs the packages and pulls the two
models the app needs (`qwen3:8b` ≈ 5.2 GB, `bge-m3` ≈ 1.2 GB). Re-running it is
safe. If you prefer to do it by hand:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
ollama pull qwen3:8b
ollama pull bge-m3
```

---

## 3. Run it

Double-click **`build_index_gui.command`** to build/resume the index, then
double-click **`run_app.command`** to open the app in your browser
(`http://localhost:8501`).

The first time macOS may refuse to open a `.command` file
("unidentified developer"). Right-click → **Open** → Open, or run once:

```bash
chmod +x setup_mac.sh run_app.command build_index_gui.command
```

The command-line equivalents are:

```bash
.venv/bin/python scripts/build_index.py            # build / resume the index
.venv/bin/python -m streamlit run app.py           # the app
.venv/bin/python scripts/rank_brief.py --brief data/brief_real.txt --save
.venv/bin/python scripts/collector.py --score
.venv/bin/python tests/test_units.py               # 145 offline checks
```

Note the path difference: on the Mac it is `.venv/**bin**/python`, not
`.venv\Scripts\python.exe`. Every place in the code and docs that hard-codes
`Scripts` is only in *docstrings*/the `.bat` wrapper — the Python code itself
never depends on it.

---

## 4. What happens to the old index

The index file is 21 MB and contains a copy of every CV's text plus its
embedding, keyed by `sha1(absolute_path)`. Because the paths change
(`C:\Users\hirsc\Documents\job finder\CV for test\...` →
`/Users/you/.../CV for test/...`), the first build on the Mac correctly detects
"all files are new" and re-reads them. So a stale `index.json` is not *wrong* —
it is just dead weight. Deleting the cache files before you copy is cleaner and
makes the transfer much smaller (~24 MB → a few KB):

```bash
rm -f data/index.json data/build_checkpoint.json data/build.lock \
      data/last_results.json data/last_results.json.bak data/last_results.xlsx \
      data/collector_results.json data/collector_report.xlsx \
      data/candidate_skills.json data/pool_scores.json
```

Then run the index build once; ranking and the collector work exactly as before.

---

## 5. Hardware notes

The Windows machine this was tuned on is an 8 GB RTX 5070 / 32 GB RAM. On Apple
Silicon, Ollama uses unified memory, so:

- **16 GB or more** → `qwen3:8b` + `bge-m3` run comfortably, same settings.
- **8 GB** → keep `bge-m3`, but pull a smaller chat model (`qwen3:4b`) and set it
  in the sidebar's "Ollama model" dropdown. Quality drops; nothing else changes.
- The model name, batch sizes and text budgets all live in
  `cv_engine/config.py` and are the only knobs you need.
