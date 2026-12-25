"""FFmpeg export: cut clips, optional crop/scale, burn captions."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from .common import JobConfig, JobPaths, slugify
from .parse_transcript import lines_in_range, load_transcript


def probe_duration(path: Path) -> float:
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(r.stdout.strip())


def probe_video_size(path: Path) -> tuple[int, int]:
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(r.stdout)
    st = data["streams"][0]
    return int(st["width"]), int(st["height"])


def probe_audio_and_rate(path: Path) -> tuple[bool, str]:
    """(has an audio track, video frame rate as a fraction)."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,avg_frame_rate", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(r.stdout)["streams"]
    rate = next((s["avg_frame_rate"] for s in streams if s["codec_type"] == "video"), "")
    return any(s["codec_type"] == "audio" for s in streams), rate if rate and not rate.startswith("0/") else "30"


def _fades(dur: float, fade_s: float, *, fade_in: bool = True, fade_out: bool = True) -> list[str]:
    f = min(fade_s, dur / 4)
    if f <= 0:
        return []
    out = [f"afade=t=in:d={f:.3f}"] if fade_in else []
    return out + ([f"afade=t=out:st={dur - f:.3f}:d={f:.3f}"] if fade_out else [])


def export_mp3(video: Path, out: Path) -> None:
    r = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(video),
         "-vn", "-c:a", "libmp3lame", "-b:a", "320k", str(out)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"MP3 export failed: {r.stderr.strip()[-300:]}")


def _ffmpeg_escape_sub_path(path: Path) -> str:
    """Escape path for ffmpeg subtitles filter on Windows."""
    s = str(path.resolve()).replace("\\", "/")
    s = s.replace(":", "\\:")
    return s


_NVENC_AVAILABLE: bool | None = None


def _probe_nvenc() -> bool:
    global _NVENC_AVAILABLE
    if _NVENC_AVAILABLE is not None:
        return _NVENC_AVAILABLE
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
    )
    _NVENC_AVAILABLE = r.returncode == 0 and "h264_nvenc" in (r.stdout or "")
    return _NVENC_AVAILABLE


def _video_encode_args(config: JobConfig, *, use_nvenc: bool | None = None) -> list[str]:
    if config.highest_quality():
        if use_nvenc is False or (use_nvenc is None and not _probe_nvenc()):
            return ["-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p"]
        return [
            "-c:v",
            "h264_nvenc",
            "-preset",
            "p4",
            "-tune",
            "hq",
            "-rc",
            "vbr",
            "-cq",
            "17",
            "-b:v",
            "0",
            "-profile:v",
            "high",
            "-pix_fmt",
            "yuv420p",
        ]
    return ["-c:v", "libx264", "-crf", "20", "-preset", "medium", "-pix_fmt", "yuv420p"]


# Called with (seconds encoded so far, "nvenc" | "cpu")
ProgressFn = Callable[[float, str], None]


def _exec_ffmpeg(cmd: list[str], on_progress: ProgressFn | None) -> subprocess.CompletedProcess:
    if on_progress is None:
        return subprocess.run(cmd, capture_output=True, text=True)
    encoder = "nvenc" if "h264_nvenc" in cmd else "cpu"
    on_progress(0.0, encoder)
    full = [cmd[0], "-progress", "pipe:1", "-nostats", *cmd[1:]]
    # stderr goes to a file: an unread pipe could fill up and block ffmpeg.
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as err:
        with subprocess.Popen(full, stdout=subprocess.PIPE, stderr=err, text=True) as p:
            for line in p.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.lstrip("-").isdigit():
                    on_progress(max(0, int(value)) / 1e6, encoder)
        err.seek(0)
        return subprocess.CompletedProcess(full, p.returncode, "", err.read())


def _run_ffmpeg(
    cmd: list[str], *, title: str, config: JobConfig, on_progress: ProgressFn | None = None
) -> None:
    """Run ffmpeg; on NVENC failure retry once with libx264."""
    r = _exec_ffmpeg(cmd, on_progress)
    if r.returncode == 0:
        return
    if config.highest_quality() and _probe_nvenc() and "h264_nvenc" in " ".join(cmd):
        fallback = []
        i = 0
        while i < len(cmd):
            if cmd[i] == "-c:v" and i + 1 < len(cmd) and cmd[i + 1] == "h264_nvenc":
                fallback.extend(_video_encode_args(config, use_nvenc=False))
                i += 2
                while i < len(cmd) and cmd[i].startswith("-"):
                    if cmd[i] in {"-preset", "-tune", "-rc", "-cq", "-b:v", "-profile:v"}:
                        i += 2
                        continue
                    break
                continue
            fallback.append(cmd[i])
            i += 1
        r2 = _exec_ffmpeg(fallback, on_progress)
        if r2.returncode == 0:
            return
        sys.stderr.write(r.stdout + r.stderr + r2.stdout + r2.stderr)
        raise RuntimeError(f"ffmpeg export failed for {title}")
    sys.stderr.write(r.stdout + r.stderr)
    raise RuntimeError(f"ffmpeg export failed for {title}")


