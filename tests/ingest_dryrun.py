"""Dry-run: scan the CV folder, extract text, report stats. No LLM involved.

Run:  .venv/Scripts/python tests/ingest_dryrun.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cv_engine import config
from cv_engine.pdf_utils import extract_text, iter_documents

folder = config.DEFAULT_CV_FOLDER
total = ok = empty = err = 0
empty_names, err_names = [], []
for p in iter_documents(folder):
    total += 1
    text, good, error = extract_text(p)
    if not good:
        err += 1
        err_names.append((p.name, error))
    elif len(text.strip()) < 50:
        empty += 1
        empty_names.append(p.name)
    else:
        ok += 1

print(f"folder: {folder}")
print(f"documents found: {total}  (macOS junk files filtered out)")
print(f"readable with text: {ok}")
print(f"readable but EMPTY/SCANNED (need OCR): {empty}")
print(f"errors: {err}")
if empty_names:
    print("\n-- scanned/empty (sample up to 15) --")
    for n in empty_names[:15]:
        print("  ", n)
if err_names:
    print("\n-- errors (sample up to 10) --")
    for n, e in err_names[:10]:
        print("  ", n, "->", e)
