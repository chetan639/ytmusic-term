"""Lyrics lookup via LRCLIB (https://lrclib.net) — free, no API key."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import httpx

API = "https://lrclib.net/api"
USER_AGENT = "ytmusic-term/0.1 (personal terminal lyrics viewer)"

_TIMESTAMP = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
# Bracketed noise YouTube often adds to titles, e.g. "(Official Video)", "[Lyrics]".
_NOISE = re.compile(
    r"\s*[\(\[][^\)\]]*\b(official|video|audio|lyrics?|visuali[sz]er|remaster(ed)?|"
    r"feat\.?|ft\.?|explicit|hd|hq|mv|m/v)\b[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
_FEAT = re.compile(r"\s+(feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)


@dataclass
class Lyrics:
    synced: list[tuple[float, str]] = field(default_factory=list)  # (seconds, line)
    plain: list[str] = field(default_factory=list)
    instrumental: bool = False

    @property
    def found(self) -> bool:
        return bool(self.synced or self.plain or self.instrumental)


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """Parse LRC text; supports multiple timestamps per line ([00:12.00][01:30.00]...)."""
    out: list[tuple[float, str]] = []
    for raw in text.splitlines():
        stamps = list(_TIMESTAMP.finditer(raw))
        if not stamps:
            continue
        lyric = raw[stamps[-1].end():].strip()
        for m in stamps:
            out.append((int(m.group(1)) * 60 + float(m.group(2)), lyric))
    out.sort(key=lambda x: x[0])
    return out


def clean_title(title: str) -> str:
    return _FEAT.sub("", _NOISE.sub("", title)).strip() or title


def primary_artist(artist: str) -> str:
    return re.split(r",|&| x | and |\s(?:feat\.?|ft\.?)\s", artist, maxsplit=1)[0].strip() or artist


def _to_lyrics(rec: dict) -> Lyrics:
    return Lyrics(
        synced=parse_lrc(rec.get("syncedLyrics") or ""),
        plain=(rec.get("plainLyrics") or "").splitlines(),
        instrumental=bool(rec.get("instrumental")),
    )


class LyricsClient:
    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=10, headers={"User-Agent": USER_AGENT})
        self._cache: dict[tuple[str, str], Lyrics] = {}

    async def close(self) -> None:
        await self._http.aclose()

    async def fetch(self, title: str, artist: str, album: str = "", duration: float = 0) -> Lyrics:
        key = (title.lower(), artist.lower())
        if key in self._cache:
            return self._cache[key]

        lyrics = await self._lookup(title, artist, album, duration)
        if lyrics.found:  # don't cache misses: a transient error shouldn't stick
            self._cache[key] = lyrics
        return lyrics

    async def _lookup(self, title: str, artist: str, album: str, duration: float) -> Lyrics:
        t, a = clean_title(title), primary_artist(artist)

        # 1) Exact match on title/artist/album/length.
        params = {"track_name": t, "artist_name": a}
        if album:
            params["album_name"] = album
        if duration:
            params["duration"] = round(duration)
        exact = await self._get("/get", params)
        if not (isinstance(exact, dict) and (exact.get("syncedLyrics") or exact.get("plainLyrics") or exact.get("instrumental"))):
            exact = None

        # 2) Search too: the database often holds several user-submitted copies of
        #    a song and the exact match is sometimes the badly timed one, so we let
        #    the copies vote on timing.
        results = await self._get("/search", {"track_name": t, "artist_name": a})
        results = results if isinstance(results, list) else []
        if exact and not exact.get("instrumental"):
            voted = self._consensus([exact, *results], duration, prefer=exact)
            if voted is not None:
                return _to_lyrics(voted)
        if exact:
            return _to_lyrics(exact)
        if results:
            voted = self._consensus(results, duration)
            return _to_lyrics(voted if voted is not None else self._best(results, duration))

        # 3) Free-text search as a last resort.
        results = await self._get("/search", {"q": f"{t} {a}"})
        if isinstance(results, list) and results:
            voted = self._consensus(results, duration)
            return _to_lyrics(voted if voted is not None else self._best(results, duration))
        return Lyrics()

    @staticmethod
    def _consensus(records: list[dict], duration: float, prefer: dict | None = None) -> dict | None:
        """Pick synced lyrics whose timing most same-length copies agree on.

        Copies are grouped by when their first sung line starts (within 1s).
        The biggest group wins; within it, `prefer` (the exact match) is used
        if present. Returns None if no copy has usable synced lyrics.
        """
        candidates = []
        for r in records:
            lines = [(t, text) for t, text in parse_lrc(r.get("syncedLyrics") or "") if text]
            if not lines:
                continue
            if duration:
                rec_dur = r.get("duration") or 0
                if rec_dur and abs(rec_dur - duration) > 3:
                    continue  # a different version of the song
                if lines[-1][0] > duration + 1:
                    continue  # lyrics run past the end of the song: timed for another version
            candidates.append((lines[0][0], r))
        if not candidates:
            return None

        groups: list[list[tuple[float, dict]]] = []
        for first, r in sorted(candidates, key=lambda c: c[0]):
            if groups and first - groups[-1][0][0] <= 1.0:
                groups[-1].append((first, r))
            else:
                groups.append([(first, r)])
        prefer_id = prefer.get("id") if prefer else None
        best = max(groups, key=lambda g: (len(g), any(r.get("id") == prefer_id for _, r in g)))
        for _, r in best:
            if prefer_id is not None and r.get("id") == prefer_id:
                return r
        return best[0][1]

    @staticmethod
    def _best(results: list[dict], duration: float) -> dict:
        def score(r: dict) -> tuple:
            dur_diff = abs((r.get("duration") or 0) - duration) if duration else 0
            # Prefer: right length (timings match) > has synced lyrics > closest length.
            return (dur_diff > 5, not r.get("syncedLyrics"), dur_diff)

        return min(results, key=score)

    async def _get(self, path: str, params: dict):
        try:
            resp = await self._http.get(API + path, params=params)
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        try:
            return resp.json()
        except ValueError:
            return None