def _audio_encode_args(config: JobConfig, *, after_filter: bool = False) -> list[str]:
    if not config.keep_original_audio or config.add_voice:
        return ["-an"]
    if config.highest_quality() and not after_filter:
        return ["-c:a", "copy"]
    if config.highest_quality():
        return ["-c:a", "aac", "-b:a", "320k"]
    return ["-c:a", "aac", "-b:a", "192k"]


def _video_filter(config: JobConfig, width: int, height: int) -> str | None:
    if not config.crop_enabled() and config.profile == "source":
        if config.highest_quality():
            return None
        if width <= 1920 and height <= 1920:
            return None
        return "scale='min(1920,iw)':-2"

    if config.profile == "horizontal":
        return (
            "scale=1920:1080:force_original_aspect_ratio=decrease,"
            "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=yuv420p"
        )

    if config.profile == "shorts":
        # Center crop to 9:16 then scale to 1080x1920
        return (
            "scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,format=yuv420p"
        )

    # source with crop flag on — pad to 16:9 without aggressive crop
    if config.crop_enabled():
        return (
            "scale=1920:1080:force_original_aspect_ratio=decrease,"
            "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=yuv420p"
        )
    return None


def write_clip_srt(lines: list[dict], dest: Path) -> None:
    def fmt_ms(ms: int) -> str:
        h = ms // 3_600_000
        m = (ms % 3_600_000) // 60_000
        s = (ms % 60_000) // 1000
        frac = ms % 1000
        return f"{h:02d}:{m:02d}:{s:02d},{frac:03d}"

    parts = []
    for i, ln in enumerate(lines, 1):
        parts.append(str(i))
        parts.append(f"{fmt_ms(int(ln['start_ms']))} --> {fmt_ms(int(ln['end_ms']))}")
        parts.append(ln["text"])
        parts.append("")
    dest.write_text("\n".join(parts), encoding="utf-8")


def export_clip(
    video: Path,
    out: Path,
    start_s: float,
    end_s: float,
    config: JobConfig,
    transcript: dict | None,
    *,
    title: str = "clip",
    fade_s: float = 0.0,
    on_progress: ProgressFn | None = None,
) -> None:
    dur = max(0.1, end_s - start_s)
    vw, vh = probe_video_size(video)
    vf = _video_filter(config, vw, vh)
    work = out.parent / "_tmp"
    work.mkdir(exist_ok=True)
    sub_path = work / f"{out.stem}.srt"

    filters: list[str] = []
    if vf:
        filters.append(vf)
    if config.burn_captions and transcript:
        clip_lines = lines_in_range(transcript, start_s, end_s)
        if clip_lines:
            write_clip_srt(clip_lines, sub_path)
            sub_esc = _ffmpeg_escape_sub_path(sub_path)
            filters.append(f"subtitles='{sub_esc}'")

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start_s:.3f}",
        "-t",
        f"{dur:.3f}",
        "-i",
        str(video),
    ]
    if config.keep_original_audio and not config.add_voice:
        cmd.extend(["-map", "0:v:0", "-map", "0:a:0?"])
    else:
        cmd.extend(["-map", "0:v:0"])

    if filters:
        cmd.extend(["-vf", ",".join(filters)])
        cmd.extend(_video_encode_args(config))
    elif config.highest_quality():
        cmd.extend(_video_encode_args(config))
    else:
        cmd.extend(["-c:v", "copy"])

    if config.keep_original_audio and not config.add_voice:
        fades = _fades(dur, fade_s) if fade_s > 0 and probe_audio_and_rate(video)[0] else []
        if fades:
            cmd.extend(["-af", ",".join(fades)])
        cmd.extend(_audio_encode_args(config, after_filter=bool(filters or fades)))
    elif not config.add_voice:
        cmd.extend(["-an"])
    cmd.extend(["-movflags", "+faststart", str(out)])

    _run_ffmpeg(cmd, title=title, config=config, on_progress=on_progress)


def export_all(
    job: JobPaths, config: JobConfig, *, on_progress: Callable[[int, float], None] | None = None
) -> list[Path]:
    clips = json.loads(job.clips_path.read_text(encoding="utf-8"))
    transcript = load_transcript(job.transcript_path) if job.transcript_path.exists() else None
    outputs: list[Path] = []
    for i, clip in enumerate(clips):
        cid = clip.get("id", "01")
        title = clip.get("title", "clip")
        fname = f"{cid}-{slugify(title)}.mp4"
        out = job.output_dir / fname
        export_clip(
            job.video,
            out,
            float(clip["start_s"]),
            float(clip["end_s"]),
            config,
            transcript,
            title=title,
            on_progress=(lambda s, _, i=i: on_progress(i, s)) if on_progress else None,
        )
        outputs.append(out)
    return outputs


CROSSFADE_S = 0.4


