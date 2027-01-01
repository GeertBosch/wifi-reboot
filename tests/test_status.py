import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

import wifi_reboot as w  # noqa: E402

URL = "http://10.0.0.1/api/v1/status"


def response(text):
    r = requests.Response()
    r.status_code = 200
    r._content = text.encode()
    return r


class FetchStatus(unittest.TestCase):
    def fetch(self, tty, get=None, curl=None):
        """Fetch with a fake terminal or none; the way that should not be used fails."""
        unused = AssertionError("should not be used")
        stream = mock.Mock(isatty=lambda: tty)
        with (mock.patch.multiple(w.sys, stdin=stream, stdout=stream, stderr=stream),
              mock.patch.object(w.requests.Session, "get", side_effect=[get or unused]) as self.get,
              mock.patch.object(w.subprocess, "run", side_effect=[curl or unused]) as self.run_):
            return w.fetch_status("10.0.0.1", 3)

    def curl(self, code, out="", err=""):
        return subprocess.CompletedProcess([], code, out, err)

    def test_python_in_a_terminal(self):
        self.assertEqual(self.fetch(True, get=response('{"system": {}}')), {"system": {}})
        self.get.assert_called_once_with(URL, timeout=3, allow_redirects=False)

    def test_curl_in_the_background(self):
        self.assertEqual(self.fetch(False, curl=self.curl(0, '{"system": {}}')), {"system": {}})
        self.assertEqual(self.run_.call_args[0][0], ["/usr/bin/curl", "-sS", "-m", "3", URL])

    def test_errors_in_a_terminal(self):
        for result, message in (
                (requests.ConnectTimeout("long"), "no answer within 3 seconds"),
                (requests.ReadTimeout("long"), "no answer within 3 seconds"),
                (requests.ConnectionError("long"), r"can't connect \(ConnectionError\)"),
                (response("<html>"), "unexpected response"),
                (response("[]"), "unexpected response")):
            with self.subTest(result), self.assertRaisesRegex(w.Failure, f"^{message}$"):
                self.fetch(True, get=result)

    def test_errors_in_the_background(self):
        for result, message in ((self.curl(28, err="curl: (28) timed out\n"), "timed out"),
                                (self.curl(0, "<html>"), "unexpected response"),
                                (self.curl(0, "[]"), "unexpected response")):
            with self.subTest(result), self.assertRaisesRegex(w.Failure, f"{message}$"):
                self.fetch(False, curl=result)

    def test_status_page_of_an_unreadable_point(self):
        with mock.patch.object(w, "fetch_status", side_effect=w.Failure("no answer")):
            self.assertEqual(w.status_page("10.0.0.1"), {})


if __name__ == "__main__":
    unittest.main()
