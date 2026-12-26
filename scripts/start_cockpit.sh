#!/usr/bin/env bash
# Opens the Cockpit at http://127.0.0.1:8770 (this Mac only): chart, positions, reasons, and the session controls.
# It trades nothing by itself. A sandbox run still needs your Start.
cd "$(dirname "$0")/.."
exec .venv/bin/python -m aise.viewer.server --open "$@"
