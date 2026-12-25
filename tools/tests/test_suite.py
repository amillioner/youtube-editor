"""Presets, setup check, launcher and the Clip Factory queue."""
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
with mock.patch.object(sys, "argv", ["server.py"]):
    from clip_factory import jobs
    from clip_factory import server as factory
    from clip_factory.select_clips import build_full_clip
    from quran_clips import presets, titles

import launcher
from suite import health, web

CAPTIONS = "1\n00:00:00,500 --> 00:00:03,000\nOne\n\n2\n00:00:20,000 --> 00:00:23,000\nTwo\n"


class PresetsTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "config" / "quran_presets.json"
        p = mock.patch.object(presets, "PATH", self.path)
        p.start()
        self.addCleanup(p.stop)

    def test_defaults_are_valid(self):
        self.assertEqual(presets.clean(presets.DEFAULTS), presets.DEFAULTS)

    def test_saved_settings_are_used_at_once(self):
        presets.save(presets.clean({
            "default_place": "Madinah",
            "reciters": [{"name": "Sheikh Ali Al Hudhaify", "aliases": ["Hudhaify"]}],
            "description": "{title}\n\nBy {reciter}{on_date}.\n\n{hashtags}",
            "hashtags": "#Quran {prayer} {reciter} #Mine",
        }))
        self.assertEqual(titles.format_reciter("Shaykh Al-Hudhaify"), "Sheikh Ali Al Hudhaify")
        self.assertEqual(titles.merge_source_meta(video_title="Fajr Sheikh Hudhaify")["place"], "Madinah")
        kw = dict(youtube_title="T", surah_label="Surah X", place="Madinah", date="May 1, 2026", prayer="Fajr")
        self.assertEqual(titles.build_description(sheikh="Hudhaify", **kw),
                         "T\n\nBy Sheikh Ali Al Hudhaify on May 1, 2026.\n\n#Quran #Fajr #SheikhAliAlHudhaify #Mine")
        # An unknown reciter drops its line, not the hashtags.
        self.assertEqual(titles.build_description(sheikh="", **kw), "T\n\n#Quran #Fajr #Mine")

    def test_mistakes_are_explained(self):
        two = [{"name": "Sheikh A", "aliases": ["Zed"]}, {"name": "Sheikh B", "aliases": ["al-zed"]}]
        for change, words in (
            ({"description": "{titel}"}, "{titel}"), ({"description": " "}, "empty"), ({"hashtags": "<b>"}, "< or >"),
            ({"default_place": None}, "Default place"), ({"reciters": two}, "both"),
            ({"reciters": [{"name": ""}]}, "Reciter 1"), ({"reciters": "x"}, "reciter list"),
        ):
            with self.assertRaisesRegex(ValueError, words, msg=change):
                presets.clean({**presets.DEFAULTS, **change})

    def test_broken_file_is_reported_not_ignored(self):
        self.path.parent.mkdir()
        self.path.write_text("{oops", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "quran_presets.json"):
            titles.format_reciter("Sheikh Shamsaan")
        shown = presets.for_editor()
        self.assertEqual(shown["presets"], presets.DEFAULTS)
        self.assertIn("quran_presets.json", shown["error"])

    def test_place_invented_by_the_parser_is_ignored(self):
        meta = titles.merge_source_meta({"place": "Cairo"}, video_title="Fajr", summary="")
        self.assertEqual(meta["place"], "Makkah")
        meta = titles.merge_source_meta({"place": "Cairo"}, video_title="Fajr in Cairo", summary="")
        self.assertEqual(meta["place"], "Cairo")


