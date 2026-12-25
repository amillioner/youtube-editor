"""Saved Quran Clips jobs on disk: listing, details for re-cutting, and the upload checklist."""
from __future__ import annotations

import json
import math
import os
import threading
from pathlib import Path
from typing import Any

from clip_factory.common import JOBS_DIR

from .titles import format_clock

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
PACKAGING = "packaging.json"
REQUEST = "request.json"
LOG = "job.log"

_write_lock = threading.Lock()


def job_dir(job_id: str | None) -> Path | None:
    """Folder of a saved Quran Clips job, or None. Only direct children of the jobs folder count."""
    if not job_id or job_id.startswith((".", "_")) or any(c in job_id for c in '/\\:\0'):
        return None
    root = JOBS_DIR / job_id
    # Clip Factory shares the folder; only Quran jobs have one of these files.
    if (root / PACKAGING).is_file() or (root / REQUEST).is_file():
        return root
    return None


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def source_video(root: Path) -> Path | None:
    folder = root / "input"
    if not folder.is_dir():
        return None
    return next((p for p in sorted(folder.iterdir()) if p.suffix.lower() in VIDEO_SUFFIXES), None)


def clip_video(root: Path, clip_id: str) -> Path | None:
    for clip in _read_json(root / PACKAGING).get("clips") or []:
        if clip.get("id") == clip_id:
            path = root / "output" / Path(str(clip.get("video") or "")).name
            return path if path.is_file() else None
    return None


def list_jobs() -> list[dict[str, Any]]:
    out = []
    for entry in JOBS_DIR.iterdir() if JOBS_DIR.is_dir() else []:
        root = job_dir(entry.name)
        if root is None:
            continue
        done = (root / PACKAGING).is_file()
        clips = _read_json(root / PACKAGING).get("clips") or [] if done else []
        out.append(
            {
                "job_id": entry.name,
                "status": "done" if done else "error",
                "error": None if done else "Did not finish",
                "clip_count": len(clips),
                "uploaded_count": sum(bool(c.get("uploaded")) for c in clips),
                "has_source": source_video(root) is not None,
                # request.json is never rewritten; the checklist rewrites packaging.json.
                "updated": (root / "job.json" if (root / "job.json").is_file() else root).stat().st_mtime,
            }
        )
    return out


def result(job_id: str | None) -> dict[str, Any] | None:
    root = job_dir(job_id)
    if root is None or not (root / PACKAGING).is_file():
        return None
    data = _read_json(root / PACKAGING)
    return {
        "job_id": root.name,
        "job_dir": str(root),
        "packaging": data.get("clips") or [],
        "meta": data.get("meta") or {},
    }


def read_log(job_id: str) -> str:
    root = job_dir(job_id)
    try:
        return (root / LOG).read_text(encoding="utf-8") if root else ""
    except OSError:
        return ""


def save_log(job_id: str, text: str) -> None:
    root = job_dir(job_id)
    if root:
        (root / LOG).write_text(text, encoding="utf-8")


def _ranges(clip: dict[str, Any]) -> list[dict[str, float]]:
    segs = clip.get("segments")
    items = segs if isinstance(segs, list) and segs else [clip]
    return [{"start_s": float(s["start_s"]), "end_s": float(s["end_s"])} for s in items]


def compact_clips(clips: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Editor form: a label plus its ranges (one per rak'ah)."""
    return [
        {"surah": c["surah"], "notes": c.get("notes") or "", "segments": _ranges(c)} for c in clips
    ]


def save_request(root: Path, request: dict[str, Any]) -> None:
    _write_json(root / REQUEST, request)


def editable(job_id: str) -> dict[str, Any] | None:
    """What the editor needs to re-cut a job."""
    root = job_dir(job_id)
    if root is None:
        return None
    src = source_video(root)
    if (root / REQUEST).is_file():
        out = _read_json(root / REQUEST)
        out["ends_include_sound"] = False
    else:
        # Older jobs only saved the final cut times, which already run to the next sound.
        pack = _read_json(root / PACKAGING)
        out = {
            "clips": compact_clips(pack.get("clips") or []),
            "meta": pack.get("meta") or {},
            "end_buffer_s": 0,
            "summary": "",
            "ends_include_sound": True,
        }
    out["video_title"] = out.get("video_title") or (src.stem if src else root.name)
    out["has_source"] = src is not None
    return out


def clip(job_id: str, clip_id: str) -> dict[str, Any] | None:
    root = job_dir(job_id)
    clips = _read_json(root / PACKAGING).get("clips") or [] if root else []
    return next((c for c in clips if c.get("id") == clip_id), None)


def update_clip(job_id: str, clip_id: str, **changes: Any) -> bool:
    root = job_dir(job_id)
    if root is None:
        return False
    with _write_lock:
        data = _read_json(root / PACKAGING)
        for item in data.get("clips") or []:
            if item.get("id") == clip_id:
                item.update(changes)
                _write_json(root / PACKAGING, data)
                return True
    return False


def set_text(job_id: str, clip_id: str, title: str, description: str) -> bool:
    """Save an edited title and description, in packaging.json and in the .txt files."""
    title, description = " ".join(title.split()), description.strip()
    if not title:
        raise ValueError("The title is empty")
    if len(title) > 100:
        raise ValueError(f"The title is {len(title)} characters (YouTube allows 100)")
    if len(description) > 5000:
        raise ValueError(f"The description is {len(description)} characters (YouTube allows 5000)")
    if any(c in title + description for c in "<>"):
        raise ValueError("YouTube does not allow < or >")
    item, root = clip(job_id, clip_id), job_dir(job_id)
    if item is None or root is None:
        return False
    for key, text in (("title_file", title), ("description_file", description)):
        if item.get(key):
            (root / "output" / Path(item[key]).name).write_text(text, encoding="utf-8")
    return update_clip(job_id, clip_id, youtube_title=title, title_len=len(title), description=description)


def clean_clips(value: Any) -> list[dict[str, Any]]:
    """Validate clips sent by the editor and return them in the pipeline's raw form."""
    if not isinstance(value, list) or not value:
        raise ValueError("Add at least one clip")
    out = []
    for n, clip in enumerate(value, 1):
        surah = str(clip.get("surah") or "").strip() if isinstance(clip, dict) else ""
        if not surah:
            raise ValueError(f"Clip {n} needs a Surah label")
        try:
            ranges = _ranges(clip)
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Clip {n} has a missing or invalid time") from None
        prev_end = 0.0
        for r in ranges:
            start, end = r["start_s"], r["end_s"]
            if not (math.isfinite(start) and math.isfinite(end)) or start < 0:
                raise ValueError(f"Clip {n} has a missing or invalid time")
            if end <= start:
                raise ValueError(f"Clip {n}: end must be after start ({format_clock(start)})")
            if start < prev_end:
                raise ValueError(f"Clip {n}: rak'ahs overlap at {format_clock(start)}")
            prev_end = end
        raw: dict[str, Any] = {
            "surah": surah,
            "notes": str(clip.get("notes") or ""),
            "start_s": ranges[0]["start_s"],
            "end_s": ranges[-1]["end_s"],
        }
        if len(ranges) > 1:
            raw["segments"] = [
                {**r, "start": format_clock(r["start_s"]), "end": format_clock(r["end_s"])}
                for r in ranges
            ]
        out.append(raw)
    return out
