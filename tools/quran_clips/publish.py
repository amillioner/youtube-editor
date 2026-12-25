"""Upload finished clips to YouTube as private drafts, one at a time."""
from __future__ import annotations

import queue
import threading
from typing import Any

import yt_upload

from . import history

CATEGORY_EDUCATION = 27
AUTH_COMMAND = r"venv\Scripts\python tools\yt_upload.py auth"


def account_state() -> dict[str, Any]:
    if not yt_upload.CLIENT_SECRET.exists():
        return {"ready": False, "message": "YouTube upload is not set up yet. Follow tools/yt_upload_SETUP.md once."}
    if not yt_upload.TOKEN.exists():
        return {"ready": False, "message": f"Sign in to YouTube once: {AUTH_COMMAND}"}
    return {"ready": True, "message": ""}


class PublishError(Exception):
    pass


class Uploads:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._state: dict[tuple[str, str], dict[str, Any]] = {}
        self._started = False

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"job_id": j, "clip_id": c, **s} for (j, c), s in self._state.items()]

    def add(self, job_id: str, clip_id: str) -> None:
        clip = history.clip(job_id, clip_id)
        if not clip:
            raise PublishError("Clip not found")
        account = account_state()
        if not account["ready"]:
            raise PublishError(account["message"])
        if clip.get("youtube_id"):
            raise PublishError("This clip is already on YouTube")
        errors = yt_upload.validate(self._plan(job_id, clip_id))
        if errors:
            raise PublishError("; ".join(errors))
        key = (job_id, clip_id)
        with self._lock:
            if self._state.get(key, {}).get("status") in ("queued", "uploading"):
                raise PublishError("This clip is already uploading")
            self._state[key] = {"status": "queued", "percent": 0, "error": None}
            if not self._started:
                self._started = True
                threading.Thread(target=self._loop, daemon=True).start()
        self._queue.put(key)

    def _plan(self, job_id: str, clip_id: str) -> dict[str, Any]:
        clip = history.clip(job_id, clip_id) or {}
        root = history.job_dir(job_id)
        video = history.clip_video(root, clip_id) if root else None
        return {
            "video": str(video.resolve()) if video else "",
            "title": clip.get("youtube_title") or "",
            "description": clip.get("description") or "",
            "categoryId": CATEGORY_EDUCATION,
            "privacy": "private",
        }

    def _loop(self) -> None:
        while True:
            key = self._queue.get()
            state = self._state[key]
            state["status"] = "uploading"
            try:
                creds = yt_upload.load_creds()
                if creds is None:
                    raise PublishError(f"Sign in to YouTube again: {AUTH_COMMAND}")
                vid = yt_upload.do_upload(
                    self._plan(*key), creds=creds, on_progress=lambda pct: state.update(percent=pct)
                )
                history.update_clip(*key, youtube_id=vid, uploaded=True)
                state.update(status="done", percent=100)
            except Exception as e:
                state.update(status="error", error=str(e) or type(e).__name__)


uploads = Uploads()
