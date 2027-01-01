#!/usr/bin/env bash
# Double-click this file in Finder to open the CV Radar index-builder window.
# (macOS equivalent of build_index_gui.bat — closing the window does NOT stop
#  the build; reopen it anytime to watch progress.)
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    echo "No virtual environment found in this folder."
    echo "Run the one-time setup first:   bash setup_mac.sh"
    read -n 1 -s -r -p "Press any key to close..."
    exit 1
fi

exec .venv/bin/python scripts/build_gui.py
