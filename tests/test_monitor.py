import argparse
import contextlib
import io
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_pause import FreshNames, w  # noqa: E402


def device(name, i="id-1A2B3C", automatic="iPhone", **more):
    return {"id": i, "friendlyName": name, "automaticFriendlyName": automatic, "apId": "p", **more}


class Renames(FreshNames):
    def renames(self, *lists):
        """The messages after each list but the first."""
        first, *later = [{s["id"]: s for s in found} for found in lists]
        history = w.ListHistory(w.remember_names(first))
        return [history.renames(w.remember_names(found)) for found in later]

    def test_renamed_and_back(self):
        self.assertEqual(
            self.renames([device("Old")], [device("Old")], [device("New")], [device("New")],
                         [device("iPhone")]),
            [[], ["RENAMED      1A2B3C  Old -> New"], [],
             ["RENAMED      1A2B3C  New -> iPhone  (automatic name)"]])

    def test_renamed_while_not_listed(self):
        self.assertEqual(self.renames([device("Old")], [], [device("New")]),
                         [[], ["RENAMED      1A2B3C  Old -> New"]])

    def test_new_devices_are_not_renamed(self):
        self.assertEqual(self.renames([], [device("Old")]), [[]])

    def test_old_name_is_as_it_was_shown(self):
        other = device("Watch", "id-777777")
        self.assertEqual(self.renames([device("Watch"), other], [device("Kettle"), other],
                                      [device("Watch"), other]),
                         [["RENAMED      1A2B3C  Watch (1A2B3C) -> Kettle"],
                          ["RENAMED      1A2B3C  Kettle -> Watch (1A2B3C)"]])

    def test_hostnames(self):
        bare = device("Unnamed device", automatic="Unnamed device")
        host = {**bare, "dhcpHostname": "tv"}
        self.assertEqual(self.renames([host], [bare], [host], [device("tv")], [bare]),
                         [[], [], [],
                          ["RENAMED      1A2B3C  tv -> unnamed (1A2B3C)  (automatic name)"]])


ONLINE = {"connected": True, "wirelessBand": "BAND_5000_MHZ"}


class WithLog(FreshNames):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "logs" / "events.log"
        self.warnings = []

    def event_log(self):
        log = w.EventLog(self.path, self.warnings.append)
        self.addCleanup(log.close)
        return log

    def logged(self):
        """The lines in the log, without their times."""
        lines = self.path.read_text().splitlines()
        for line in lines:
            self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ")
        return [line[20:] for line in lines]


class Log(WithLog):
    def test_only_one_writes_until_it_ends(self):
        one, other = self.event_log(), self.event_log()
        one.write("1")
        other.write("1")
        one.close()
        other.write("2")
        one.write("2")
        self.assertEqual(self.path.read_text(), "1\n2\n")
        self.assertEqual(self.warnings, [])

    def test_deleted_while_open(self):
        log = self.event_log()
        log.write("1")
        self.path.unlink()
        log.write("2")
        self.assertEqual(self.path.read_text(), "2\n")

    def test_warns_once_if_it_cannot_write(self):
        self.path.mkdir(parents=True)
        log = self.event_log()
        log.write("1")
        self.assertEqual(len(self.warnings), 1)


def listing(*devices):
    return {s["id"]: s for s in devices}


def live(*devices):
    return {"stationMetrics": [{"station": s} for s in devices]}


