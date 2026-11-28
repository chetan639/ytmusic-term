#!/usr/bin/env bash
# Installs the iTerm2 Toolbelt panel (AutoLaunch script) and the Python deps.
set -euo pipefail
cd "$(dirname "$0")"
PROJECT="$(pwd)"

if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -r requirements.txt

AUTOLAUNCH="$HOME/Library/Application Support/iTerm2/Scripts/AutoLaunch"
mkdir -p "$AUTOLAUNCH"
# iTerm2 treats every folder in AutoLaunch as a script package, so keep it clean.
rm -rf "$AUTOLAUNCH/__pycache__"
rm -f "$AUTOLAUNCH/ytmusic_panel.py"
# Install a real file (not a symlink) with this project's path filled in.
PROJECT="$PROJECT" python3 -c '
import os, sys
src = open(os.path.join(os.environ["PROJECT"], "iterm", "ytmusic_panel.py")).read()
sys.stdout.write(src.replace("__PROJECT_DIR__", os.environ["PROJECT"].replace("\\", "\\\\").replace("\"", "\\\"")))
' > "$AUTOLAUNCH/ytmusic_panel.py"
echo "Installed: $AUTOLAUNCH/ytmusic_panel.py (project: $PROJECT)"

cat <<MSG

Next steps in iTerm2:
  1. Preferences → General → Magic → tick "Enable Python API".
  2. Scripts menu → AutoLaunch → ytmusic_panel.py
     (first time only: allow iTerm2 to download its Python runtime).
  3. Toolbelt menu → Show Toolbelt (⌘⇧B), then Toolbelt → tick "YT Music".
From now on it starts automatically whenever iTerm2 opens.
MSG
