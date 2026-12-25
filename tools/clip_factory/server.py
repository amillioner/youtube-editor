"""Clip Factory local web UI. Stdlib only.

Usage: python tools/clip_factory/server.py [port]
Open http://localhost:8766
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent.parent
UI_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))

from clip_factory import jobs  # noqa: E402
from clip_factory.detect_scenes import preview_scenes_from_transcript  # noqa: E402
from clip_factory.export_clips import probe_duration  # noqa: E402
from clip_factory.parse_transcript import transcript_timing_summary  # noqa: E402
from suite.web import (  # noqa: E402
    TOOLS,
    LocalHandler,
    local_video,
    new_upload_dir,
    open_folder,
    remove_stale_uploads,
    serve,
    stream_multipart,
)

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else TOOLS["factory"][1]
UPLOADS = jobs.JOBS_DIR / "_factory_upload_tmp"
queue = jobs.Jobs()


def preview_scenes(fields: dict[str, str], video: Path | None) -> dict:
    config = jobs.make_config({**fields, "mode": "scenes"})
    _, _, transcript = jobs.read_captions(fields)
    result = preview_scenes_from_transcript(
        transcript,
        gap_threshold_s=config.scene_gap_threshold_s,
        min_duration_s=config.min_duration_s,
        video_duration_s=probe_duration(video) if video else None,
        video_path=video,
        snap_tolerance_s=config.scene_snap_tolerance_s,
        end_pad_s=config.scene_end_pad_s,
        detector=config.scene_detector,
        content_threshold=config.scene_content_threshold,
        fade_threshold=config.scene_fade_threshold,
        min_scene_len_frames=config.scene_min_scene_len_frames,
        ffmpeg_threshold=config.scene_visual_threshold,
        skip_visual=video is None,
    )
    result["timing"] = transcript_timing_summary(transcript)
    return result


class Handler(LocalHandler):
    tool = "factory"

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/api/") and not self._from_this_page():
            self.send_json({"error": "forbidden"}, 403)
        elif path in ("/", "/index.html"):
            self.send_page(UI_DIR / "index.html")
        elif self.send_shared(path):
            pass
        elif path == "/api/jobs":
            self.send_json({"jobs": queue.list()})
        else:
            # /api/jobs/<job>  ·  /api/media/<job>/<file>  ·  /api/download/<job>/<file>
            parts = [unquote(p) for p in path.split("/")[2:]]
            if len(parts) == 2 and parts[0] == "jobs":
                detail = queue.detail(parts[1])
                self.send_json(detail or {"error": "job not found"}, 200 if detail else 404)
                return
            video = jobs.output_file(*parts[1:]) if len(parts) == 3 and parts[0] in ("media", "download") else None
            if video is None:
                self.send_json({"error": "not found"}, 404)
            elif parts[0] == "media":
                self.send_media(video)
            else:
                self.send_download(video)

    def do_POST(self):
        if not self._from_this_page():
            self.close_connection = True
            self.send_json({"error": "forbidden"}, 403)
            return
        parts = [unquote(p) for p in self.path.split("/")[2:]]
        length = int(self.headers.get("Content-Length", 0))
        ctype = self.headers.get("Content-Type", "")
        temp = new_upload_dir(UPLOADS)
        keep = False  # a queued job deletes its upload itself
        try:
            if "multipart/form-data" in ctype:
                fields, upload = stream_multipart(self.rfile, length, ctype, temp)
            else:
                data = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError("expected an object")
                fields, upload = {k: str(v) for k, v in data.items()}, None
            if self.path == "/api/process":
                self.send_json(queue.add(fields, upload))
                keep = True
            elif self.path == "/api/preview-captions":
                _, _, t = jobs.read_captions(fields)
                self.send_json({"timing": transcript_timing_summary(t), "untimed": bool(t.get("untimed"))})
            elif self.path == "/api/preview-scenes":
                self.send_json(preview_scenes(fields, upload or local_video(fields.get("local_path") or "")))
            elif len(parts) == 3 and parts[0] == "jobs" and parts[2] == "open":
                root = jobs.job_dir(parts[1])
                if root is None or not (root / "output").is_dir():
                    self.send_json({"error": "This job has no output folder yet"}, 404)
                else:
                    open_folder(root / "output")
                    self.send_json({"ok": True})
            else:
                self.send_json({"error": "not found"}, 404)
        except (ValueError, OSError, RuntimeError) as e:
            self.send_json({"error": str(e)}, 400)
        finally:
            if not keep:
                shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    remove_stale_uploads(UPLOADS)
    print(f"Clip Factory  ->  http://localhost:{PORT}")
    serve(Handler, PORT)
