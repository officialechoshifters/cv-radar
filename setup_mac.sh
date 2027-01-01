#!/usr/bin/env bash
# CV Radar — one-time setup on macOS.
#
# Run it from Terminal:
#     bash setup_mac.sh
#
# It creates a virtual environment, installs the Python packages and pulls the
# two Ollama models the app needs. Re-running it is safe — it only does what is
# missing. Nothing else is installed (no Homebrew needed).
set -euo pipefail
cd "$(dirname "$0")"

export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin"

echo "== CV Radar setup (macOS) =="

# ---------------------------------------------------------------- 1) Python --
if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 not found."
    echo "Install it from https://www.python.org/downloads/macos/ (the installer"
    echo "includes Tk, which the index-builder window needs), then re-run this."
    exit 1
fi
python3 - <<'PY'
import sys
if sys.version_info < (3, 11):
    sys.exit("ERROR: Python 3.11 or newer is required (found %s)." % sys.version.split()[0])
print("Python", sys.version.split()[0], "OK")
PY

# ------------------------------------------------------------ 2) .venv + pip --
if [ ! -x .venv/bin/python ]; then
    echo "Creating .venv ..."
    python3 -m venv .venv
fi
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt

# ----------------------------------------------------------------- 3) Ollama --
# The Mac app installs the command inside the app bundle. Use that one if the
# `ollama` command is not directly on the PATH.
OLLAMA_BIN=""
if command -v ollama >/dev/null 2>&1; then
    OLLAMA_BIN="$(command -v ollama)"
elif [ -x "/Applications/Ollama.app/Contents/Resources/ollama" ]; then
    OLLAMA_BIN="/Applications/Ollama.app/Contents/Resources/ollama"
fi

if [ -z "$OLLAMA_BIN" ]; then
    echo
    echo "Ollama is not installed."
    echo "Download it from https://ollama.com/download/mac, open the .dmg,"
    echo "drag Ollama into Applications, open the Ollama app once, then re-run this script."
    exit 1
fi

if ! curl -sf -m 5 http://localhost:11434/api/tags >/dev/null 2>&1; then
    echo "Ollama is not answering on :11434 — opening the Ollama app ..."
    open -a Ollama >/dev/null 2>&1 || true
    for i in $(seq 1 20); do
        sleep 2
        if curl -sf -m 5 http://localhost:11434/api/tags >/dev/null 2>&1; then
            break
        fi
    done
fi
if ! curl -sf -m 5 http://localhost:11434/api/tags >/dev/null 2>&1; then
    echo "ERROR: Ollama is not running. Open the Ollama app, wait for the icon in"
    echo "the top menu bar, then re-run this script."
    exit 1
fi

echo "Pulling models (one time, ~6.5 GB total) ..."
"$OLLAMA_BIN" pull qwen3:8b   # chat model: identity, criteria, scoring
"$OLLAMA_BIN" pull bge-m3     # embedding model: semantic pre-filter

chmod +x run_app.command build_index_gui.command setup_mac.sh 2>/dev/null || true

echo
echo "✅ Setup complete."
echo "   1. Put your CVs in the folder 'CV for test' (or point the app at another folder)."
echo "   2. Double-click run_app.command, or run: .venv/bin/python -m streamlit run app.py"
echo "   3. Follow MAC_START.md for the full steps."
