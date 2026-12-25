"""HTTP basics for the local tools. Stdlib only."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import socket
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import health

ROOT = Path(__file__).resolve().parent.parent.parent
VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}

# Moves all three tools together, e.g. to try a second copy next to a running one.
PORT_OFFSET = int(os.environ.get("YT_TOOLS_PORT_OFFSET") or 0)
TOOLS = {
    "quran": ("Quran Clips", 8767 + PORT_OFFSET),
    "factory": ("Clip Factory", 8766 + PORT_OFFSET),
    "editor": ("Cut Editor", 8765 + PORT_OFFSET),
}


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def safe_filename(title: str, max_len: int = 120, fallback: str = "video") -> str:
    s = re.sub(r'[<>:"/\\|?*]+', "", title)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return (s[:max_len] or fallback).rstrip()


def write_json(path: Path, data: object) -> None:
    """Replace the file in one step, so nobody ever reads half of it."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: someone is reading it right now
            if attempt == 19:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def link_or_copy(src: Path, dest: Path) -> None:
    """Hardlink (instant, no extra space); copy when the two are on different drives."""
    dest.unlink(missing_ok=True)
    try:
        dest.hardlink_to(src.resolve())
    except OSError:
        shutil.copy2(src, dest)


def local_video(path: str) -> Path | None:
    """A video file on this computer that the user picked, or None."""
    p = Path(path)
    return p if p.is_absolute() and p.suffix.lower() in VIDEO_SUFFIXES and p.is_file() else None


def list_folder(path: str) -> dict:
    if path.strip():
        folder = Path(path.strip().strip('"')).expanduser()
    else:
        folder = next((d for d in (Path.home() / "Videos", ROOT / "videos") if d.is_dir()), Path.home())
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(f"Folder not found: {folder}")
    dirs, files = [], []
    for entry in os.scandir(folder):
        try:
            if entry.name.startswith((".", "$")):
                continue
            if entry.is_dir():
                dirs.append({"name": entry.name, "path": entry.path})
            elif Path(entry.name).suffix.lower() in VIDEO_SUFFIXES:
                st = entry.stat()
                files.append({"name": entry.name, "path": entry.path, "size": st.st_size, "modified": st.st_mtime})
        except OSError:
            continue  # unreadable entry
    return {
        "path": str(folder),
        "parent": str(folder.parent) if folder.parent != folder else None,
        "dirs": sorted(dirs, key=lambda d: d["name"].lower()),
        "files": sorted(files, key=lambda f: -f["modified"]),
    }


def open_folder(folder: Path) -> None:
    try:
        os.startfile(str(folder.resolve()))  # type: ignore[attr-defined]
    except AttributeError:
        import subprocess

        subprocess.Popen(["xdg-open", str(folder.resolve())])


def new_upload_dir(root: Path) -> Path:
    return root / f"up-{uuid.uuid4().hex}"


def remove_stale_uploads(root: Path) -> None:
    """Uploads left by a server that was stopped with jobs waiting. Only folders named by us."""
    for d in root.glob("up-*"):
        if time.time() - d.stat().st_mtime > 24 * 3600:
            shutil.rmtree(d, ignore_errors=True)


