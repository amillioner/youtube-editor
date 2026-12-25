"""Clip Factory's job queue, and the jobs saved in work/clip-jobs/."""
from __future__ import annotations

import json
import queue
import re
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from suite.web import local_video, write_json

from .common import DEFAULT_ELEVENLABS_VOICE_ID, JOBS_DIR, JobConfig, new_job_id, slugify
from .parse_transcript import parse_caption_text, transcript_timing_summary
from .pipeline import PipelineError, run_pipeline

INFO = "factory.json"
MODES = {"clips", "compilation", "single", "full", "scenes"}
PROFILES = {"source", "horizontal", "shorts"}
CAPTION_SUFFIXES = {".srt", ".vtt", ".txt", ".json"}
# Quran Clips shares the jobs folder but names its folders after the video.
_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}")


def job_dir(job_id: str) -> Path | None:
    root = JOBS_DIR / job_id
    return root if _ID.fullmatch(job_id) and root.is_dir() else None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save_info(root: Path, info: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    write_json(root / INFO, info)


def clips(root: Path) -> list[dict[str, Any]]:
    """Finished videos of a job, with what is known about each one."""
    known = {
        f"{c.get('id', '01')}-{slugify(c.get('title', 'clip'))}": c
        for c in _read_json(root / "clips.json") or [] if isinstance(c, dict)
    }
    out = []
    files = sorted((root / "output").glob("*.mp4"), key=lambda p: (p.stem != "compilation", p.name))
    for f in files:
        c = known.get(f.stem) or {}
        out.append({
            "file": f.name,
            "title": c.get("title") or ("All clips in one video" if f.stem == "compilation" else f.stem),
            **{k: c[k] for k in ("start_s", "end_s", "score", "hook", "reason", "caption") if c.get(k) not in (None, "")},
        })
    return out


def output_file(job_id: str, name: str) -> Path | None:
    root = job_dir(job_id)
    return next((p for p in (root / "output").glob("*.mp4") if p.name == name), None) if root else None


def make_config(fields: dict[str, str]) -> JobConfig:
    """Raises ValueError in plain words."""
    mode, profile = fields.get("mode") or "clips", fields.get("profile") or "source"
    if mode not in MODES or profile not in PROFILES:
        raise ValueError("Unknown mode or shape")
    scenes = mode == "scenes"

    def num(name: str, default: float, label: str) -> float:
        try:
            value = float(fields.get(name) or default)
        except ValueError:
            value = -1.0
        if not 0 <= value < 1e6:
            raise ValueError(f"{label} is not a valid number")
        return value

    def on(name: str, default: str = "false") -> bool:
        return (fields.get(name) or default) == "true"

    config = JobConfig(
        mode=mode,
        profile=profile,
        crop=on("crop") if fields.get("crop") else None,
        burn_captions=on("burn_captions", "true"),
        min_duration_s=num("min_dur", 3 if scenes else 15, "The shortest length"),
        max_duration_s=num("max_dur", 600 if scenes else 60, "The longest length"),
        max_clips=int(num("max_clips", 10, "The number of clips")),
        add_voice=on("add_voice"),
        keep_original_audio=on("keep_audio", "true"),
        voice_id=(fields.get("voice_id") or "").strip() or DEFAULT_ELEVENLABS_VOICE_ID,
        stitch=mode == "compilation",
        scene_gap_threshold_s=num("scene_gap", 10, "Scene gap"),
        scene_visual_threshold=num("scene_visual_threshold", 0.35, "Visual threshold"),
        scene_snap_tolerance_s=num("scene_snap_tolerance", 2, "Snap tolerance"),
        scene_end_pad_s=num("scene_end_pad", 0.75, "End pad"),
        scene_detector=(fields.get("scene_detector") or "content").strip().lower(),
        scene_content_threshold=num("scene_content_threshold", 27, "Content threshold"),
        scene_fade_threshold=num("scene_fade_threshold", 12, "Fade threshold"),
        scene_min_scene_len_frames=int(num("scene_min_scene_len", 15, "Min scene frames")),
    )
    if config.min_duration_s > config.max_duration_s:
        raise ValueError("The shortest length is longer than the longest length")
    return config


def read_captions(fields: dict[str, str]) -> tuple[str, str, dict[str, Any]]:
    """(text, file suffix, parsed transcript)."""
    text = (fields.get("captions_text") or "").lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Paste a transcript or choose a captions file")
    suffix = Path(fields.get("captions_name") or "captions.txt").suffix.lower()
    if suffix not in CAPTION_SUFFIXES:
        raise ValueError("Captions must be SRT, VTT, TXT or JSON")
    return text, suffix, parse_caption_text(text, suffix)


class Jobs:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[str] = queue.Queue()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._started = False

    def add(self, fields: dict[str, str], upload: Path | None = None) -> dict[str, Any]:
        """Queue a job. Everything that can be checked is checked here, before the wait."""
        config = make_config(fields)
        _, _, transcript = read_captions(fields)
        if transcript.get("untimed") and config.mode == "scenes":
            raise ValueError("Splitting by scenes needs captions with times (YouTube transcript, SRT or VTT)")
        video = upload or local_video(fields.get("local_path") or "")
        if video is None:
            raise ValueError("Choose a video first")
        if video.stat().st_size == 0:
            raise ValueError("The video file is empty. Choose it again")
        job_id = new_job_id()
        with self._lock:
            waiting = sum(j["status"] in ("queued", "running") for j in self._jobs.values())
            self._jobs[job_id] = {
                "job_id": job_id, "title": video.stem, "mode": config.mode, "status": "queued", "error": None,
                "log": "", "progress": None, "updated": time.time(), "started": None,
                "work": (fields, config, video, upload),
            }
            if not self._started:
                self._started = True
                threading.Thread(target=self._worker, daemon=True).start()
        self._queue.put(job_id)
        return {"job_id": job_id, "position": waiting + 1}

    def _worker(self) -> None:
        while True:
            job_id = self._queue.get()
            self._update(job_id, status="running", started=time.time())
            self._run(job_id)

    def _update(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            self._jobs[job_id].update(changes)

    def _log(self, job_id: str, text: str) -> None:
        with self._lock:
            self._jobs[job_id]["log"] += text + "\n"

    def _run(self, job_id: str) -> None:
        job = self._jobs[job_id]
        fields, config, video, upload = job["work"]
        root = JOBS_DIR / job_id
        info = {"title": job["title"], "mode": config.mode, "status": "error", "error": "Did not finish"}
        captions = root / "captions-in"
        try:
            _save_info(root, info)  # so a job cut short by a restart is still listed
            text, suffix, transcript = read_captions(fields)
            captions = captions.with_suffix(suffix)
            captions.write_text(text, encoding="utf-8")
            self._log(job_id, f"Video: {video.name}\nCaptions: {transcript_timing_summary(transcript)}\n"
                              f"Mode: {config.mode} | Shape: {config.profile}")
            if transcript.get("untimed") and config.selection_mode() in ("clips", "single"):
                self._log(job_id, "These captions have no times, so only the start of the video is exported.")
            result = run_pipeline(
                video, captions, config, job_id=job_id, progress=lambda state: self._update(job_id, progress=state)
            )
            if not result["outputs"]:
                raise PipelineError("No clips were found. Try a shorter minimum length")
            self._log(job_id, "Done.\n" + "\n".join(f"  {Path(o).name}" for o in result["outputs"]))
            info.update(status="done", error=None)
        except Exception as e:  # noqa: BLE001 - shown on the page
            info["error"] = str(e) or type(e).__name__
            self._log(job_id, info["error"] if isinstance(e, (PipelineError, ValueError)) else traceback.format_exc())
        finally:
            captions.unlink(missing_ok=True)
            if upload is not None:
                shutil.rmtree(upload.parent, ignore_errors=True)
            try:
                (root / "job.log").write_text(job["log"], encoding="utf-8")
                _save_info(root, info)
            except OSError as e:
                self._log(job_id, f"Could not save the job's record: {e}")
            self._update(job_id, status=info["status"], error=info["error"], updated=time.time(), work=None)

    def list(self) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for entry in JOBS_DIR.iterdir() if JOBS_DIR.is_dir() else []:
            root = job_dir(entry.name)
            if root is None:
                continue
            count = len(list((root / "output").glob("*.mp4")))
            info = _read_json(root / INFO) or {
                # Made before the queue existed, or from the command line.
                "title": entry.name, "status": "done" if count else "error", "error": None if count else "Did not finish",
            }
            stamp = root / INFO if (root / INFO).is_file() else root
            found[entry.name] = {"job_id": entry.name, "clip_count": count, "updated": stamp.stat().st_mtime, **info}
        with self._lock:
            waiting = [i for i, j in self._jobs.items() if j["status"] == "queued"]
            for job_id, j in self._jobs.items():
                found[job_id] = {
                    "clip_count": 0, **found.get(job_id, {}),
                    **{k: j[k] for k in ("job_id", "title", "mode", "status", "error", "progress", "updated")},
                    "elapsed_s": round(time.time() - j["started"]) if j["status"] == "running" else None,
                    "position": waiting.index(job_id) + 1 if job_id in waiting else None,
                }
        rank = {"running": 0, "queued": 1}
        return sorted(
            found.values(), key=lambda j: (rank.get(j["status"], 2), j.get("position") or 0, -j["updated"])
        )

    def detail(self, job_id: str) -> dict[str, Any] | None:
        root = job_dir(job_id)
        with self._lock:
            job = self._jobs.get(job_id)
            log = job["log"] if job else None
        if job is None and root is None:
            return None
        if log is None:
            try:
                log = (root / "job.log").read_text(encoding="utf-8")
            except OSError:
                log = ""
        return {"job_id": job_id, "log": log, "clips": clips(root) if root else []}