def export_stitched_segments(
    video: Path,
    out: Path,
    segments: list[tuple[float, float]],
    config: JobConfig,
    *,
    title: str = "clip",
    fade_s: float = 0.0,
    join: str = "cut",
    on_progress: ProgressFn | None = None,
) -> None:
    """Cut multiple ranges from one source and encode once (frame-accurate, no double encode).

    fade_s: audio fade at the very start and end. join: cut | fade | crossfade between ranges.
    """
    if not segments:
        raise RuntimeError("No segments to export")
    if len(segments) == 1:
        start_s, end_s = segments[0]
        export_clip(video, out, start_s, end_s, config, None, title=title, fade_s=fade_s, on_progress=on_progress)
        return

    has_audio, rate = probe_audio_and_rate(video)
    has_audio = has_audio and config.keep_original_audio
    durs = [max(0.1, end_s - start_s) for start_s, end_s in segments]
    n = len(segments)
    cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for (start_s, _), dur in zip(segments, durs):
        cmd.extend(["-ss", f"{start_s:.3f}", "-t", f"{dur:.3f}", "-i", str(video)])

    graph: list[str] = []
    total = sum(durs)
    if join == "crossfade":
        # Picture and sound overlap by the same amount, so they stay in sync.
        d = min(CROSSFADE_S, min(durs) / 3)
        total -= d * (n - 1)
        for i in range(n):
            graph.append(f"[{i}:v]setpts=PTS-STARTPTS,fps={rate},format=yuv420p,settb=AVTB[v{i}]")
        offset, v_prev, a_prev = 0.0, "v0", "0:a"
        for i in range(1, n):
            offset += durs[i - 1] - d
            graph.append(f"[{v_prev}][v{i}]xfade=transition=fade:duration={d:.3f}:offset={offset:.3f}[vx{i}]")
            v_prev = f"vx{i}"
            if has_audio:
                graph.append(f"[{a_prev}][{i}:a]acrossfade=d={d:.3f}:c1=qsin:c2=qsin[ax{i}]")
                a_prev = f"ax{i}"
        v_label, a_label = v_prev, a_prev
    else:
        inputs = ""
        for i, dur in enumerate(durs):
            a_in = f"{i}:a"
            fades = _fades(dur, 0.3, fade_in=i > 0, fade_out=i < n - 1) if join == "fade" else []
            if has_audio and fades:
                graph.append(f"[{a_in}]{','.join(fades)}[a{i}]")
                a_in = f"a{i}"
            inputs += f"[{i}:v][{a_in}]" if has_audio else f"[{i}:v]"
        graph.append(f"{inputs}concat=n={n}:v=1:a={int(has_audio)}[vj]" + ("[aj]" if has_audio else ""))
        v_label, a_label = "vj", "aj"

    vf = _video_filter(config, *probe_video_size(video))
    if vf:
        graph.append(f"[{v_label}]{vf}[vf]")
        v_label = "vf"
    edge = _fades(total, fade_s) if has_audio else []
    if edge:
        graph.append(f"[{a_label}]{','.join(edge)}[ae]")
        a_label = "ae"

    cmd.extend(["-filter_complex", ";".join(graph), "-map", f"[{v_label}]"])
    if has_audio:
        cmd.extend(["-map", f"[{a_label}]"])
    cmd.extend(_video_encode_args(config))
    cmd.extend(_audio_encode_args(config, after_filter=True) if has_audio else ["-an"])
    cmd.extend(["-movflags", "+faststart", str(out)])
    _run_ffmpeg(cmd, title=title, config=config, on_progress=on_progress)


def concat_clips(clip_paths: list[Path], out: Path, config: JobConfig | None = None) -> Path:
    """Stitch exported clips into one MP4 via ffmpeg concat demuxer."""
    if not clip_paths:
        raise RuntimeError("No clips to concatenate")
    if len(clip_paths) == 1:
        # Single clip — copy/rename as compilation
        out.write_bytes(clip_paths[0].read_bytes())
        return out

    work = out.parent / "_tmp"
    work.mkdir(exist_ok=True)
    list_path = work / "concat_list.txt"
    # ffmpeg concat demuxer needs forward-slash paths; escape single quotes
    lines = []
    for p in clip_paths:
        escaped = str(p.resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cfg = config or JobConfig()
    # Re-encode for safety (filters/burns may leave incompatible streams)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_path),
        *_video_encode_args(cfg),
        *_audio_encode_args(cfg, after_filter=True),
        "-movflags",
        "+faststart",
        str(out),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        # Retry without audio if some segments are silent/audio-less
        cmd_no_a = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
            *_video_encode_args(cfg),
            "-an",
            "-movflags",
            "+faststart",
            str(out),
        ]
        r2 = subprocess.run(cmd_no_a, capture_output=True, text=True)
        if r2.returncode != 0:
            sys.stderr.write(r.stdout + r.stderr + r2.stdout + r2.stderr)
            raise RuntimeError("ffmpeg concat failed for compilation")
    return out


def stitch_outputs(clip_paths: list[Path], job: JobPaths) -> Path:
    out = job.output_dir / "compilation.mp4"
    return concat_clips(clip_paths, out)
