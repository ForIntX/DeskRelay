"""Exercise the handoff across processes with no physical power or login changes."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from deskrelay.core.store import Store
from deskrelay.services import restart
from deskrelay.ui.window import Window

# The second instance and each simulated login get a fresh interpreter. Always
# redirect them to the fixture directory, including under embedded Windows Python.
CHILD = """
import sys
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, sys.argv.pop(1))
root = Path.cwd() / 'DeskRelay'
from deskrelay import main
from PySide6.QtCore import QTimer
app = main.QApplication(sys.argv[:1])
if sys.argv[1] == '--login':
    desktop = Mock(unavailable='')
    desktop.session.return_value = sys.argv[2]
    desktop.enabled.return_value = True
    desktop.scan.return_value = []
    main.desktop = lambda: desktop
    boot = float(sys.argv[3])
    main.restart.boot_id = lambda: "new-boot" if sys.platform == "linux" else boot
    main.restart.psutil = Mock(boot_time=lambda: boot)
    # Quit on the real command result, or after the second login has initialized.
    main.Window.alert = lambda window, message: app.quit()
    QTimer.singleShot(10000 if sys.argv[2] == 'first' else 200, app.quit)
    code = main.run(app, root)
    desktop.power.assert_not_called()
    sys.exit(code)
with patch.object(main, 'QStandardPaths') as paths:
    paths.writableLocation.return_value = str(root)
    sys.exit(main.launch(app))
"""

DOWNLOAD = """
from http.client import HTTPConnection
from pathlib import Path
import sys
connection = HTTPConnection('127.0.0.1', int(sys.argv[1]), timeout=20)
connection.request('GET', '/fixture')
response = connection.getresponse()
if response.status != 200:
    sys.exit(1)
Path('download.bin').write_bytes(response.read())
"""

VERIFY = """
from pathlib import Path
with Path('runs.txt').open('a') as output:
    output.write('x')
if Path('download.bin').read_bytes() != b'DeskRelay fixture':
    raise SystemExit(1)