class WriteTest(unittest.TestCase):
    def test_saving_waits_for_a_reader(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.json"
            web.write_json(path, {"n": 1})
            reader = path.open()
            threading.Timer(0.2, reader.close).start()
            web.write_json(path, {"n": 2})
            self.assertEqual(json.loads(path.read_text()), {"n": 2})
            self.assertEqual(len(list(Path(d).iterdir())), 1)


class SelectClipsTest(unittest.TestCase):
    def test_full_video_runs_past_the_last_caption(self):
        clip = build_full_clip({"lines": [{"text": "hi", "start_ms": 0, "end_ms": 5000}], "total_ms": 5000}, 60.0)[0]
        self.assertEqual((clip["start_s"], clip["end_s"]), (0.0, 60.0))


class SetupTest(unittest.TestCase):
    def test_key_values_never_leave(self):
        with mock.patch("clip_factory.common.load_env", return_value={"GEMINI_API_KEY": "s3cret"}):
            rows = health.checks(fresh=True)
        self.addCleanup(setattr, health, "_cache", None)
        state = {r["name"]: r["ok"] for r in rows}
        self.assertEqual((state["GEMINI_API_KEY"], state["DEEPSEEK_API_KEY"]), (True, False))
        self.assertNotIn("s3cret", json.dumps(rows))

    def test_editor_opens_the_latest_ready_project(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(launcher, "ROOT", Path(d)):
            self.assertIsNone(launcher.editor_project())
            for name in ("video-1", "video-2", "video-3"):
                for f in ("work/analysis/cuts.json", "work/editor/manifest.json"):
                    p = Path(d, "videos", name, f)
                    p.parent.mkdir(parents=True)
                    p.write_text("{}")
                time.sleep(0.02)
            Path(d, "videos/video-3/work/editor/manifest.json").unlink()
            self.assertEqual(launcher.editor_project(), "videos/video-2")


class FactoryTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.video = self.root / "My talk.mp4"
        self.video.write_bytes(b"video")
        self.queue = jobs.Jobs()
        for target, name, value in (
            (jobs, "JOBS_DIR", self.root), (factory, "queue", self.queue), (factory, "UPLOADS", self.root / "_up"),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), factory.Handler)
        self.port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        if isinstance(body, dict):
            body = json.dumps(body)
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def finish(self, job_id):
        for _ in range(200):
            job = next(j for j in self.queue.list() if j["job_id"] == job_id)
            if job["status"] in ("done", "error"):
                return job
            time.sleep(0.02)
        self.fail("job did not finish")

    def pipeline(self, video, captions, config, *, job_id, progress):
        """Stands in for the real one, which needs ffmpeg and Gemini."""
        self.seen.append((video.read_bytes(), captions.name, captions.read_text(encoding="utf-8"), config.mode))
        if config.mode == "single":
            raise jobs.PipelineError("no key")
        out = self.root / job_id / "output"
        out.mkdir(parents=True)
        (out / "01-first-one.mp4").write_bytes(b"0123456789")
        (out / "02-second.txt").write_text("x")
        (self.root / job_id / "clips.json").write_text(json.dumps(
            [{"id": "01", "title": "First one", "start_s": 1, "end_s": 2, "hook": "H"}]))
        return {"outputs": [str(out / "01-first-one.mp4")]}

    def test_jobs_run_in_turn_and_survive_a_restart(self):
        self.seen = []
        local = {"local_path": str(self.video), "captions_text": CAPTIONS, "captions_name": "a.srt"}
        form = (b'--B\r\nContent-Disposition: form-data; name="captions_text"\r\n\r\n[00:01] hello\r\n'
                b'--B\r\nContent-Disposition: form-data; name="mode"\r\n\r\nfull\r\n'
                b'--B\r\nContent-Disposition: form-data; name="video"; filename="up.mp4"\r\n\r\nUP\r\n--B--\r\n')
        with mock.patch.object(jobs, "run_pipeline", side_effect=self.pipeline):
            ids = []
            for body, head in ((local, None), (form, {"Content-Type": "multipart/form-data; boundary=B"}),
                               ({**local, "mode": "single"}, None)):
                status, data = self.req("POST", "/api/process", body, head)
                self.assertEqual(status, 200, data)
                ids.append(json.loads(data)["job_id"])
            done = [self.finish(i) for i in ids]
        self.assertEqual([(j["title"], j["status"], j["error"]) for j in done],
                         [("My talk", "done", None), ("up", "done", None), ("My talk", "error", "no key")])
        self.assertEqual([s[0] for s in self.seen], [b"video", b"UP", b"video"])
        self.assertEqual(self.seen[0][1:3], ("captions-in.srt", CAPTIONS.strip()))
        self.assertTrue(self.video.exists())
        self.assertEqual(list((self.root / "_up").iterdir()), [], "the uploaded copy is removed")

        with mock.patch.object(factory, "queue", jobs.Jobs()):  # as after a restart
            listed = {j["job_id"]: j for j in json.loads(self.req("GET", "/api/jobs")[1])["jobs"]}
            self.assertEqual(set(listed), set(ids))
            self.assertEqual((listed[ids[0]]["title"], listed[ids[0]]["clip_count"]), ("My talk", 1))
            detail = json.loads(self.req("GET", f"/api/jobs/{ids[0]}")[1])
            self.assertIn("Done.", detail["log"])
            self.assertEqual((detail["clips"][0]["title"], detail["clips"][0]["end_s"]), ("First one", 2))
        media = f"/api/media/{ids[0]}/01-first-one.mp4"
        self.assertEqual(self.req("GET", media, headers={"Range": "bytes=2-4"}), (206, b"234"))
        for bad in (f"/api/media/{ids[0]}/02-second.txt", f"/api/media/{ids[0]}/..%2Fclips.json",
                    "/api/media/..%2F..%2Fx/01-first-one.mp4", "/api/jobs/..%2Fx"):
            self.assertEqual(self.req("GET", bad)[0], 404, bad)

    def test_mistakes_are_refused_before_queueing(self):
        good = {"local_path": str(self.video), "captions_text": CAPTIONS, "captions_name": "a.srt"}
        for change in ({"captions_text": ""}, {"local_path": "C:/nope.mp4"}, {"mode": "x"}, {"min_dur": "abc"},
                       {"min_dur": "90"}, {"max_clips": "nan"}, {"captions_name": "a.exe"},
                       {"mode": "scenes", "captions_text": "no times here", "captions_name": "a.txt"}):
            self.assertEqual(self.req("POST", "/api/process", {**good, **change})[0], 400, change)
        self.assertEqual(self.queue.list(), [])

    def test_other_websites_are_refused(self):
        head = {"Origin": "https://evil.com"}
        self.assertEqual(self.req("GET", "/api/jobs", headers=head)[0], 403)
        self.assertEqual(self.req("POST", "/api/process", {}, head)[0], 403)

    def test_top_bar_shows_what_is_running(self):
        tools = {"quran": ("Quran Clips", self.port), "factory": ("Clip Factory", 1), "editor": ("Cut Editor", 1)}
        with mock.patch.object(web, "TOOLS", tools):
            state = json.loads(self.req("GET", "/api/suite")[1])
        self.assertEqual({t["id"]: t["running"] for t in state["tools"]},
                         {"quran": True, "factory": True, "editor": False})


if __name__ == "__main__":
    unittest.main()
