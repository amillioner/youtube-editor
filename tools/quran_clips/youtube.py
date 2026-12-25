"""YouTube as a source: read a video's details, then download it once into a cache."""
from __future__ import annotations

import json
import re
import subprocess
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from clip_factory.common import JOBS_DIR

from .titles import format_clock

# The leading underscore keeps it out of the job history.
CACHE_DIR = JOBS_DIR / "_youtube_cache"
# Default player clients: the old forced "android,tv" ones stopped working. They need a JS runtime.
_BASE = ["yt-dlp", "--no-update", "--no-playlist", "--js-runtimes", "node"]
_RANGE = re.compile(r"\d{1,2}:\d{2}\s*(?:-|–|—|to)\s*\d{1,2}:\d{2}")


class YouTubeError(Exception):
    pass


def video_id(url: str) -> str:
    """The 11-character id, or YouTubeError. Only YouTube links ever reach yt-dlp."""
    u = urlparse((url or "").strip())
    host = (u.hostname or "").lower()
    vid = ""
    if u.scheme in ("http", "https"):
        if host == "youtu.be":
            vid = u.path.strip("/").split("/")[0]
        elif host == "youtube.com" or host.endswith(".youtube.com"):
            m = re.match(r"/(?:live|shorts|embed)/([^/]+)", u.path)
            vid = m.group(1) if m else (parse_qs(u.query).get("v") or [""])[0]
    if not re.fullmatch(r"[\w-]{11}", vid):
        raise YouTubeError("Paste a link to one YouTube video")
    return vid


def _watch_url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def _reason(stderr: str) -> str:
    errors = [ln for ln in stderr.splitlines() if ln.startswith("ERROR")]
    text = errors[-1] if errors else (stderr.strip()[-300:] or "unknown error")
    return f"yt-dlp failed: {text}. If this keeps happening, update yt-dlp."


def summary_from(info: dict[str, Any]) -> str:
    """Text for the summary box: a description with time ranges, else the chapters."""
    desc = info.get("description") or ""
    if len(_RANGE.findall(desc)) >= 2:
        return desc.strip()
    return "\n".join(
        f"* {c.get('title')} ({format_clock(c['start_time'])} - {format_clock(c['end_time'])})"
        for c in info.get("chapters") or []
        if c.get("start_time") is not None and c.get("end_time")
    )


def fetch_info(url: str) -> dict[str, Any]:
    vid = video_id(url)
    try:
        r = subprocess.run(
            [*_BASE, "--dump-json", "--skip-download", _watch_url(vid)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
        )
    except FileNotFoundError:
        raise YouTubeError("yt-dlp is not installed") from None
    except subprocess.TimeoutExpired:
        raise YouTubeError("YouTube did not answer in time. Try again.") from None
    if r.returncode != 0:
        raise YouTubeError(_reason(r.stderr))
    info = json.loads(r.stdout)
    return {
        "id": vid,
        "url": _watch_url(vid),
        "title": info.get("title") or vid,
        "duration_s": info.get("duration"),
        "summary": summary_from(info),
    }


class Downloads:
    """One download per video, shared by the preview and by any job that needs it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: dict[str, dict[str, Any]] = {}

    def cached(self, vid: str) -> Path | None:
        path = CACHE_DIR / f"{vid}.mp4"
        return path if re.fullmatch(r"[\w-]{11}", vid) and path.is_file() else None

    def start(self, url: str) -> str:
        vid = video_id(url)
        with self._lock:
            state = self._active.get(vid)
            if self.cached(vid) or (state and state["status"] == "running"):
                return vid
            state = {"status": "running", "percent": 0, "error": None, "finished": threading.Event()}
            self._active[vid] = state
        threading.Thread(target=self._run, args=(vid, state), daemon=True).start()
        return vid

    def state(self, vid: str) -> dict[str, Any]:
        if self.cached(vid):
            return {"status": "done", "percent": 100, "error": None}
        state = self._active.get(vid)
        if not state:
            return {"status": "none", "percent": 0, "error": None}
        return {k: state[k] for k in ("status", "percent", "error")}

    def wait(self, url: str, on_percent=None) -> Path:
        """Download if needed, and return the file."""
        vid = self.start(url)
        while not self.cached(vid):
            state = self._active[vid]
            if state["finished"].wait(0.5) and not self.cached(vid):
                raise YouTubeError(state["error"] or "Download failed")
            if on_percent:
                on_percent(state["percent"])
        return self.cached(vid)

    def _run(self, vid: str, state: dict[str, Any]) -> None:
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            # Download under another name, so a half-written file is never taken for the video.
            part = CACHE_DIR / f"{vid}.download.mp4"
            cmd = [
                *_BASE, "--newline", "--progress", "--progress-template", "download:PCT %(progress._percent_str)s",
                "-f", "bv*+ba/b", "--merge-output-format", "mp4", "--remux-video", "mp4",
                "-o", str(CACHE_DIR / f"{vid}.download.%(ext)s"), _watch_url(vid),
            ]
            tail: list[str] = []
            with subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace"
            ) as p:
                for line in p.stdout:
                    m = re.search(r"PCT\s+([\d.]+)%", line)
                    if m:
                        state["percent"] = int(float(m.group(1)))
                    else:
                        tail = [*tail[-20:], line]
            if p.returncode != 0 or not part.is_file():
                raise YouTubeError(_reason("".join(tail)))
            part.replace(CACHE_DIR / f"{vid}.mp4")
            state["status"] = "done"
        except FileNotFoundError:
            state.update(status="error", error="yt-dlp is not installed")
        except Exception as e:
            state.update(status="error", error=str(e))
        finally:
            state["finished"].set()


downloads = Downloads()
