#!/usr/bin/env bash
# lead-clock.sh — UserPromptSubmit hook for the main session: adds the "Lead clock" line.
# The work and the notes on what it relies on are in lead-clock.py, next to this file.
# Registered per project next to main-hook.sh. Prints nothing and exits 0 on any error.
command -v python3 >/dev/null 2>&1 || exit 0
python3 "$(dirname "$0")/lead-clock.py" 2>/dev/null
exit 0
