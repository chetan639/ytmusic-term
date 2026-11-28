#!/usr/bin/env bash
# Removes the iTerm2 panel and stops the background hub.
set -euo pipefail
rm -f "$HOME/Library/Application Support/iTerm2/Scripts/AutoLaunch/ytmusic_panel.py"
pkill -f "ytmusic-term/hub.py" 2>/dev/null || true
echo "Removed the AutoLaunch script and stopped the hub. Restart iTerm2 to drop the Toolbelt entry."
