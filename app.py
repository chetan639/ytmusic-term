"""YouTube Music in your terminal: now playing, synced lyrics, and playback controls.

The app is a viewer of the hub (hub.py). If no hub is running it starts one
in-process, so it also works on its own.

Run:  ./run.sh   (or: .venv/bin/python app.py [--port 8765])
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from bisect import bisect_right

from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Footer, Label, ProgressBar, Static
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from hub import DEFAULT_PORT, Hub


def fmt_time(seconds: float) -> str:
    m, s = divmod(int(max(seconds, 0)), 60)
    return f"{m}:{s:02d}"


class ControlButton(Button, can_focus=False):
    """Mouse-clickable button that never steals keyboard focus."""


class LyricLine(Static):
    def __init__(self, text: str, at: float | None = None) -> None:
        super().__init__(text or "♪")
        self.at = at
        if at is not None:
            self.add_class("synced")

    def on_click(self) -> None:
        if self.at is not None:
            self.app.seek_to(self.at)


class LyricsView(VerticalScroll, can_focus=False):
    pass


class YTMusicTerm(App):
    TITLE = "YT Music"
    CSS = """
    Screen { layout: vertical; }

    #now { height: auto; border: round $accent; padding: 0 2; }
    #title { text-style: bold; }
    #meta { color: $text-muted; }

    #progress-row { height: 1; margin-top: 1; }
    #progress-row Label { width: 6; }
    #duration { text-align: right; }
    #bar { width: 1fr; }
    #bar Bar { width: 1fr; }

    #controls { height: auto; align-horizontal: center; margin-top: 1; }
    #controls Button { min-width: 8; margin: 0 1; }

    #lyrics { height: 1fr; padding: 1 4; scrollbar-size: 0 0; }
    LyricLine { width: 100%; text-align: center; color: $text-muted; }
    LyricLine.synced:hover { background: $boost; }
    LyricLine.past { color: $text-disabled; }
    LyricLine.current { color: $accent; text-style: bold; }
    .notice { width: 100%; text-align: center; color: $text-muted; margin-top: 2; }

    #status { height: 1; padding: 0 1; color: $text-muted; }
    #status.connected { color: $success; }
    """
    BINDINGS = [
        ("n", "next", "Next"),
        ("p", "prev", "Previous"),
        ("space", "playpause", "Play/Pause"),
        ("s", "shuffle", "Shuffle"),
        ("r", "repeat", "Repeat"),
        ("left", "seek(-5)", "-5s"),
        ("right", "seek(5)", "+5s"),
        ("q", "quit", "Quit"),
    ]

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        super().__init__()
        self.port = port
        self.hub: Hub | None = None  # set only if this process hosts the hub
        self.conn: ClientConnection | None = None
        self.hub_up = False
        self.browser_up = False

        self.track_key: tuple[str, str] | None = None
        self.duration = 0.0
        self.playing = False
        # Last position reported by the browser and when we got it; we
        # interpolate between updates so lyric highlighting is smooth.
        self.anchor_pos = 0.0
        self.anchor_at = time.monotonic()

        self.line_times: list[float] = []
        self.current_line = -1

    # ---------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        with Vertical(id="now"):
            yield Static("Nothing playing", id="title")
            yield Static("Open music.youtube.com in Chrome", id="meta")
            with Horizontal(id="progress-row"):
                yield Label("0:00", id="elapsed")
                yield ProgressBar(total=1, show_eta=False, show_percentage=False, id="bar")
                yield Label("0:00", id="duration")
            with Horizontal(id="controls"):
                yield ControlButton("⏮", id="prev")
                yield ControlButton("▶", id="playpause", variant="primary")
                yield ControlButton("⏭", id="next")
        yield LyricsView(id="lyrics")
        yield Static("", id="status")
        yield Footer()

    async def on_mount(self) -> None:
        # Host the hub ourselves unless one is already running (e.g. the iTerm2 panel's).
        hub = Hub(self.port)
        try:
            await hub.start()
            self.hub = hub
        except OSError:
            await hub.lyrics_client.close()
        self.update_status()
        self.set_interval(0.1, self.tick)
        self.hub_loop()

    async def on_unmount(self) -> None:
        if self.hub:
            await self.hub.close()

    # ------------------------------------------------------- hub connection
    @work(exclusive=True, group="hub")
    async def hub_loop(self) -> None:
        url = f"ws://127.0.0.1:{self.port}/view"
        while True:
            try:
                async with connect(url) as conn:
                    self.conn, self.hub_up = conn, True
                    self.update_status()
                    async for raw in conn:
                        try:
                            await self.handle(json.loads(raw))
                        except ValueError:
                            continue
            except (OSError, ConnectionClosed):
                pass
            self.conn, self.hub_up, self.browser_up = None, False, False
            self.update_status()
            await asyncio.sleep(1.5)

    async def handle(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "browser":
            self.browser_up = bool(msg.get("connected"))
            self.update_status()
        elif kind == "state":
            self.apply_state(msg)
        elif kind == "lyrics":
            await self.render_lyrics(msg)
        elif kind == "cleared":
            await self.clear_track(msg.get("message") or "Nothing playing")

    async def send_command(self, cmd: str, **extra) -> None:
        if not (self.conn and self.browser_up):
            self.notify("Browser not connected", severity="warning")
            return
        try:
            await self.conn.send(json.dumps({"cmd": cmd, **extra}))
        except ConnectionClosed:
            pass

    def update_status(self) -> None:
        status = self.query_one("#status", Static)
        status.set_class(self.browser_up, "connected")
        if not self.hub_up:
            status.update(f"○ Connecting to hub on 127.0.0.1:{self.port}…")
        elif not self.browser_up:
            status.update("○ Waiting for the Chrome extension")
        else:
            status.update("● Connected to browser")

    # ----------------------------------------------------------------- state
    def apply_state(self, s: dict) -> None:
        title = (s.get("title") or "").strip()
        artist = (s.get("artist") or "").strip()
        album = (s.get("album") or "").strip()

        self.duration = float(s.get("duration") or 0)
        self.playing = bool(s.get("playing"))
        self.anchor_pos = float(s.get("position") or 0)
        self.anchor_at = time.monotonic()
        self.query_one("#playpause", Button).label = "⏸" if self.playing else "▶"

        key = (title, artist)
        if key != self.track_key:
            self.track_key = key
            self.query_one("#title", Static).update(title)
            self.query_one("#meta", Static).update(" — ".join(x for x in (artist, album) if x))

    async def clear_track(self, message: str) -> None:
        self.track_key = None
        self.playing = False
        self.duration = 0
        self.anchor_pos = 0
        self.query_one("#title", Static).update(message)
        self.query_one("#meta", Static).update("")
        self.query_one("#playpause", Button).label = "▶"
        await self.render_lyrics({"status": "empty"})

    @property
    def position(self) -> float:
        pos = self.anchor_pos
        if self.playing:
            pos += time.monotonic() - self.anchor_at
        return min(pos, self.duration) if self.duration else pos

    def tick(self) -> None:
        pos = self.position
        self.query_one("#elapsed", Label).update(fmt_time(pos))
        self.query_one("#duration", Label).update(fmt_time(self.duration))
        self.query_one("#bar", ProgressBar).update(total=self.duration or 1, progress=pos)
        self.highlight_line(pos)

    # ---------------------------------------------------------------- lyrics
    async def render_lyrics(self, msg: dict) -> None:
        self.line_times, self.current_line = [], -1
        view = self.query_one("#lyrics", LyricsView)
        await view.remove_children()

        status = msg.get("status")
        if status == "synced":
            synced = [(float(t), text) for t, text in msg.get("synced", [])]
            self.line_times = [t for t, _ in synced]
            await view.mount_all(LyricLine(text, at) for at, text in synced)
        elif status == "plain":
            await view.mount_all(LyricLine(line) for line in msg.get("plain", []))
        else:
            notice = {
                "loading": "Searching for lyrics…",
                "instrumental": "♪ Instrumental ♪",
                "none": "No lyrics found for this song",
            }.get(status)
            if notice:
                await view.mount(Static(notice, classes="notice"))
        view.scroll_home(animate=False)

    def highlight_line(self, pos: float) -> None:
        if not self.line_times:
            return
        idx = bisect_right(self.line_times, pos + 0.15) - 1  # tiny lead feels more in-sync
        if idx == self.current_line:
            return
        self.current_line = idx
        view = self.query_one("#lyrics", LyricsView)
        lines = list(view.query(LyricLine))
        for i, line in enumerate(lines):
            line.set_class(i == idx, "current")
            line.set_class(i < idx, "past")
        if 0 <= idx < len(lines):
            target = lines[idx].virtual_region.y - view.size.height // 2
            view.scroll_to(y=max(0, target), animate=True, duration=0.3)

    # -------------------------------------------------------------- controls
    @on(Button.Pressed)
    async def handle_control(self, event: Button.Pressed) -> None:
        await self.run_action(event.button.id or "")

    async def action_next(self) -> None:
        await self.send_command("next")

    async def action_prev(self) -> None:
        await self.send_command("prev")

    async def action_playpause(self) -> None:
        await self.send_command("playpause")

    async def action_shuffle(self) -> None:
        await self.send_command("shuffle")

    async def action_repeat(self) -> None:
        await self.send_command("repeat")

    async def action_seek(self, delta: float) -> None:
        self.seek_to(self.position + delta)

    def seek_to(self, position: float) -> None:
        position = max(0.0, min(position, self.duration or position))
        # Optimistic local update so the UI jumps immediately.
        self.anchor_pos, self.anchor_at = position, time.monotonic()
        self.current_line = -2  # force re-highlight
        self.run_worker(self.send_command("seek", position=position))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    YTMusicTerm(args.port).run()


if __name__ == "__main__":
    main()
