import argparse
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import requests  # noqa: E402

from test_pause import FreshNames, w  # noqa: E402

PATH = "/groups/G/stations/id-1A2B3C/stationName?prettyPrint=false"


def device(name, automatic="iPhone", i="id-1A2B3C"):
    return {"id": i, "friendlyName": name, "automaticFriendlyName": automatic}


class RenameStation(FreshNames):
    def rename(self, name, *lists, others=()):
        """Rename with a fake clock and API; lists are the device's records over time."""
        self.sent, clock, lists = [], [1000.0], list(lists)

        def api(method, path, token, *body):
            if method != "GET":
                self.sent.append((method, path, *body))
                return {}
            record = lists.pop(0) if len(lists) > 1 else lists[0]
            if isinstance(record, Exception):
                raise record
            return {"stations": [*others, *([record] if record else [])]}

        def sleep(seconds):
            clock[0] += seconds

        with (mock.patch.object(w, "api", api),
              mock.patch.object(w.time, "monotonic", lambda: clock[0]),
              mock.patch.object(w.time, "sleep", sleep)):
            return w.rename_station("id-1A2B3C", name, w.UsageSource({"group_id": "G"}, "t"))

    def test_waits_until_google_shows_it(self):
        old, lost = device("Old"), requests.ConnectionError()
        self.assertEqual(self.rename("  My \n phone ", old, old, lost, None, device("My phone")),
                         ("Old is now called My phone.", "My phone"))
        self.assertEqual(self.sent, [("PUT", PATH, {"name": "My phone"})])

    def test_reset(self):
        self.assertEqual(self.rename("", device("Old"), device("iPhone")),
                         ("Old is now called iPhone.", "iPhone"))
        self.assertEqual(self.sent, [("DELETE", PATH)])

    def test_nothing_to_do(self):
        for name, word in (("iPhone", "that"), ("", "its automatic")):
            self.assertEqual(self.rename(name, device("iPhone")),
                             (f"iPhone already has {word} name.", "iPhone"))
            self.assertEqual(self.sent, [])

    def test_reports_the_name_google_made_of_it(self):
        self.assertEqual(self.rename("abcdef", device("Old"), device("abc")),
                         ("Old is now called abc.", "abc"))

    def test_a_shared_name_gets_a_code(self):
        message, name = self.rename("Watch", device("Old"), device("Watch"),
                                    others=[device("Watch", i="id-777777")])
        self.assertEqual((message, name), ("Old is now called Watch (1A2B3C).", "Watch"))

    def test_failures(self):
        with self.assertRaisesRegex(w.Failure, "still shows Old after 30 seconds"):
            self.rename("New", device("Old"))
        with self.assertRaisesRegex(w.Failure, "no longer"):
            self.rename("New", None)
        self.assertEqual(self.sent, [])


class Command(FreshNames):
    def test_command(self):
        for new, reset, wanted in (("Pot", False, "Pot"), (None, True, "")):
            with (mock.patch.object(w, "load", return_value={"group_id": "G"}),
                  mock.patch.object(w, "access_token", return_value="t"),
                  mock.patch.object(w, "api", return_value={"stations": [device("Kettle")]}),
                  mock.patch("builtins.print"),
                  mock.patch.object(w, "rename_station", return_value=("", "")) as done):
                w.cmd_rename(argparse.Namespace(name="kettle", new_name=new, reset=reset))
            self.assertEqual(done.call_args.args[:2], ("id-1A2B3C", wanted))

    def test_needs_either_a_name_or_reset(self):
        for extra in ((), ("new", "--reset"), (" ",)):
            with (mock.patch.object(sys, "argv", ["wifi-reboot", "rename", "kettle", *extra]),
                  mock.patch.object(w, "load", side_effect=AssertionError),
                  contextlib.redirect_stderr(io.StringIO()),
                  contextlib.redirect_stdout(io.StringIO()),
                  self.assertRaises(SystemExit) as stopped):
                w.main()
            self.assertTrue(stopped.exception.code)


if __name__ == "__main__":
    unittest.main()
