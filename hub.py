"""Hub: the single process that talks to the Chrome extension.

    Chrome extension ──ws "/"──►  Hub  ◄──ws "/view"── viewers (iTerm2 panel, Textual app)
                                   │
                                   ├─ fetches lyrics (LRCLIB) once per song
                                   └─ serves the panel page at http://127.0.0.1:<port>/panel

Messages pushed to viewers:
    {"type": "browser", "connected": bool}
    {"type": "state", title, artist, album, artwork, position, duration, playing,
     shuffle: bool|null, repeat: "off"|"all"|"one"|null}
    {"type": "lyrics", "key": [title, artist], "status": "loading"|"synced"|"plain"|"instrumental"|"none",
     "synced": [[seconds, text], ...], "plain": [text, ...]}
    {"type": "cleared", "message": str}
Viewers send commands: {"cmd": "next"|"prev"|"playpause"|"seek"|"shuffle"|"repeat", "position"?: float}

Run standalone:  .venv/bin/python hub.py [--port 8765]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from lyrics import LyricsClient

DEFAULT_PORT = 8765
PANEL_HTML = Path(__file__).with_name("panel.html")
FONTS = {  # fonts bundled for the panel, served at /fonts/<name>
    "DepartureMono-Regular.woff2": Path(__file__).with_name("fonts") / "DepartureMono-Regular.woff2",
}
EXTENSION_ORIGIN = re.compile(r"^chrome-extension://[a-p]{32}$")


class Hub:
    def __init__(self, port: int = DEFAULT_PORT) -> None:
        self.port = port
        self.extensions: set[ServerConnection] = set()
        # With several browsers connected (e.g. Chrome + Brave) we follow one:
        # the one that's playing. `latest` keeps each browser's last state.
        self.latest: dict[ServerConnection, dict | None] = {}
        self.active: ServerConnection | None = None
        self.viewers: set[ServerConnection] = set()
        self.lyrics_client = LyricsClient()
        self.server: Server | None = None

        self.state: dict | None = None
        self.track_key: tuple[str, str] | None = None
        self.lyrics_msg: dict | None = None
        self._lyrics_task: asyncio.Task | None = None

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> Server:
        """Start listening. Raises OSError if the port is taken (e.g. another hub)."""
        self.server = await serve(
            self.handle, "127.0.0.1", self.port, process_request=self.process_request
        )
        return self.server

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        await self.lyrics_client.close()

    # ------------------------------------------------------- HTTP + security
    def process_request(self, conn: ServerConnection, request: Request) -> Response | None:
        path = request.path.split("?")[0]
        is_ws = request.headers.get("Upgrade", "").lower() == "websocket"

        if not is_ws:
            if path in ("/", "/panel"):
                return _file_response(PANEL_HTML.read_bytes(), "text/html; charset=utf-8", "no-store")
            if path.startswith("/fonts/") and path[len("/fonts/"):] in FONTS:
                font = FONTS[path[len("/fonts/"):]]
                return _file_response(font.read_bytes(), "font/woff2", "max-age=86400")
            return conn.respond(404, "Not found\n")

        # Websites must never be able to drive the player: check Origin per endpoint.
        origin = request.headers.get("Origin")
        if path == "/":
            allowed = origin is None or bool(EXTENSION_ORIGIN.match(origin))
        elif path == "/view":
            allowed = origin is None or origin in (
                f"http://127.0.0.1:{self.port}",
                f"http://localhost:{self.port}",
            )
        else:
            return conn.respond(404, "Not found\n")
        return None if allowed else conn.respond(403, "Forbidden\n")

    # ------------------------------------------------------------- websocket
    async def handle(self, conn: ServerConnection) -> None:
        if conn.request.path.split("?")[0] == "/view":
            await self.handle_viewer(conn)
        else:
            await self.handle_extension(conn)

    async def handle_extension(self, conn: ServerConnection) -> None:
        self.extensions.add(conn)
        self.latest[conn] = None
        self.broadcast({"type": "browser", "connected": True})
        try:
            async for raw in conn:
                msg = _parse(raw)
                if msg.get("type") == "state":
                    self.latest[conn] = msg
                    self.pick_active(conn, msg)
                    if conn is self.active:
                        self.on_state(msg)
                elif msg.get("type") == "disconnected":
                    self.latest[conn] = None
                    if conn is self.active:
                        self.switch_to_other(conn, "YouTube Music tab closed")
        except ConnectionClosed:
            pass
        finally:
            self.extensions.discard(conn)
            self.latest.pop(conn, None)
            if conn is self.active:
                self.switch_to_other(conn, "YouTube Music tab closed")
            if not self.extensions:
                self.broadcast({"type": "browser", "connected": False})

    def pick_active(self, conn: ServerConnection, state: dict) -> None:
        """Follow the browser that's playing; stick with the current one otherwise."""
        if self.active is None:
            self.active = conn
            return
        if conn is self.active:
            return
        current = self.latest.get(self.active) or {}
        if state.get("playing") and not current.get("playing"):
            self.active = conn

    def switch_to_other(self, gone: ServerConnection, message: str) -> None:
        """The followed browser closed its tab or disconnected: move to another one."""
        others = [c for c in self.extensions if c is not gone and (self.latest.get(c) or {}).get("title")]
        others.sort(key=lambda c: not self.latest[c].get("playing"))  # playing first
        self.active = others[0] if others else None
        if self.active:
            self.on_state(self.latest[self.active])
        else:
            self.clear(message)

    async def handle_viewer(self, conn: ServerConnection) -> None:
        self.viewers.add(conn)
        try:
            # Bring the new viewer up to date immediately.
            await conn.send(json.dumps({"type": "browser", "connected": bool(self.extensions)}))
            if self.state:
                await conn.send(json.dumps(self.state))
            if self.lyrics_msg:
                await conn.send(json.dumps(self.lyrics_msg))
            async for raw in conn:
                msg = _parse(raw)
                if msg.get("cmd") in ("next", "prev", "playpause", "seek", "shuffle", "repeat"):
                    await self.send_to_browser(msg)
        except ConnectionClosed:
            pass
        finally:
            self.viewers.discard(conn)

    def broadcast(self, msg: dict) -> None:
        if not self.viewers:
            return
        payload = json.dumps(msg)
        for conn in list(self.viewers):
            asyncio.ensure_future(_safe_send(conn, payload))

    async def send_to_browser(self, msg: dict) -> None:
        # Only the browser we're following, so "next" doesn't skip in every browser.
        if self.active:
            await _safe_send(self.active, json.dumps(msg))

    # ----------------------------------------------------------------- state
    def on_state(self, s: dict) -> None:
        title = (s.get("title") or "").strip()
        artist = (s.get("artist") or "").strip()
        if not title:
            self.clear("Nothing playing")
            return

        self.state = s
        key = (title, artist)
        if key != self.track_key:
            self.track_key = key
            self.start_lyrics(title, artist, (s.get("album") or "").strip(), float(s.get("duration") or 0))
        self.broadcast(s)

    def clear(self, message: str) -> None:
        if self.track_key is None and self.state is None:
            return
        self.state = self.track_key = self.lyrics_msg = None
        if self._lyrics_task:
            self._lyrics_task.cancel()
        self.broadcast({"type": "cleared", "message": message})

    def start_lyrics(self, title: str, artist: str, album: str, duration: float) -> None:
        if self._lyrics_task:
            self._lyrics_task.cancel()
        self.lyrics_msg = {"type": "lyrics", "key": [title, artist], "status": "loading"}
        self.broadcast(self.lyrics_msg)
        self._lyrics_task = asyncio.create_task(self._fetch_lyrics(title, artist, album, duration))

    async def _fetch_lyrics(self, title: str, artist: str, album: str, duration: float) -> None:
        lyrics = await self.lyrics_client.fetch(title, artist, album, duration)
        if self.track_key != (title, artist):
            return
        if lyrics.synced:
            status = "synced"
        elif lyrics.plain:
            status = "plain"
        elif lyrics.instrumental:
            status = "instrumental"
        else:
            status = "none"
        self.lyrics_msg = {
            "type": "lyrics",
            "key": [title, artist],
            "status": status,
            "synced": lyrics.synced,
            "plain": lyrics.plain if status == "plain" else [],
        }
        self.broadcast(self.lyrics_msg)


def _parse(raw) -> dict:
    try:
        msg = json.loads(raw)
    except ValueError:
        return {}
    return msg if isinstance(msg, dict) else {}


async def _safe_send(conn: ServerConnection, payload: str) -> None:
    try:
        await conn.send(payload)
    except ConnectionClosed:
        pass


def _file_response(body: bytes, content_type: str, cache_control: str) -> Response:
    headers = Headers(
        [
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Cache-Control", cache_control),
        ]
    )
    return Response(200, "OK", headers, body)


async def _main(port: int) -> None:
    hub = Hub(port)
    try:
        await hub.start()
    except OSError:
        print(f"Port {port} is busy — a hub is probably already running. Exiting.")
        return
    print(f"Hub listening on ws://127.0.0.1:{port}  (panel: http://127.0.0.1:{port}/panel)", flush=True)
    await asyncio.Future()  # run forever


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="YT Music terminal hub")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    asyncio.run(_main(parser.parse_args().port))
