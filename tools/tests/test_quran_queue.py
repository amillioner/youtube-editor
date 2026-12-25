"""Run: python -m unittest discover -s tools/tests"""
import http.client
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
with mock.patch.object(sys, "argv", ["server.py"]):
    from quran_clips import history, publish, server, youtube

import yt_upload
from quran_clips import presets


def setUpModule():
    # The user's own settings must not change what these tests see.
    p = mock.patch.object(presets, "PATH", Path("no-such-folder/presets.json"))
    p.start()
    unittest.addModuleCleanup(p.stop)

PARSED = {
    "meta": {"prayer": "Isha", "sheikh": "S", "place": "Makkah", "date": "1"},
    "clips_raw": [{"surah": "X", "start": "0:00", "end": "0:01"}],
    "clips": [],
}


class UploadTempTest(unittest.TestCase):
    def run_job(self, run_quran_job):
        q = server.JobQueue()
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(server, "parse_summary", return_value=PARSED), \
                mock.patch.object(server, "run_quran_job", side_effect=run_quran_job):
            upload = Path(d) / "up-1" / "v.mp4"
            upload.parent.mkdir()
            upload.write_bytes(b"data")
            q._jobs["job"] = {
                "job_id": "job", "status": "running", "log": "", "result": None, "error": None,
                "fields": {"summary": "s"}, "upload": upload,
            }
            q._run_job("job")
            left = upload.parent.exists()
        return q._jobs["job"], left

    def test_removed_after_success(self):
        seen = {}

        def ok(**kw):
            seen["data"] = kw["video_path"].read_bytes()
            return {"job_dir": "x"}

        job, left = self.run_job(ok)
        self.assertEqual((seen["data"], job["status"], left), (b"data", "done", False))

    def test_removed_after_failure(self):
        job, left = self.run_job(server.QuranJobError("boom"))
        self.assertEqual((job["status"], job["error"], left), ("error", "boom", False))


class MultipartTest(unittest.TestCase):
    def parse(self, payload, cut_off=False):
        body = (
            b'--B\r\nContent-Disposition: form-data; name="summary"\r\n\r\nline 1\r\nline 2\r\n'
            b'--B\r\nContent-Disposition: form-data; name="video"; filename="..\\\\..\\\\a b.mp4"\r\n'
            b"Content-Type: video/mp4\r\n\r\n" + payload + b"\r\n--B--\r\n"
        )
        with tempfile.TemporaryDirectory() as d:
            stream = io.BytesIO(body[:-20] if cut_off else body)
            fields, video = server.stream_multipart(stream, len(body), "multipart/form-data; boundary=B", Path(d) / "x")
            return fields, video.name, video.parent == Path(d) / "x", video.read_bytes()

    def test_file_is_exact_and_stays_in_its_folder(self):
        # Larger than one read, with near-boundaries and trailing newlines inside the data.
        payload = b"\r\n--A\r\n-" * 200_000 + b"\r\n\r\n"
        fields, name, inside, data = self.parse(payload)
        self.assertEqual(fields, {"summary": "line 1\r\nline 2"})
        self.assertEqual((name, inside), ("a b.mp4", True))
        self.assertTrue(data == payload)

    def test_cut_off_upload_is_an_error(self):
        with self.assertRaises(ValueError):
            self.parse(b"x" * 100, cut_off=True)


