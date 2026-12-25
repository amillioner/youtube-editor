"""Start the local tools together and open the browser. Double-click start.bat, or:

  python tools/launcher.py [--only quran] [--project videos/video-1] [--no-browser]

Tools that are already running are left alone. Closing the window stops the ones started here.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from suite import health  # noqa: E402
from suite.web import TOOLS, port_open  # noqa: E402

SCRIPTS = {
    "quran": "tools/quran_clips/server.py",
    "factory": "tools/clip_factory/server.py",
    "editor": "tools/editor/server.py",
}


def is_current(port: int) -> bool:
    """False for a copy started before the shared top bar existed, or another program."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/suite", timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


def editor_project() -> str | None:
    """The project worked on last that the Cut Editor can open."""
    ready = [
        p for p in (ROOT / "videos").glob("*")
        if (p / "work/analysis/cuts.json").is_file() and (p / "work/editor/manifest.json").is_file()
    ]
    newest = max(ready, key=lambda p: (p / "work/analysis/cuts.json").stat().st_mtime, default=None)
    return f"videos/{newest.name}" if newest else None


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # old consoles cannot show every character
    ap = argparse.ArgumentParser(description="Start the local tools and open the browser")
    ap.add_argument("--only", choices=list(TOOLS), action="append", help="start just this tool (repeatable)")
    ap.add_argument("--project", help="project for the Cut Editor, e.g. videos/video-1 (default: the latest)")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    wanted = args.only or list(TOOLS)

    print("Checking this computer...")
    checks = health.checks()
    for c in checks:
        print(f"  {'OK ' if c['ok'] else 'NO ' if c['required'] else '-  '} {c['name']}: {c['message']}")
    if any(c["required"] and not c["ok"] for c in checks):
        print("\nffmpeg is needed to cut video. The pages will open, but cutting will fail until it is installed.")

    print("\nStarting...")
    started: dict[str, subprocess.Popen] = {}
    try:
        for tool in wanted:
            name, port = TOOLS[tool]
            if port_open(port):
                old = "" if is_current(port) else " (an older version; close its window and start again to update it)"
                print(f"  {name}: already running{old}")
                continue
            command = [sys.executable, str(ROOT / SCRIPTS[tool])]
            if tool == "editor":
                project = args.project or editor_project()
                if not project:
                    print(f"  {name}: skipped, no project is ready to edit yet (run /clean-cut first)")
                    continue
                command.append(project)
            started[tool] = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL)

        for tool, process in list(started.items()):
            name, port = TOOLS[tool]
            deadline = time.monotonic() + 30
            while not port_open(port) and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            if port_open(port):
                print(f"  {name}: http://localhost:{port}")
            else:
                print(f"  {name}: did not start. The reason is shown above.")
                if process.poll() is None:
                    process.terminate()
                del started[tool]

        up = [t for t in wanted if port_open(TOOLS[t][1])]
        if not up:
            return 1
        if not args.no_browser:
            webbrowser.open(f"http://localhost:{TOOLS[up[0]][1]}")
        if not started:
            return 0
        print("\nKeep this window open while you work. Close it (or press Ctrl+C) to stop the tools.")
        while started:
            for tool, process in list(started.items()):
                if process.poll() is not None:
                    print(f"  {TOOLS[tool][0]} stopped.")
                    del started[tool]
            time.sleep(1)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for process in started.values():
            process.terminate()


if __name__ == "__main__":
    sys.exit(main())
