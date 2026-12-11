"""Regression for deleting the Chromium fixture while a profile writer is still active."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop import wait_for
from web_cursor import check_browser


PROFILE_WRITER = """
from pathlib import Path
import sys
import time

leader = Path("/proc", sys.argv[1])
profile = Path(sys.argv[2])
(profile / "ready").touch()
while leader.exists():
    time.sleep(0.02)
time.sleep(0.3)
(profile / "finished").touch()
"""

BROWSER_PROCESS = """
import os
import subprocess
import sys
import time

subprocess.Popen([sys.executable, "-c", sys.argv[1], str(os.getpid()), sys.argv[2]])
while True:
    time.sleep(1)
"""


class BrowserShutdownTest(unittest.TestCase):
    def test_waits_for_profile_writer_after_browser_exits(self):
        with TemporaryDirectory() as path:
            profile = Path(path)
            start = subprocess.Popen

            def launch(_args, **kwargs):
                return start([sys.executable, "-c", BROWSER_PROCESS, PROFILE_WRITER, path], **kwargs)

            def window_names():
                return "PR 80 CSS cursor fixture" if (profile / "ready").exists() else ""

            try:
                with (patch("web_cursor.subprocess", SimpleNamespace(Popen=launch)),
                      patch("web_cursor.window_names", window_names),
                      patch("web_cursor.CASES", {})):
                    check_browser(profile)
                self.assertTrue((profile / "finished").exists(), "The profile writer was still active")
            finally:
                wait_for("The test writer did not finish", (profile / "finished").exists, timeout=5)


if __name__ == "__main__":
    unittest.main()
