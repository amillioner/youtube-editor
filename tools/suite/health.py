"""What is set up on this computer, in plain English. Never returns key values."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import threading
import time
from typing import Any

_lock = threading.Lock()
_cache: tuple[float, list[dict[str, Any]]] | None = None
CACHE_S = 60


def _nvenc_works() -> bool:
    """Encode a few frames: ffmpeg lists the encoder even on computers without an NVIDIA card."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=256x256:d=0.1",
             "-c:v", "h264_nvenc", "-f", "null", "-"],
            capture_output=True, timeout=20,
        )
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _youtube() -> tuple[bool, str]:
    try:
        from quran_clips.publish import account_state
        state = account_state()
    except ImportError as e:
        return False, f"Google libraries are not installed ({e.name}). Run: venv\\Scripts\\python -m pip install -r requirements.txt"
    return state["ready"], state["message"]


def _run() -> list[dict[str, Any]]:
    from clip_factory.common import load_env

    env = load_env()
    ffmpeg = bool(shutil.which("ffmpeg"))
    signed_in, youtube_message = _youtube()
    get_ffmpeg = "Install it (winget install Gyan.FFmpeg), then restart the tools. Nothing can be cut without it."

    def key(name: str, on: str, off: str) -> tuple[str, bool, bool, str, str]:
        return name, bool(env.get(name)), False, on, f"{off} Add {name} to .env."

    rows = [
        ("ffmpeg", ffmpeg, True, "Cuts and joins video.", get_ffmpeg),
        ("ffprobe", bool(shutil.which("ffprobe")), True, "Reads video details.", get_ffmpeg),
        ("NVIDIA encoder", ffmpeg and _nvenc_works(), False, "Quran Clips encodes on the graphics card.",
         "Not available, so Quran Clips encodes on the processor. Same result, slower."),
        ("yt-dlp", bool(shutil.which("yt-dlp") and shutil.which("node")), False, "YouTube links work.",
         "YouTube links are off. They need both yt-dlp and Node.js installed."),
        ("Scene detection", importlib.util.find_spec("scenedetect") is not None, False,
         "Clip Factory can find scene changes.",
         "Clip Factory falls back to a simpler scene finder. Run: venv\\Scripts\\python -m pip install -r requirements.txt"),
        key("DEEPSEEK_API_KEY", "DeepSeek reads prayer summaries.", "Summaries are read by the simpler built-in parser."),
        key("GEMINI_API_KEY", "Gemini picks clips in Clip Factory.", "Clip Factory cannot pick clips; scenes and full video still work."),
        key("ELEVENLABS_API_KEY", "AI voice is available.", "AI voice is off."),
        ("YouTube upload", signed_in, False, "Signed in. Clips can be uploaded as private drafts.", youtube_message),
    ]
    return [
        {"name": name, "ok": ok, "required": required, "message": on if ok else off}
        for name, ok, required, on, off in rows
    ]


def checks(*, fresh: bool = False) -> list[dict[str, Any]]:
    global _cache
    with _lock:
        if fresh or _cache is None or time.monotonic() - _cache[0] > CACHE_S:
            _cache = (time.monotonic(), _run())
        return _cache[1]
