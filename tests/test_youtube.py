import json
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection

from deskrelay.services.browser import BrowserWatch, entries
from deskrelay.services.cycles import Goal, Mode
from deskrelay.services.youtube import LinkPlayer, video_id

TRACK = "abcdefghijk"


class YouTubeLinks(unittest.TestCase):
    def test_only_extract_video_id(self):
        for url in (
            "youtu.be/",
            "www.youtube.com/watch?v=",
            "m.youtube.com/shorts/",
            "youtube.com/embed/",
        ):
            self.assertEqual(video_id("https://" + url + TRACK), TRACK)
        self.assertEqual(video_id("https://youtube.com/watch?v=" + TRACK + "&list=PL123"), TRACK)
        for url in (
            "https://youtube.com.invalid/watch?v=",
            "https://youtube.com@invalid/watch?v=",
            "file://youtu.be/",
            "https://youtube.com/playlist?list=",
        ):
            with self.assertRaises(ValueError):
                video_id(url + TRACK)

    def request(self, path, body=None, **headers):
        with closing(HTTPConnection("127.0.0.1", self.s.server_port, timeout=3)) as conn:
            conn.request("GET" if body is None else "POST", path, body, headers)
            response = conn.getresponse()
            return response.status, response.read()

    def connect(self):
        self.s = LinkPlayer(TRACK)
        self.addCleanup(self.s.close)
        self.s.start()
        self.assertEqual(self.request("/")[0], 404)
        status, page = self.request(self.s.path)
        self.assertEqual(status, 200)
        self.assertIn(b"youtube.com/iframe_api", page)
        self.assertEqual(self.request(self.s.path)[0], 404)

    def sample(self, seq, pos, event="playing", **changes):
        data = {
            "seq": seq,
            "position": pos,
            "duration": 10,
            "rate": 1,
            "event": event,
            "track": TRACK,
        }
        data.update(changes)
        return self.request(
            "/sample",
            json.dumps(data),
            **{
                "Origin": "http://" + self.s.host,
                "Content-Type": "application/json",
                "X-DeskRelay": self.s.key,
            },
        )[0]

    def test_no_extension_and_verified_completion(self):
        self.connect()
        self.assertEqual(self.request("/sample", "{}")[0], 403)
        self.assertEqual(self.sample(1, 9.6), 204)
        p, f = next((p, f) for p, f in entries() if p.channel is self.s.channel)
        with self.assertRaises(RuntimeError):
            BrowserWatch(p, f, Goal(Mode.COUNT, 2))
        job = BrowserWatch(p, f, Goal())
        time.sleep(0.2)
        self.assertEqual(self.sample(2, 9.8), 204)
        self.assertIsNone(job.poll())
        time.sleep(0.2)
        self.assertEqual(self.sample(3, 10, "ended"), 204)
        self.assertEqual(job.poll(), p.owner)
        self.assertEqual(job.poll(), p.owner)
        self.assertEqual(job.machine.completed, 1)

    def test_close_is_not_an_end(self):
        self.connect()
        self.sample(1, 9.99)
        job = BrowserWatch(
            *next((p, f) for p, f in entries() if p.channel is self.s.channel), Goal()
        )
        self.assertEqual(self.sample(2, 0, "lost"), 204)
        with self.assertRaises(RuntimeError):
            job.poll()
        self.assertEqual(job.machine.completed, 0)

    def test_reject_track_change(self):
        self.connect()
        self.assertEqual(self.sample(1, 0, track="bbbbbbbbbbb"), 400)
        self.assertTrue(self.s.channel.closed)

    def test_reject_non_media_payload(self):
        self.connect()
        self.assertEqual(self.sample(1, 1, command="unexpected"), 400)
        self.assertFalse(self.s.channel.read())

    def test_seek_directly_to_end(self):
        self.connect()
        self.sample(1, 2)
        job = BrowserWatch(
            *next((p, f) for p, f in entries() if p.channel is self.s.channel), Goal()
        )
        self.sample(2, 10, "ended")
        with self.assertRaises(RuntimeError):
            job.poll()
        self.assertEqual(job.machine.completed, 0)