class YouTubeTest(unittest.TestCase):
    def test_only_single_youtube_videos(self):
        for url in ("https://youtu.be/jNQXAC9IVRw?t=3", "https://www.youtube.com/watch?v=jNQXAC9IVRw&list=x",
                    "https://m.youtube.com/live/jNQXAC9IVRw"):
            self.assertEqual(youtube.video_id(url), "jNQXAC9IVRw")
        for url in ("", "--exec=calc", "file:///c:/x", "https://evil.com/watch?v=jNQXAC9IVRw",
                    "https://youtube.com.evil.com/watch?v=jNQXAC9IVRw", "https://youtube.com/playlist?list=x"):
            with self.assertRaises(youtube.YouTubeError, msg=url):
                youtube.video_id(url)

    def test_summary_prefers_ranges_then_chapters(self):
        desc = "* A (0:10 - 1:20)\n* B (2:00 - 3:00)"
        chapters = [{"title": "C", "start_time": 0, "end_time": 65}]
        self.assertEqual(youtube.summary_from({"description": desc, "chapters": chapters}), desc)
        self.assertEqual(youtube.summary_from({"description": "at 1:00", "chapters": chapters}), "* C (0:00 - 1:05)")

    def test_download_is_cached_only_when_complete(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(youtube, "CACHE_DIR", Path(d)):
            fake = [sys.executable, "-c", "import pathlib,sys;print('PCT  50.0%');"
                    "pathlib.Path(sys.argv[sys.argv.index('-o')+1].replace('%(ext)s','mp4')).write_bytes(b'v')"]
            url = "https://youtu.be/jNQXAC9IVRw"
            with mock.patch.object(youtube, "_BASE", fake):
                self.assertEqual(youtube.Downloads().wait(url).read_bytes(), b"v")
            (Path(d) / "jNQXAC9IVRw.mp4").unlink()
            with mock.patch.object(youtube, "_BASE", [sys.executable, "-c", "print('ERROR: gone');raise SystemExit(1)"]):
                with self.assertRaisesRegex(youtube.YouTubeError, "ERROR: gone"):
                    youtube.Downloads().wait(url)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.jobs = Path(tmp.name)
        patch = mock.patch.object(history, "JOBS_DIR", self.jobs)
        patch.start()
        self.addCleanup(patch.stop)
        self.root = self.jobs / "4th Apr 'Isha"
        for d in ("input", "output"):
            (self.root / d).mkdir(parents=True)
        (self.root / "input" / "v.mp4").write_bytes(bytes(range(100)))
        (self.root / "output" / "a.mp4").write_bytes(b"clip")
        self.pack = {"meta": {"prayer": "Isha"}, "clips": [{
            "id": "01", "surah": "X", "video": "a.mp4", "start_s": 1, "end_s": 9,
            "segments": [{"start_s": 1, "end_s": 3}, {"start_s": 5, "end_s": 9}]}]}
        (self.root / "packaging.json").write_text(json.dumps(self.pack), encoding="utf-8")
        (self.jobs / "_upload_tmp").mkdir()
        (self.jobs / "clip-factory-job").mkdir()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_port

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Content-Type": "application/json", **(headers or {})}
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    JOB = "/4th%20Apr%20'Isha"

    def test_lists_only_quran_jobs(self):
        jobs = json.loads(self.req("GET", "/api/jobs")[1])["jobs"]
        self.assertEqual([(j["job_id"], j["status"], j["has_source"]) for j in jobs], [("4th Apr 'Isha", "done", True)])

    def test_old_job_recut_does_not_snap_again(self):
        edit = json.loads(self.req("GET", "/api/jobs" + self.JOB)[1])["edit"]
        self.assertEqual(edit["end_buffer_s"], 0)
        self.assertEqual(edit["clips"][0]["segments"], self.pack["clips"][0]["segments"])

    def test_ranges(self):
        url = f"/api/media{self.JOB}/source"
        r, data = self.req("GET", url)
        self.assertEqual((r.status, len(data)), (200, 100))
        r, data = self.req("GET", url, headers={"Range": "bytes=10-19"})
        self.assertEqual((r.status, data), (206, bytes(range(10, 20))))
        self.assertEqual(r.getheader("Content-Range"), "bytes 10-19/100")
        self.assertEqual(self.req("GET", url, headers={"Range": "bytes=-5"})[1], bytes(range(95, 100)))
        self.assertEqual(self.req("GET", url, headers={"Range": "bytes=100-"})[0].status, 416)

    def test_media_cannot_leave_the_jobs_folder(self):
        for name in ("..", "%2e%2e", "..%5C..", "_upload_tmp", "C%3A"):
            self.assertEqual(self.req("GET", f"/api/media/{name}/source")[0].status, 404, name)

    def test_other_websites_are_refused(self):
        for headers in ({"Origin": "https://evil.com"}, {"Host": "evil.com"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.req("GET", "/api/folder", headers=headers)[0].status, 403, headers)
            self.assertEqual(
                self.req("POST", f"/api/jobs{self.JOB}/upload", {"clip_id": "01"}, headers)[0].status, 403, headers)
        origin = {"Origin": f"http://localhost:{self.port}"}
        self.assertEqual(self.req("GET", "/api/jobs", headers=origin)[0].status, 200)

    def test_folder_lists_videos_and_only_serves_videos(self):
        (self.root / "input" / "notes.txt").write_text("secret")
        folder = quote(str(self.root / "input"))
        data = json.loads(self.req("GET", f"/api/folder?path={folder}")[1])
        self.assertEqual([f["name"] for f in data["files"]], ["v.mp4"])
        media = "/api/local-media?path=" + folder
        self.assertEqual(self.req("GET", media + quote("/v.mp4"))[0].status, 200)
        self.assertEqual(self.req("GET", media + quote("/notes.txt"))[0].status, 404)

    def test_edited_text_is_saved_and_checked(self):
        url = f"/api/jobs{self.JOB}/text"
        ok = {"clip_id": "01", "title": "A | B", "description": "d"}
        self.assertEqual(self.req("POST", url, ok)[0].status, 200)
        self.assertEqual(history.clip("4th Apr 'Isha", "01")["youtube_title"], "A | B")
        for bad in ({"title": ""}, {"title": "x" * 101}, {"title": "a<b"}, {"description": "x" * 5001}):
            self.assertEqual(self.req("POST", url, {**ok, **bad})[0].status, 400, bad)

    def test_draft_upload(self):
        history.update_clip("4th Apr 'Isha", "01", youtube_title="T", description="D")
        url, body = f"/api/jobs{self.JOB}/upload", {"clip_id": "01"}
        r, data = self.req("POST", url, body)
        self.assertEqual(r.status, 409, "not signed in")

        ready = mock.patch.object(publish, "account_state", return_value={"ready": True, "message": ""})
        creds = mock.patch.object(yt_upload, "load_creds", return_value=object())
        done = threading.Event()

        def fake_upload(plan, *, creds, on_progress):
            on_progress(50)
            done.plan = plan
            return "vid12345678"

        with ready, creds, mock.patch.object(yt_upload, "do_upload", side_effect=fake_upload) as up:
            self.assertEqual(self.req("POST", url, body)[0].status, 200)
            for _ in range(100):
                if (history.clip("4th Apr 'Isha", "01") or {}).get("youtube_id"):
                    break
                time.sleep(0.02)
            clip = history.clip("4th Apr 'Isha", "01")
            self.assertEqual((clip["youtube_id"], clip["uploaded"]), ("vid12345678", True))
            self.assertEqual((done.plan["privacy"], done.plan["title"]), ("private", "T"))
            self.assertEqual(self.req("POST", url, body)[0].status, 409, "never upload twice")
            self.assertEqual(up.call_count, 1)

    def test_uploaded_flag_is_saved(self):
        r, _ = self.req("POST", f"/api/jobs{self.JOB}/uploaded", {"clip_id": "01", "uploaded": True})
        self.assertEqual(r.status, 200)
        self.assertEqual(history.list_jobs()[0]["uploaded_count"], 1)

    def test_recut_passes_times_and_zero_buffer(self):
        with mock.patch.object(server.job_queue, "enqueue", return_value={}) as enqueue:
            r, _ = self.req("POST", f"/api/jobs{self.JOB}/recut", {
                "clips": self.pack["clips"], "video_title": "v", "end_buffer_s": 0})
        self.assertEqual(r.status, 200)
        fields = enqueue.call_args.args[1]
        self.assertEqual(fields["source_job"], "4th Apr 'Isha")
        self.assertEqual(server.parse_end_buffer_s(fields["end_buffer_s"]), 0)

    def test_bad_clips_rejected(self):
        def clip(*ranges):
            return [{"surah": "X", "segments": [{"start_s": a, "end_s": b} for a, b in ranges]}]

        for bad in ([], clip((5, 5)), clip((1, 6), (5, 9)), clip((None, 9)), clip((float("nan"), 9)), [{"surah": ""}]):
            with self.assertRaises(ValueError, msg=bad):
                history.clean_clips(bad)
        self.assertNotIn("segments", history.clean_clips(clip((1, 2.5)))[0])


class TitleTest(unittest.TestCase):
    def errs(self, title):
        return [e for e in yt_upload.validate({"title": title}) if "title" in e]

    def test_pipe_allowed_angle_brackets_rejected(self):
        self.assertEqual(self.errs("Surah X | Sheikh Y"), [])
        self.assertTrue(self.errs("a < b"))
        self.assertTrue(self.errs("a > b"))


if __name__ == "__main__":
    unittest.main()
