"""Run: python -m unittest discover -s tools/tests"""
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
with mock.patch.object(sys, "argv", ["server.py"]):
    from quran_clips import history, server

import yt_upload

PARSED = {
    "meta": {"prayer": "Isha", "sheikh": "S", "place": "Makkah", "date": "1"},
    "clips_raw": [{"surah": "X", "start": "0:00", "end": "0:01"}],
    "clips": [],
}


class UploadTempTest(unittest.TestCase):
    def run_job(self, run_quran_job):
        q = server.JobQueue()
        q._jobs["job"] = {
            "job_id": "job", "status": "running", "log": "", "result": None, "error": None,
            "fields": {"summary": "s"}, "files": {"video": ("v.mp4", b"data")},
        }
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(server, "ROOT", Path(d)), \
                mock.patch.object(server, "parse_summary", return_value=PARSED), \
                mock.patch.object(server, "run_quran_job", side_effect=run_quran_job):
            q._run_job("job")
            left = (Path(d) / "work" / "clip-jobs" / "_quran_upload_tmp" / "job").exists()
        return q._jobs["job"], left

    def test_removed_after_success_and_bytes_released(self):
        seen = {}

        def ok(**kw):
            seen["data"] = kw["video_path"].read_bytes()
            return {"job_dir": "x"}

        job, left = self.run_job(ok)
        self.assertEqual(seen["data"], b"data")
        self.assertEqual(job["status"], "done")
        self.assertFalse(left)
        self.assertNotIn("files", job)

    def test_removed_after_failure(self):
        job, left = self.run_job(server.QuranJobError("boom"))
        self.assertEqual((job["status"], job["error"]), ("error", "boom"))
        self.assertFalse(left)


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
