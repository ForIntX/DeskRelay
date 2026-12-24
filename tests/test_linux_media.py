import json
import unittest
from unittest.mock import patch

from deskrelay.platforms.linux_media import browser_hints
from deskrelay.services.discovery import discover
from deskrelay.services.media import MediaPlayer, Playback

WINDOW = "0x04600 0 google-chrome.Google-chrome host (2) Bir şarkı - YouTube - Google Chrome"
STREAM = json.dumps(
    [
        {
            "index": 2,
            "corked": False,
            "properties": {"application.name": "Google Chrome", "media.name": "Playback"},
        }
    ]
)


@patch("deskrelay.services.discovery.sys.platform", "linux")
class LinuxMedia(unittest.TestCase):
    @patch("deskrelay.services.discovery.partial_downloads", list)
    @patch("deskrelay.services.discovery.read_process_entries", list)
    @patch("deskrelay.services.discovery.read_codex_entries", list)
    @patch("deskrelay.services.discovery.read_media_entries", list)
    @patch("deskrelay.platforms.linux_media.read", side_effect=[WINDOW, "", WINDOW, ""])
    def test_youtube_window_in_both_lists(self, read):
        for kind in ("media", "all"):
            (row,) = discover(kind)
            self.assertEqual(row.name, "Bir şarkı · YouTube")
            self.assertEqual(row.status, "Pencere açık")
            self.assertIsNone(row.args)

    @patch("deskrelay.platforms.linux_media.read", side_effect=["", STREAM])
    @patch("deskrelay.services.discovery.read_media_entries", side_effect=OSError())
    def test_audio_when_bus_fails(self, bus, read):
        error, row = discover("media")
        self.assertEqual(row.status, "Ses etkin")
        self.assertEqual(row.detail, "Chrome")
        self.assertIsNone(row.args)

    @patch("deskrelay.platforms.linux_media.read", side_effect=[WINDOW, STREAM] * 2)
    @patch("deskrelay.services.discovery.read_media_entries")
    def test_partial_metadata_and_recovery(self, sessions, read):
        player = MediaPlayer("org.mpris.MediaPlayer2.chromium.instance4", ":1.10")
        for length in (None, 80):
            sample = Playback("Playing", ("id",), "Bir şarkı", 3, length, 1, False)
            sessions.return_value = [(player, sample)]
            (row,) = discover("media")
            self.assertEqual(row.args, (player, sample) if length else None)

    @patch(
        "deskrelay.platforms.linux_media.read",
        side_effect=["0x55 1 code.Code host File - YouTube - Example", "not json"],
    )
    def test_unrelated_window(self, read):
        self.assertEqual(list(browser_hints([])), [])

    def test_youtube_video_identity_without_object_path(self):
        def frame(url):
            return Playback.from_properties(
                {
                    "PlaybackStatus": "Playing",
                    "Position": 500000,
                    "Metadata": {
                        "xesam:url": url,
                        "xesam:title": "Demo",
                        "mpris:length": 10000000,
                    },
                }
            )

        first = frame("https://www.youtube.com/watch?v=abcdefghijk&token=secret")
        self.assertTrue(first.can_watch)
        self.assertEqual(first.track, frame("https://youtu.be/abcdefghijk?t=2").track)
        self.assertNotIn("secret", repr(first))
        self.assertFalse(frame("https://www.youtube.com.invalid/watch?v=abcdefghijk").can_watch)
        self.assertFalse(frame("").can_watch)