class Watching(FreshNames):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(w, "mac_addresses", return_value={})
        patch.start()
        self.addCleanup(patch.stop)
        self.on = device("Pot", **ONLINE)

    def watch(self, *first, **options):
        self.messages = []
        self.list = mock.Mock()
        self.watcher = w.Watcher(self.list, listing(*first), {"p": "Attic", "q": "Hall"}, {},
                                 self.messages.append, **options)

    def see(self, *devices, listed=None):
        """Check live figures with these devices, and the whole list if given."""
        if listed is not None:
            self.watcher.listed -= w.LIST_SECONDS
            self.list.side_effect = [listed if isinstance(listed, Exception)
                                     else listing(*listed)]
        fetch = mock.Mock(side_effect=[devices[0] if devices and isinstance(
            devices[0], Exception) else live(*devices)])
        self.messages.clear()
        self.watcher.check(fetch)
        return self.messages

    def test_moves_once_its_new_place_is_known(self):
        self.watch(self.on)
        self.assertEqual(self.see({**self.on, "apId": "q", "wirelessBand": None}), [])
        self.assertEqual(self.see(self.on), [])
        self.assertEqual(self.see({**self.on, "apId": "q"}),
                         ["MOVED        1A2B3C  Pot  Attic -> Hall"])
        self.assertEqual(self.see(), ["LEFT         1A2B3C  Pot"])
        self.list.assert_not_called()

    def test_when_a_joining_device_was_last_active(self):
        seen = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 7200))
        offline = device("Pot", lastSeen=seen)
        new = device("New", "id-2", **ONLINE)
        self.watch(offline)
        # The whole list can show that it is online before the live figures do.
        self.assertEqual(self.see(listed=[self.on]), [])
        self.assertRegex(self.see(self.on)[0], r"^JOINED .*\(last active 2\.0h ago\)$")
        self.assertRegex(self.see(self.on, new)[0], r"^JOINED .*\(was not in Google's list\)$")
        self.see(new)
        self.assertRegex(self.see(self.on, new)[0], r"\(last active \ds ago\)$")

    def test_offline_devices_come_from_the_list(self):
        other = device("Pan", "id-2")
        self.watch(self.on, other)
        self.assertEqual(self.see(self.on, listed=[self.on, {**other, "friendlyName": "Wok"}]),
                         ["RENAMED      id-2  Pan -> Wok"])
        # The list doesn't decide for devices that are online.
        self.assertEqual(self.see(self.on, listed=[device("Lid"), other]),
                         ["RENAMED      id-2  Wok -> Pan"])

    def test_reports_trouble_once_and_goes_on(self):
        self.watch(self.on)
        self.assertEqual(self.see(w.Failure("no")),
                         ["Can't read the online devices, will keep trying: no"])
        self.assertEqual(self.see(KeyError("x")), [])
        self.assertEqual(self.see(listed=w.Failure("no")), [
            "Can read the online devices again.", "LEFT         1A2B3C  Pot",
            "Can't read the device list, will keep trying: no"])
        self.assertEqual(self.see(), [])
        self.assertEqual(self.see(listed=[]), ["Can read the device list again."])

    def test_offline_entries_only_if_asked(self):
        for asked in (False, True):
            self.watch(offline_entries=asked)
            self.assertEqual([m[:25] for m in self.see(listed=[device("Pot")])],
                             ["APPEARED     1A2B3C  Pot "] if asked else [])
            self.assertEqual(self.watcher.returned, 1)

    def test_summary(self):
        self.watch(self.on)
        self.watcher.since -= 600
        with mock.patch.object(w, "router_uptime", return_value=7200):
            self.assertEqual(self.see(self.on), [
                "SUMMARY 1 online, 1 listed, 0.0 offline entries reappearing per minute, "
                "router up 2.0h"])
            self.assertEqual(self.see(self.on), [])


class Commands(WithLog):
    """Both commands log the same."""

    def setUp(self):
        super().setUp()
        responses = [{"stations": [device("Old")]}, live(device("New", **ONLINE)),
                     live(device("Newer", **ONLINE))]
        group = {"accessPoints": [{"id": "p"}]}
        for name, options in {"load": {"return_value": {"group_id": "G"}},
                              "access_token": {"return_value": "t"},
                              "saved_group": {"return_value": group},
                              "api": {"side_effect": responses},
                              "load_vendors": {"return_value": {}},
                              "mac_addresses": {"return_value": {}},
                              "EVENT_LOG": {"new": self.path}}.items():
            patch = mock.patch.object(w, name, **options)
            patch.start()
            self.addCleanup(patch.stop)

    def check(self, logged):
        self.assertEqual([logged[0], logged[2]],
                         ["RENAMED      1A2B3C  Old -> New", "RENAMED      1A2B3C  New -> Newer"])
        self.assertRegex(logged[1], "^JOINED       1A2B3C  New ")
        self.assertEqual(len(logged), 3)

    def test_monitor(self):
        out = io.StringIO()
        with (mock.patch.object(w.time, "sleep", side_effect=[None, None, KeyboardInterrupt]),
              contextlib.redirect_stdout(out)):
            w.cmd_monitor(argparse.Namespace(once=False, all=False, interval=10))
        self.check(self.logged())
        self.assertIn(self.path.read_text(), out.getvalue())  # it shows the same lines

    def test_monitor_once_logs_nothing(self):
        with contextlib.redirect_stdout(io.StringIO()):
            w.cmd_monitor(argparse.Namespace(once=True, all=False, interval=10))
        self.assertFalse(self.path.exists())

    def top(self):
        """Run top, with a display that fetches the live figures twice."""
        checked = threading.Semaphore(0)
        check = w.Watcher.check

        def checks(*args):
            check(*args)
            checked.release()

        def display(fetch_live, *_):
            for _ in range(2):
                fetch_live()
                self.assertTrue(checked.acquire(timeout=5))

        out = io.StringIO()
        with (mock.patch.object(w.Watcher, "check", checks),
              mock.patch.object(w.sys, "stdin", mock.Mock()),
              mock.patch.object(w.sys, "stdout", mock.Mock()),
              contextlib.redirect_stderr(out),
              mock.patch.object(w.wifi_top, "run", display)):
            w.cmd_top(None)
        return out.getvalue()

    def test_top(self):
        self.assertEqual(self.top(), "")
        self.check(self.logged())

    def test_top_shows_afterwards_that_it_could_not_log(self):
        self.path.mkdir(parents=True)
        self.assertRegex(self.top(), "^Can't write ")


if __name__ == "__main__":
    unittest.main()