def stream_multipart(rfile, length: int, content_type: str, dest: Path) -> tuple[dict[str, str], Path | None]:
    """Read a form from the socket. A file goes straight to disk in dest, never into memory."""
    m = re.search(r"boundary=(.+)", content_type)
    if not m:
        raise ValueError("missing multipart boundary")
    delim = b"\r\n--" + m.group(1).strip().strip('"').encode("utf-8")
    buf, left = b"\r\n", length
    fields: dict[str, str] = {}
    video: Path | None = None

    def fill() -> None:
        nonlocal buf, left
        chunk = rfile.read(min(left, 1024 * 1024))
        if not chunk:
            raise ValueError("The upload was cut off")
        left -= len(chunk)
        buf += chunk

    def take_until(mark: bytes, sink) -> None:
        nonlocal buf
        while (at := buf.find(mark)) < 0:
            keep = len(mark) - 1
            sink(buf[:-keep])
            buf = buf[-keep:]
            fill()
        sink(buf[:at])
        buf = buf[at + len(mark):]

    take_until(delim, lambda _: None)
    while True:
        while len(buf) < 2:
            fill()
        if buf[:2] == b"--":
            return fields, video
        head: list[bytes] = []
        take_until(b"\r\n\r\n", head.append)
        headers = b"".join(head).decode("utf-8", errors="replace")
        name_m = re.search(r'[; ]name="([^"]+)"', headers)
        file_m = re.search(r'filename="([^"]*)"', headers)
        if file_m and file_m.group(1) and video is None:
            given = Path(file_m.group(1).replace("\\", "/"))
            dest.mkdir(parents=True, exist_ok=True)
            video = dest / (safe_filename(given.stem) + (given.suffix or ".mp4"))
            with video.open("wb") as f:
                take_until(delim, f.write)
        else:
            value: list[bytes] = []
            take_until(delim, value.append)
            if name_m and not file_m:
                fields[name_m.group(1)] = b"".join(value).decode("utf-8")



class LocalHandler(BaseHTTPRequestHandler):
    """Base for the tools: JSON, pages, seekable video, and a check that keeps other websites out."""

    tool = ""  # key in TOOLS

    def log_message(self, *args):  # quiet
        pass

    def send_json(self, obj, code=200):
        self.send_body(json.dumps(obj).encode("utf-8"), "application/json", code)

    def send_body(self, body: bytes, ctype: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _from_this_page(self) -> bool:
        """Refuse other websites: this server can read local videos and post to YouTube."""
        def local(host: str | None) -> bool:
            return host in ("localhost", "127.0.0.1", "::1")

        origin = self.headers.get("Origin")
        return (
            local(urlparse(f"//{self.headers.get('Host') or ''}").hostname)
            and (origin is None or local(urlparse(origin).hostname))
            and self.headers.get("Sec-Fetch-Site") != "cross-site"
        )

    def _query(self, name: str) -> str:
        return (parse_qs(urlparse(self.path).query).get(name) or [""])[0]

    def send_page(self, page: Path) -> None:
        self.send_body(page.read_bytes(), "text/html; charset=utf-8")

    def send_download(self, path: Path) -> None:
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(path.name)}")
        self.end_headers()
        with path.open("rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def send_shared(self, path: str) -> bool:
        """Answer the requests every tool has in common. False when it is not one of them."""
        if path in ("/suite/nav.js", "/suite/folder.js"):
            self.send_body((Path(__file__).parent / Path(path).name).read_bytes(), "text/javascript; charset=utf-8")
        elif path == "/api/suite":
            self.send_json({
                "self": self.tool,
                "tools": [
                    {"id": k, "name": name, "port": port, "running": k == self.tool or port_open(port)}
                    for k, (name, port) in TOOLS.items()
                ],
            })
        elif path == "/api/health":
            self.send_json({"checks": health.checks(fresh=self._query("fresh") == "1")})
        elif path == "/api/folder":
            try:
                self.send_json(list_folder(self._query("path")))
            except (ValueError, OSError) as e:
                self.send_json({"error": str(e)}, 400)
        else:
            return False
        return True

    def send_media(self, path: Path) -> None:
        """Stream a video, honouring a single Range so the browser can seek."""
        size = path.stat().st_size
        start, end, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", (self.headers.get("Range") or "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            if start >= size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        left = end - start + 1
        try:
            with path.open("rb") as f:
                f.seek(start)
                while left > 0:
                    chunk = f.read(min(left, 256 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except ConnectionError:
            pass  # the browser stops reading whenever the user seeks

def serve(handler: type[LocalHandler], port: int) -> None:
    try:
        ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()
    except KeyboardInterrupt:
        pass
