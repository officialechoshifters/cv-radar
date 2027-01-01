# CV Radar on a Mac — step-by-step start guide

This guide starts from a Mac with **nothing installed**. It uses only two
programs, and both come from official installers:

1. **Python** — the language the app is written in.
2. **Ollama** — the local AI program that reads the CVs. It runs on your Mac.
   No CV leaves your computer.

You do not need Homebrew, Xcode, or any other tool. You do not need to copy
anything from the old Windows computer. You only need your **CV files** (PDF,
DOCX or TXT).

---

## What you need

- A Mac with macOS 12 or newer.
- **16 GB of memory or more** (8 GB works, but is slow — see step 8).
- About **12 GB of free disk space** (programs + models + CV index).
- Internet for the first setup only. After that, the app works offline.
- Your CV files.

---

## Step 1 — Install Python

1. Open Safari and go to **https://www.python.org/downloads/macos/**.
2. Click the big yellow button **Download Python 3.x** (3.11 or newer).
3. Open the downloaded `.pkg` file.
4. Click **Continue**, accept the license, click **Install**, type your Mac
   password, then click **Close**.
   - A small window may open with "IDLE" and "Python 3.x". You can close it.

Check that it worked:

1. Open **Terminal**: press `Cmd + Space`, type `Terminal`, press Enter.
2. Type this and press Enter:
   ```
   python3 --version
   ```
3. You must see `Python 3.11` or higher. If you see an error or an older
   version, install the newest version from the link above.

---

## Step 2 — Install Ollama

1. Go to **https://ollama.com/download/mac**.
2. Click **Download for macOS**.
3. Open the downloaded `.dmg` file.
4. Drag the **Ollama** icon into the **Applications** folder.
5. Open **Applications** and double-click **Ollama**.
   - macOS may say "Ollama cannot be opened because it is from an unidentified
     developer" or similar. Click **Done**, right-click (or `Ctrl`-click) the
     Ollama icon, click **Open**, then click **Open** again in the dialog.
6. If a window asks to install the command line tool, click **Install**.
7. Ollama now shows a small icon in the menu bar at the top right of the
   screen. **Leave Ollama open every time you use CV Radar.**
   Close its window is fine; do not quit it from the menu bar.

Check that it worked. In Terminal, type this and press Enter:
```
curl -s http://localhost:11434/api/tags
```
You must see a line that starts with `{"models":[...`. If you see nothing or
"Could not connect", open the Ollama app again and wait 10 seconds.

---

## Step 3 — Download the project

1. Open the GitHub page of the **cv-radar** repository in Safari.
2. Click the green **Code** button, then **Download ZIP**.
3. Open your **Downloads** folder and double-click `cv-radar-main.zip`.
   A folder named **cv-radar-main** appears.
4. Move that folder to your **Documents** folder (for example). You can rename
   it to `cv-radar`.

Inside the folder you find `app.py`, `cv_engine/`, `scripts/`, `Skills.xlsx`,
`setup_mac.sh`, `run_app.command` and more. The repository has **no CVs** in
it. You add your own in step 5.

---

## Step 4 — One-time setup (installs packages and downloads the AI models)

Do this once. It takes 5 to 20 minutes, mostly downloading.

1. Open **Terminal** (`Cmd + Space`, type `Terminal`, press Enter).
2. Type `cd ` (with a space after `cd`), then **drag the cv-radar folder from
   Finder into the Terminal window**, then press Enter. Terminal jumps into
   the folder.
3. Type this and press Enter:
   ```
   bash setup_mac.sh
   ```
4. Wait. The script:
   - creates a private Python folder (`.venv`) inside the project,
   - installs the Python packages,
   - downloads two models: `qwen3:8b` (about 5.2 GB) and `bge-m3`
     (about 1.2 GB).
5. When you see `✅ Setup complete.`, the setup is done.

> If macOS says the script cannot run because the file is not verified, that
> does not stop `bash setup_mac.sh`. If a message says `ollama is not running`,
> open the Ollama app from Applications and run the command again.

---

## Step 5 — Put your CVs in one folder

1. In **Finder**, open the **cv-radar** folder.
2. You see a folder named **CV for test**. This is the default CV folder.
   - You can drag all your CV files into **CV for test**.
   - Or use any other folder you like. Step 7 shows how to point the app at it.
3. Supported files: `.pdf`, `.docx`, `.txt`.
   - Old `.doc` files do not work. Save them as `.docx` or PDF first.
   - Scanned PDFs (images without text) are listed but cannot be ranked.

---

## Step 6 — Start the app

