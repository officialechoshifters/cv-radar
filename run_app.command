#!/usr/bin/env bash
# Double-click this file in Finder to open the CV Radar app in your browser.
# (macOS equivalent of the Windows workflow: it starts Streamlit on :8501.)
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    echo "No virtual environment found in this folder."
    echo "Run the one-time setup first:   bash setup_mac.sh"
    read -n 1 -s -r -p "Press any key to close..."
    exit 1
fi

if ! curl -sf -m 5 http://localhost:11434/api/tags >/dev/null 2>&1; then
    echo "Ollama is not running — start the Ollama app first (ranking needs it)."
fi

exec .venv/bin/python -m streamlit run app.py
