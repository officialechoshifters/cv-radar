"""CV Radar build popup — build/resume the index from a small desktop window.

No browser needed. Double-click build_index_gui.bat at the project root, or run:

    .venv/Scripts/python scripts/build_gui.py

How it works: the build runs in its own background process (stdout goes to
data/build.log). Closing this window does NOT stop the build — it keeps running
and re-opening the window shows live progress again. The app picks the finished
index up automatically.
"""
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import scrolledtext, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cv_engine import config
from cv_engine import index as index_mod

ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = config.DATA_DIR / "build.log"


class BuildWindow:
    def __init__(self, root):
        self.root = root
        root.title("CV Radar — Index Builder")
        root.geometry("680x440")
        root.minsize(560, 340)

        self.status = tk.StringVar(value="Checking…")
        self.detail = tk.StringVar(value="")
        self.phase = tk.StringVar(value="")
        self.proc = None
        self.closed = False
        self._reader_thread = None
        # Cache the (heavy) index parse: only reload when the file changes.
        self._idx = None
        self._idx_sig = None

        top = ttk.Frame(root, padding=12)
        top.pack(fill="x")
        ttk.Label(top, textvariable=self.status,
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(top, textvariable=self.detail,
                  foreground="#555").pack(anchor="w", pady=(2, 8))
        self.bar = ttk.Progressbar(top, maximum=100)
        self.bar.pack(fill="x")
        ttk.Label(top, textvariable=self.phase,
                  foreground="#888").pack(anchor="w", pady=(4, 0))

        log = ttk.LabelFrame(root, text=" Log (data/build.log) ", padding=6)
        log.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.log = scrolledtext.ScrolledText(log, height=12, state="disabled",
                                             font=("Consolas", 9), wrap="word")
        self.log.pack(fill="both", expand=True)

        btns = ttk.Frame(root, padding=(12, 0, 12, 12))
        btns.pack(fill="x")
        ttk.Button(btns, text="▶ Start / Resume build",
                   command=self.start_build).pack(side="left")
        ttk.Button(btns, text="♻ Rebuild everything (--force)",
                   command=lambda: self.start_build(force=True)).pack(side="left", padx=6)
        ttk.Label(btns, text="Closing this window keeps the build running.",
                  foreground="#777").pack(side="right")

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.refresh()
        # If a build is already running elsewhere (the app, a CLI, a detached
        # rebuild), start watching it immediately instead of waiting for a click.
        if index_mod.build_running_elsewhere():
            self._start_reader()
        self._poll()

    # ---- state -----------------------------------------------------------
    def _cached_index(self):
        """load_index() parses a ~20MB JSON — only re-read when it changes."""
        try:
            st = config.INDEX_FILE.stat()
        except OSError:
            self._idx, self._idx_sig = None, None
            return None
        sig = (st.st_mtime, st.st_size)
        if sig != self._idx_sig:
            self._idx = index_mod.load_index()
            self._idx_sig = sig
        return self._idx

    def refresh(self):
        ck = index_mod.checkpoint_stats()
        idx = self._cached_index()
        running = (self.proc is not None and self.proc.poll() is None) \
            or index_mod.build_running_elsewhere()
        if running and ck:
            total, n_id, n_emb = ck
            self.status.set(f"Building — {n_id}/{total} identified · "
                            f"{n_emb}/{total} embedded")
            self.detail.set("Progress saves after every batch. Close the window "
                            "anytime — it keeps going.")
        elif running:
            self.status.set("Building — preparing…")
            self.detail.set("Reading the CV folder…")
        elif idx:
            s = idx.get("stats", {})
            self.status.set(f"Index ready — {s.get('candidates', '?')} candidates "
                            f"from {s.get('documents', '?')} files")
            self.detail.set("Click Start to refresh it, or rank candidates in the app.")
        elif ck:
            total, n_id, n_emb = ck
            self.status.set(f"Resume checkpoint — {n_id}/{total} identified · "
                            f"{n_emb}/{total} embedded")
            self.detail.set("A previous build was interrupted. Click Start to continue.")
        else:
            self.status.set("No index yet")
            self.detail.set("Click Start to build it for the first time.")

        if ck:
            total, n_id, n_emb = ck
            # Identity and embedding each count for half of the bar, so it
            # reaches 50% when identify finishes and 100% when embed does.
            self.bar.configure(maximum=total * 2,
                               value=min(n_id + n_emb, total * 2))
            self.phase.set("Phase: identify → embed → deduplicate")
        elif idx:
            self.bar.configure(maximum=100, value=100)
            self.phase.set("")
        else:
            self.bar.configure(maximum=100, value=0)
            self.phase.set("")

    # ---- build -----------------------------------------------------------
    def _running(self):
        """True while a build is active - ours (self.proc) or another process."""
        if self.proc is not None and self.proc.poll() is None:
            return True
        return index_mod.build_running_elsewhere()

    def _start_reader(self):
        if self._reader_thread is None or not self._reader_thread.is_alive():
            self._reader_thread = threading.Thread(target=self._reader, daemon=True)
            self._reader_thread.start()

    def start_build(self, force=False):
        if self.proc is not None and self.proc.poll() is None:
            return
        # Another process (the app, a CLI, a detached rebuild) may already own
        # a fresh build lock. Don't spawn a doomed duplicate that would truncate
        # the shared log - switch to watch mode and tail the existing build.
        if index_mod.build_running_elsewhere():
            self.append_log("\n[Another process is already running a build - "
                            "this window is now watching it.]\n")
            self._start_reader()
            return
        cmd = [sys.executable, str(ROOT / "scripts" / "build_index.py"),
               str(config.DEFAULT_CV_FOLDER), config.DEFAULT_MODEL]
        if force:
            cmd.append("--force")
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "w", encoding="utf-8") as fh:
            self.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=fh,
                                         stderr=subprocess.STDOUT)
        self.append_log("▶ Build started.\n")
        self.status.set("Starting build…")
        self._start_reader()

    def _reader(self):
        """Tail data/build.log into the window while a build runs (ours or not)."""
        last = 0
        while not self.closed and self._running():
            try:
                data = LOG_FILE.read_text(encoding="utf-8", errors="replace")
                tail = data[last:]
                if tail.strip():
                    self.append_log(tail)
                    last = len(data)
            except OSError:
                pass
            time.sleep(0.4)
        if self.closed:
            return
        try:
            data = LOG_FILE.read_text(encoding="utf-8", errors="replace")
            tail = data[last:]
            if tail.strip():
                self.append_log(tail)
        except OSError:
            pass
        self.root.after(0, self.refresh)

    def append_log(self, text):
        if self.closed:
            return

        def _do():
            self.log.configure(state="normal")
            self.log.insert("end", text)
            self.log.see("end")
            self.log.configure(state="disabled")
        try:
            self.root.after(0, _do)
        except Exception:
            pass

    def _poll(self):
        try:
            self.refresh()
        except Exception:
            pass
        self.root.after(2000, self._poll)

    def on_close(self):
        self.closed = True
        if self._running():
            try:
                with LOG_FILE.open("a", encoding="utf-8") as f:
                    f.write("\n[Window closed - build keeps running in the background. "
                            "Reopen build_index_gui.bat to watch.]\n")
            except OSError:
                pass
        self.root.destroy()


def main():
    root = tk.Tk()
    BuildWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
