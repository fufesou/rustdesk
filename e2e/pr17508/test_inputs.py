import os
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"GITHUB_REPOSITORY": "fixture/rustdesk"}):
    from inputs import checkout_revision


STAMP = "2026-12-09T19:24:00.001Z"
SHA = "0123456789abcdef0123456789abcdef01234567"


class CheckoutRevisionTests(unittest.TestCase):
    def test_checked_out_sha_on_each_runner(self):
        executables = ("/usr/bin/git", r'"C:\Program Files\Git\bin\git.exe"', "/opt/homebrew/bin/git")
        for executable in executables:
            with self.subTest(executable=executable):
                log = self.lines(f"[command]{executable} log -1 --format=%H", SHA)
                self.assertEqual(checkout_revision(log), SHA)

    def test_later_sha_does_not_replace_missing_checkout_output(self):
        log = self.lines("[command]/usr/bin/git log -1 --format=%H", "fatal: no HEAD", SHA)
        self.assertIsNone(checkout_revision(log))

    @staticmethod
    def lines(*messages):
        return [f"{STAMP} {message}\n".encode() for message in messages]