"""


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(self.server.status)
        self.end_headers()
        self.wfile.write(self.server.payload)

    def log_message(self, *args):
        pass


class RestartFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="deskrelay flow ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = Store(self.root / "DeskRelay")
        self.addCleanup(self.db.db.close)
        self.db.save(migrated=True, session="before", restore=False)
        self.desktop = Mock(unavailable="")
        self.desktop.enabled.return_value = True
        self.desktop.scan.return_value = []
        self.window = Window(self.db, self.desktop)
        self.addCleanup(self.window.deleteLater)
        self.window.alert = Mock()
        self.monitor = self.window.monitor
        self.addCleanup(self.monitor.cancel)
        self.monitor.review = Mock(return_value=True)
        self.monitor.delay.setValue(0)
        self.monitor.preview.setChecked(False)
        for option in self.monitor.action.group.buttons():
            if option.objectName() == "restart":
                option.click()
        self.assertEqual(self.monitor.action.key, "restart")
        self.monitor.wait_for_task = True
        (self.root / "download.py").write_text(DOWNLOAD, encoding="utf-8")
        (self.root / "verify.py").write_text(VERIFY, encoding="utf-8")
        self.verify = [sys.executable, "verify.py"]
        self.db.save(restart_saved={"verify": restart.command(self.verify, self.root)})

    def child(self, *args):
        source = Path(restart.__file__).resolve().parents[2]
        subprocess.run(
            [sys.executable, "-c", CHILD, str(source), *args],
            cwd=self.root,
            check=True,
            timeout=30,
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_DATA_HOME=str(self.root)),
        )

    def download(self, status=200, payload=b"DeskRelay fixture", submit_early=False):
        with HTTPServer(("127.0.0.1", 0), Fixture) as server:
            server.status = status
            server.payload = payload
            server.timeout = 8
            m = self.monitor
            m.sources.tabs.setCurrentIndex(3)
            m.directory.setText(str(self.root))
            m.cmd.setText(f'"{sys.executable}" download.py {server.server_port}')
            m.add()
            m.arm()
            self.assertTrue(m.jobs, m.progress.text())
            if submit_early:
                # Do not reply to the downloader until DeskRelay has accepted
                # the named command. It must still wait for the download.
                self.child("--after-restart", "verify")
                m.tick()
                self.assertIsNotNone(m.continuation)
                self.assertIsNone(m.timer.deadline)
                self.desktop.power.assert_not_called()
            server.handle_request()
            m.jobs[0].process.wait(timeout=10)
            m.tick()
        self.desktop.power.assert_not_called()
        self.assertIsNone(self.db.get("restart_once"))

    def wait_for_completion(self):
        # A Windows process-tree poll can discover another child after the
        # launcher exits. Keep ticking as the UI does until the tree settles.
        m = self.monitor
        end = time.monotonic() + 5
        while m.timer and time.monotonic() < end:
            m.tick()
            time.sleep(0.01)
        self.assertIsNone(m.timer, m.progress.text())

    def check_logins(self, expected):
        self.wait_for_completion()
        self.desktop.power.assert_called_once_with("restart")
        pending = self.db.get("restart_once")
        self.assertEqual(pending["task"]["argv"], self.verify)
        self.assertFalse((self.root / "runs.txt").exists())
        for session in ("first", "second"):
            self.child("--login", session, str(pending["requested"] + 15))
            self.assertIsNone(self.db.get("restart_once"))
            self.assertEqual((self.root / "runs.txt").read_text(), "x")
            self.assertEqual(
                [result for _, _, result in self.db.history()],
                [expected, "Açılış komutu başladı", "Yeniden başlatma isteği"],
            )

    def test_named_verification_after_download(self):
        self.download()
        self.assertIsNone(self.monitor.timer.deadline)
        self.child("--after-restart", "verify")
        self.check_logins("Açılış komutu tamamlandı")

    def test_new_verification_needs_approval_and_records_failure_once(self):
        self.download(payload=b"unexpected data")
        self.child("--request-after-restart", *self.verify)
        self.monitor.tick()
        self.assertIsNotNone(self.monitor.proposal)
        self.desktop.power.assert_not_called()
        self.assertIsNone(self.db.get("restart_once"))
        self.monitor.proposal.accept()
        self.check_logins("Açılış komutu başarısız")

    def test_http_error_prevents_restart_and_discards_request(self):
        self.download(status=404, submit_early=True)
        self.assertIsNone(self.monitor.timer)
        self.assertIsNone(self.db.get("restart_inbox"))
        self.assertFalse((self.root / "runs.txt").exists())
        self.assertEqual(self.db.history()[0][2], "İşlem başarısız")

    def test_preview_downloads_without_arming_a_handoff(self):
        self.monitor.preview.setChecked(True)
        self.download()
        self.assertEqual((self.root / "download.bin").read_bytes(), b"DeskRelay fixture")
        self.wait_for_completion()
        self.desktop.power.assert_not_called()
        self.assertIsNone(self.db.get("restart_once"))
        self.assertIsNone(self.db.get("restart_inbox"))
        self.assertFalse((self.root / "runs.txt").exists())
        self.assertEqual(self.db.history()[0][2], "Deneme tamamlandı")

    def test_only_selected_command_can_submit_without_approval(self):
        from unittest.mock import patch

        from deskrelay.ui.action_review import Review

        m = self.monitor
        access = self.window.options["full_access"]
        self.assertFalse(access.isChecked())
        access.click()
        # Use an actual second process for the agent and another job with no grant.
        (self.root / "agent.py").write_text(CHILD, encoding="utf-8")
        (self.root / "other.py").write_text(
            "import os\nassert 'DESKRELAY_RUN_KEY' not in os.environ\n", encoding="utf-8"
        )
        (self.root / "download.bin").write_bytes(b"DeskRelay fixture")
        source = Path(restart.__file__).resolve().parents[2]
        m.sources.tabs.setCurrentIndex(3)
        m.directory.setText(str(self.root))
        for args in [
            "other.py",
            f'agent.py "{source}" --request-after-restart "{sys.executable}" verify.py',
        ]:
            m.cmd.setText(f'"{sys.executable}" {args}')
            m.add()

        def select_agent(dialog):
            dialog.delegate.setCurrentIndex(2)
            return Review.Accepted

        del m.review  # Exercise the real review and delegate selection.
        with (
            patch.object(Review, "exec", select_agent),
            patch.dict(os.environ, DESKRELAY_RUN_KEY="stale"),
        ):
            m.arm()
            self.assertEqual(m.delegate_index, 1)
            self.assertFalse(m.after.isEnabled())
            self.assertEqual(len(m.jobs), 2)
            for job in m.jobs:
                self.assertEqual(job.process.wait(timeout=15), 0)
            self.assertNotIn(m.handoff.run_key, str(self.db.get("restart_inbox")))
        self.check_logins("Açılış komutu tamamlandı")
        self.assertFalse(access.isChecked())
        self.assertIsNone(self.db.get("full_access"))
