"""Fast index build / resume from the command line — no browser needed.

Usage:
    .venv/Scripts/python scripts/build_index.py [cv_folder] [model] [--force]

The build is resumable: if it is interrupted, progress is saved to a
checkpoint and the next run continues where it left off. You can keep the
app open — it picks up the finished index automatically.

A double-clickable popup window that wraps this script lives at the project
root: build_index_gui.bat
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Windows consoles default to cp1252, which cannot encode arrows/emoji.
# Force UTF-8 so progress lines never crash, in any terminal.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from cv_engine import config
from cv_engine import embed as embed_mod
from cv_engine import index as index_mod
from cv_engine.ollama_client import ensure_model_loaded, server_alive


def _fmt(dt):
    dt = int(dt)
    h, rem = divmod(dt, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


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


def main():
    ap = argparse.ArgumentParser(description="Build or resume the CV Radar index.")
    ap.add_argument("folder", nargs="?", default=str(config.DEFAULT_CV_FOLDER),
                    help=f"folder of CVs (default: {config.DEFAULT_CV_FOLDER})")
    ap.add_argument("model", nargs="?", default=config.DEFAULT_MODEL,
                    help=f"Ollama chat model (default: {config.DEFAULT_MODEL})")
    ap.add_argument("--force", action="store_true",
                    help="re-read and re-identify every CV, ignoring checkpoints")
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

    if not server_alive():
        print("ERROR: Ollama is not running. Start the Ollama app first.", flush=True)
        sys.exit(1)

    # Never start a second build if another process holds a fresh lock.
    if index_mod.build_running_elsewhere():
        print("ERROR: a build is already running in another process "
              "(data/build.lock). Wait for it or stop it, then re-run.", flush=True)
        sys.exit(1)

    ck = index_mod.checkpoint_stats()
    idx = index_mod.load_index()
    if ck:
        total, n_id, n_emb = ck
        print(f"♻️  Resuming from checkpoint — {n_id}/{total} identified · "
              f"{n_emb}/{total} embedded. An interrupted build continues from here.",
              flush=True)
    elif idx:
        s = idx.get("stats", {})
        print(f"Index already built: {s.get('documents', '?')} files → "
              f"{s.get('candidates', '?')} candidates. Changed files are re-read, "
              "the rest are kept. Pass --force to rebuild everything.", flush=True)
    else:
        print("Building the index from scratch...", flush=True)

    t0 = time.time()
    index_mod.start_build()

    # Per-phase ETA: phase boundaries are detected by a change in `total`.
    phase_t, phase_done, phase_total = time.time(), 0, 0

    def cb(done, total, label):
        nonlocal phase_t, phase_done, phase_total
        index_mod.heartbeat_build()
        if total != phase_total:
            phase_t, phase_done, phase_total = time.time(), done, total
        eta = ""
        if total and done > 0:
            rate = (time.time() - phase_t) / done
            eta = f"  ·  ETA ~{_fmt(rate * (total - done))}"
        print(f"  [{done}/{total}] {label}{eta}", flush=True)

    try:
        # Skip the slow model warm-up when a completed index already exists
        # (nothing to do unless files changed, which is detected inside the build).
        if ck is None and idx is not None:
            print("  (index up to date — no model warm-up needed)", flush=True)
        else:
            ensure_model_loaded(args.model)
            embed_mod.ensure_embed_model(
                lambda f, l: print(f"  [embed model] {l}", flush=True))
        print("Starting build...", flush=True)
        result = index_mod.build_index(args.folder, args.model,
                                       progress_cb=cb, force=args.force)
        s = result["stats"]
        print(f"✅ DONE in {_fmt(time.time() - t0)}: {s['documents']} files → "
              f"{s['candidates']} candidates ({s['needs_ocr']} need OCR). "
              "The app picks this up automatically.", flush=True)
    except KeyboardInterrupt:
        print("\nStopped. Progress is saved — just re-run this command to resume.",
              flush=True)
    finally:
        index_mod.finish_build()


if __name__ == "__main__":
    main()
