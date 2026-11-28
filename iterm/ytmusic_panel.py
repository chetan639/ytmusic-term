#!/usr/bin/env python3
"""iTerm2 AutoLaunch script: adds a "YT Music" panel to the Toolbelt (right sidebar).

Copied into ~/Library/Application Support/iTerm2/Scripts/AutoLaunch/ by
install-iterm-panel.sh (which fills in PROJECT_DIR below). It makes sure the hub is running (and restarts it if
it dies), then registers a web-view tool pointing at the hub's panel page.
"""

import asyncio
import os
import socket
import subprocess
import sys

import iterm2

PORT = 8765
PROJECT_DIR = "__PROJECT_DIR__"  # set by install-iterm-panel.sh
PROJECT = (
    PROJECT_DIR
    if not PROJECT_DIR.startswith("__")
    else os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
)
PYTHON = os.path.join(PROJECT, ".venv", "bin", "python")
HUB = os.path.join(PROJECT, "hub.py")
LOG = os.path.join(PROJECT, "hub.log")
PANEL_URL = f"http://127.0.0.1:{PORT}/panel"


def iterm_pid() -> int:
    """iTerm2 launches us through a wrapper script, so iTerm2 is our grandparent."""
    out = subprocess.run(["ps", "-o", "ppid=", "-p", str(os.getppid())], capture_output=True, text=True)
    try:
        return int(out.stdout.strip())
    except ValueError:
        return 0


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def hub_running() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
            return True
    except OSError:
        return False


def start_hub() -> None:
    with open(LOG, "a") as log:
        subprocess.Popen(
            [PYTHON, HUB, "--port", str(PORT)],
            cwd=PROJECT,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,  # keep running independently of this script
        )


async def ensure_hub(wait: float = 5.0) -> None:
    if hub_running():
        return
    start_hub()
    deadline = asyncio.get_running_loop().time() + wait
    while not hub_running() and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)


async def main(connection):
    parent = iterm_pid()
    await ensure_hub()
    await iterm2.tool.async_register_web_view_tool(
        connection, "YT Music", "com.ytmusic-term.panel", False, PANEL_URL
    )
    # Watchdog: bring the hub back if it stops (the panel reconnects on its own),
    # and exit when iTerm2 quits so old copies of this script don't pile up.
    while True:
        await asyncio.sleep(5)
        if parent > 1 and not alive(parent):
            sys.exit(0)
        await ensure_hub()


iterm2.run_forever(main)
