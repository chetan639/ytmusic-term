# ytmusic-term

Shows what's playing on YouTube Music (in Chrome) in iTerm2, with synced,
auto-scrolling lyrics and playback controls. Two ways to view it:

- **iTerm2 Toolbelt panel** — a sidebar on the right that stays visible in every tab.
- **Terminal app** (`./run.sh`) — a full-screen Textual UI with keyboard shortcuts.

<p align="center">
  <img src="docs/panel.png" width="320" alt="The YT Music sidebar panel in iTerm2: album art, song title, progress bar, shuffle, playback and repeat controls, and synced lyrics with the current line highlighted">
</p>

```
Chrome extension ──ws──► hub.py (127.0.0.1:8765) ◄──ws── iTerm2 panel (panel.html)
                           │                     ◄──ws── terminal app (app.py)
                           └── lyrics from lrclib.net
```

## Requirements

- macOS
- Google Chrome
- Python 3.10+
- iTerm2 (only for the sidebar panel)

## Install

```bash
git clone https://github.com/chetan639/ytmusic-term.git
cd ytmusic-term
```

## Setup (one time)

1. **Load the extension in Chrome**
   - Open `chrome://extensions`
   - Turn on **Developer mode** (top right)
   - Click **Load unpacked** → pick the `extension/` folder in this project
2. **Reload any open music.youtube.com tabs** so the extension's script loads there.

## iTerm2 sidebar panel (every tab)

```bash
./install-iterm-panel.sh
```

Then in iTerm2 (one time):
1. **Preferences → General → Magic → Enable Python API**
2. **Scripts → AutoLaunch → ytmusic_panel.py** (allow iTerm2 to download its Python runtime the first time)
3. **Toolbelt → Show Toolbelt** (⌘⇧B), then in the same **Toolbelt** menu tick **YT Music**. Drag the
   Toolbelt's left edge to resize it.

After that it starts automatically every time iTerm2 opens. The script keeps the hub
running in the background (log: `hub.log`). Remove it with `./uninstall-iterm-panel.sh`.

## Terminal app

```bash
./run.sh            # first run creates .venv and installs deps
```

Play something on music.youtube.com. The status line turns green once the browser is
connected. If the hub isn't already running (e.g. no iTerm2 panel), the app starts one itself.

## Controls

Panel: click the buttons, the progress bar (seek) or any lyric line.
Terminal app:

| Action            | Keyboard | Mouse                    |
|-------------------|----------|--------------------------|
| Next song         | `n`      | click ⏭                  |
| Previous song     | `p`      | click ⏮                  |
| Play / pause      | `space`  | click ⏯                  |
| Shuffle on / off  | `s`      | click the shuffle button |
| Repeat off → all → one | `r` | click the repeat button |
| Seek ±5 seconds   | `←` `→`  |                          |
| Jump to a lyric   |          | click a lyric line       |
| Quit              | `q`      |                          |

## Notes

- **Lyrics** come from [LRCLIB](https://lrclib.net) (free, no key). Most popular songs
  have time-synced lyrics; some only have plain text, and some aren't there at all.
- **Previous** behaves like YouTube Music's button: if you're a few seconds into the
  song it restarts it; press again to go to the previous track.
- **Multiple YT Music tabs:** the extension follows whichever tab is playing.
- **Different port:** change `WS_URL` in `extension/background.js`, `PORT` in
  `iterm/ytmusic_panel.py`, and run `./run.sh --port <port>`.
- **Security:** the hub only listens on 127.0.0.1 and checks the Origin of every
  WebSocket connection, so websites can't control your player.
- If YouTube Music changes its page layout and next/previous stop working, update the
  `BUTTONS` selectors at the top of `handleCommand` in `extension/content.js`, then click
  the reload icon on the extension in `chrome://extensions` and reload the YT Music tab.

## License

MIT, see [LICENSE](LICENSE).

*Not affiliated with or endorsed by Google or YouTube. "YouTube Music" is a trademark of Google LLC.*