1. If Ollama is not open, open it now (menu bar icon must be there).
2. In Finder, open the **cv-radar** folder and double-click
   **run_app.command**.
   - The first time, macOS blocks it. Right-click (or `Ctrl`-click)
     `run_app.command`, click **Open**, then click **Open** in the dialog.
   - If a Terminal window opens and says "No virtual environment found", go
     back to Step 4.
3. Terminal opens and prints a line `Local URL: http://localhost:8501`.
4. Your browser opens the app. If it does not, open
   **http://localhost:8501** in Safari or Chrome.

**The app only runs while that Terminal window stays open.** To stop the app,
click in the Terminal window and press `Ctrl + C`, or close the window.

The other way to start it (same thing), from Terminal in the cv-radar folder:
```
./.venv/bin/python -m streamlit run app.py
```

---

## Step 7 — Choose your CVs and build the index

The **index** is a list the app makes from every CV: name, language, file
type, and a meaning-fingerprint for fast searching. It does **not** use the
big AI model reading; it is quick.

1. Look at the **left sidebar** of the app.
2. Top lines must show:
   - green text **Ollama online · N model(s)**;
   - the **CV folder** text box.
3. Set the **CV folder** box to your folder:
   - If you used **CV for test** inside the project, it is already correct.
   - For another folder: in Finder, right-click the folder while holding the
     `Option` key and click **Copy "…" as Pathname**. Paste that path into
     the **CV folder** box and press Enter.
4. Click **🔄 Build / refresh index**.
5. Watch the progress bar. The first build reads every CV and makes its
   fingerprint. Files that were already read are skipped next time.
6. When you see **Index ready: N files → M candidates**, you are done.

Optional: **build_index_gui.command** (double-click) does the same build in a
small popup window, without the browser. Closing the window does not stop the
build. Reopen it to see progress.

Check the result in the **🗂️ CV index** tab: you see every candidate. Files
the app does not see as CVs (brochures, reports) are marked as non-CV.

---

## Step 8 — Choose the AI model

In the sidebar, the **Ollama model** dropdown lists your downloaded models.

- **16 GB memory or more**: keep `qwen3:8b` (the default). Best quality.
- **8 GB memory**: the big model is slow. In the sidebar, open **⚙️ Pull a
  model**, type `qwen3:4b`, click **Pull model**, wait, then refresh the
  page and choose `qwen3:4b` in the dropdown. Quality is lower, but it runs.

---

## Step 9 — Write the prompt (the "brief") and rank the candidates

1. Open the tab **🎯 Rank candidates**.
2. Click in the big **Client brief** box and write the brief in plain words.
   Write it in any language; Italian, English, or a mix is fine.

   The app looks for **three levels** in your brief. Name them with these
   words (in English or Italian):

   - **Essential** — must have. Missing one essential is very bad.
   - **Important** — should have. Worth 3 points.
   - **Nice to have** — bonus. Worth 1 point.

   The ranking rule: **one more essential beats everything below it.**
   Then come important points, then nice-to-have points.

   Example brief (copy and change it):

   ```
   Interim CFO for an Italian industrial group.

   ESSENTIAL:
   - 10+ years as CFO or senior finance leader in manufacturing
   - Degree in Economics or Management
   - Fluent Italian
   - Management control / controlling experience

   IMPORTANT:
   - Experience in large structured industrial groups
   - Audit background
   - French at least B2
   - Private equity governance experience

   NICE TO HAVE:
   - English
   - ERP implementation (SAP)
   - Interim management experience
   ```

   Tip: write one requirement per line. Use numbers when you can
   ("10+ years", "at least B2", "3+ companies").
3. Set **Deep-score top N candidates**.
   - This is how many of the best-matching CVs the AI reads in full.
   - Default is 60. **Start with 10 or 15** to try it and see the speed.
   - Raise it for a more complete result.
4. Click **🎯 Rank candidates**.
   - The app reads your brief and finds the criteria (seconds).
   - Then it filters the whole pool by meaning (seconds).
   - Then the AI scores the top N CVs one by one. **This is the slow part.**
     Wait for the progress bar. Do not close the Terminal.
5. When it finishes, you see a table: **Rank, Name, Essentials,
   Weighted score, Fit (1-10), Similarity, Language, score per criterion,
   Why**.
6. Click a name to open its card. You see:
   - the score and written evidence for each criterion;
   - **Implied competences** — skills the CV never states but suggests;
   - **Strengths** and **Risks**;
   - the CV file name.
   - Toggle **include** to remove a criterion you disagree with. The score
     updates.
   - Tick **Exclude this candidate** to remove a person from the list.
7. Click **⬇️ Download ranked list (Excel)** or **(CSV)** to save the list.
   Files go to your Mac **Downloads** folder.

The app saves the result. If you close the browser and open the app again
with the same model, the ranking is still there.

---

## Step 10 — The fast option: Skill collector (no AI, seconds)

The **🧲 Skill collector** tab grades every CV with the skill catalogue in
`Skills.xlsx`. It does not use the slow AI. It is much faster than the ranking
tab.

1. Open the tab **🧲 Skill collector**.
2. If the pool is not graded yet, click **📊 Grade the whole pool on a bell
   curve per area**. This takes a few seconds.
   - "Bell curve" means: compared with the other CVs, most candidates land in
     the middle and only a few are far above or below.
3. In **General idea**, write 1-3 sentences about the job.
4. Fill the **Requirements** rows:
   - write the requirement in the first box;
   - choose the level: **essential**, **important**, or **nice to have**;
   - leave **Area** on **Auto** (the app detects the skill type), or choose
     one of the 9 areas;
   - optional: write a limit in the **min** / **max** boxes, for example
     `10 years` or `C1`.
   - click **➕ Add requirement** for more rows; click **✕** to delete a row.
5. Click **🎯 Run collector**.
6. You see the ranking, the cross-reference details, and the per-criterion
   percentages. Click a name for details.
7. Click **⬇️ Download collector report (Excel)** or **(CSV)**.

**Which tab should you use?** Use **Rank candidates** when you want the AI to
read and judge the whole CV. Use **Skill collector** when you want a fast,
strict list based on the skill catalogue. You can use both.

---

## The other two tabs

- **🔁 Duplicates & translations** — shows CVs the app merged because they are
  the same person (same CV twice, or the CV in English and in Italian). No
  action needed.
- **🗂️ CV index** — all candidates in the current index. Use the search box to
  find a name. Click a name to see all stored data for that person.

---

## Everyday use (after the first setup)

1. Open the **Ollama** app (menu bar icon).
2. Open the **cv-radar** folder and double-click **run_app.command**.
3. In the browser: write the brief, set **Deep-score top N**, click
   **🎯 Rank candidates**.
4. Download the Excel list.

Add or remove CVs? Put the files in the CV folder, then click
**🔄 Build / refresh index** in the sidebar. Only new or changed files are
read.

---

## If something goes wrong

| Problem | What to do |
| --- | --- |
| "Ollama is not running. Start the Ollama app, then refresh." | Open Ollama from Applications. Wait for the menu bar icon. Reload the browser page (`Cmd + R`). |
| "cannot be opened because the developer cannot be verified" | Right-click the file (`run_app.command`, `build_index_gui.command` or Ollama), click **Open**, then **Open**. |
| A model you want is not in the dropdown | Sidebar → **⚙️ Pull a model** → type the model name (for example `qwen3:8b`) → **Pull model**. Then reload the page. |
| "Your index is from the old (slow) pipeline" | Click **🔄 Build / refresh index** in the sidebar. |
| The app shows no CVs | Check the **CV folder** path. Check the file types: PDF, DOCX, TXT only. PDFs must have selectable text, not be scans. |
| Ranking is very slow | Set **Deep-score top N** to 10 or 15. Keep the Mac plugged in. Do not let it sleep. |
| "Scoring failed for this candidate." | One CV could not be scored by the AI. The run continues. Run again later, or use the Skill collector tab for that person. |
| The table is empty after a run | You excluded all candidates. Open **⛔ Excluded** at the bottom and click **Restore**. |
| Terminal shows the app, but the browser page is blank | Wait 10 seconds and reload. Check that the address is `http://localhost:8501`. |
| Python error "3.11 or newer is required" | Install the newest Python from python.org (Step 1), then run `bash setup_mac.sh` again. |

---

## Good to know

- **Privacy**: the index, the results and the CV text stay on your Mac, in the
  `data` folder inside the project. Nothing is sent to the internet.
- **The GitHub repository does not contain CVs or results.** Do not commit
  them (the `.gitignore` file blocks them).
- **Stopping**: press `Ctrl + C` in the Terminal window of the app, or close
  that window.
- **Saved files**: `data/index.json` (the CV index), `data/last_results.json`
  (last ranking), `data/collector_results.json` (last collector run). The
  web page downloads go to your normal Downloads folder.
- **More details**: see `README.md` (how the engine works, settings in
  `cv_engine/config.py`) and `SETUP_MAC.md` (notes on what to copy if you move
  from the old Windows computer).
