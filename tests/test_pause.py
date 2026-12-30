import argparse
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

import wifi_reboot as w  # noqa: E402

PAUSED = {"type": "STATION_MANUAL_PAUSE", "text": "Paused device"}


def device(i, name, ip=None, status=None):
    s = {"id": i, "friendlyName": name}
    if ip:
        s.update(ipAddress=ip, ipAddresses=[ip], connected=True)
    if status:
        s["status"] = status
    return s


class FreshNames(unittest.TestCase):
    """Starts each test without any names from earlier ones."""

    def setUp(self):
        for name in ("seen_names", "shared_names"):
            patch = mock.patch.object(w, name, type(getattr(w, name))())
            patch.start()
            self.addCleanup(patch.stop)


class Names(FreshNames):
    def test_namesakes_get_a_code(self):
        watch, other = device("id-1A2B3C", "Watch", "10.0.0.5"), device("id-4D5E6F", "watch ")
        host = {"id": "id-777777", "friendlyName": "Unnamed device", "dhcpHostname": "Watch*"}
        w.remember_names({"id-1A2B3C": watch})
        self.assertEqual(w.station_name(watch), "Watch")
        w.remember_names({"id-4D5E6F": other})  # offline, and the first is no longer listed
        for s, name in ((watch, "Watch (1A2B3C)"), (other, "watch (4D5E6F)"),
                        (host, "Watch (777777)"), ({"id": "id-888888"}, "unnamed (888888)"),
                        (device("x", "Kettle"), "Kettle")):
            self.assertEqual(w.station_name(s), name)

    def test_live_data_teaches_names_too(self):
        source = w.UsageSource({"group_id": "G"}, "t")
        watches = [device("id-1A2B3C", "Watch"), device("id-4D5E6F", "Watch")]
        for reply in ({"stationMetrics": [{"station": s} for s in watches]}, {}, [], None):
            with mock.patch.object(w, "api", return_value=reply):
                self.assertEqual(source.live(), reply)
            self.assertEqual(w.station_name(watches[0]), "Watch (1A2B3C)")


class FindStation(FreshNames):
    def test_names_and_addresses(self):
        found = {s["id"]: s for s in (device("a", "Kettle", "10.0.0.5"), device("b", "Lamp"),
                                      device("c", "Lamp", "10.0.0.6"))}
        self.assertEqual(w.find_station(found, " kettle ")["id"], "a")
        self.assertEqual(w.find_station(found, "10.0.0.6")["id"], "c")
        w.remember_names(found)
        self.assertEqual(w.find_station(found, "lamp (B)")["id"], "b")
        for name, reason in (("lamp", r"Several.*Lamp \(b\) offline, Lamp \(c\) 10\.0\.0\.6"),
                             ("kett", "Similar.*Kettle"),
                             ("", "No device"), ("10.0.0.7", "No device")):
            with self.assertRaisesRegex(w.Failure, reason):
                w.find_station(found, name)


class PauseStation(FreshNames):
    def pause(self, pause, *lists, reply=None, mac="10.0.0.9"):
        """Pause with a fake clock and API; lists are the device's records over time."""
        self.sent, clock, lists = [], [1000.0], list(lists)

        def api(method, path, token, *body):
            if method == "PUT":
                self.sent.append((path, *body))
                return reply or {"operation": {"operationState": "CREATED"}}
            record = lists.pop(0) if len(lists) > 1 else lists[0]
            if isinstance(record, Exception):
                raise record
            return {"stations": [record] if record else []}

        def sleep(seconds):
            clock[0] += seconds

        ifconfig = mock.Mock(stdout=f"en0: flags\n\tinet {mac} netmask 0xffffff00\n")
        with (mock.patch.object(w, "api", api),
              mock.patch.object(w.subprocess, "run", return_value=ifconfig),
              mock.patch.object(w.time, "monotonic", lambda: clock[0]),
              mock.patch.object(w.time, "sleep", sleep)):
            return w.pause_station("a", pause, w.UsageSource({"group_id": "G"}, "t"))

    on = device("a", "Kettle", "10.0.0.5")
    off = device("a", "Kettle", "10.0.0.5", PAUSED)

    def test_waits_until_google_shows_it(self):
        lost = requests.ConnectionError()  # while waiting, just look again
        for pause, lists, word in ((True, (self.on, self.on, lost, self.off), "paused"),
                                   (False, (self.off, self.off, self.on), "unpaused")):
            self.assertEqual(self.pause(pause, *lists), f"Kettle is {word}.")
            self.assertEqual(self.sent, [("/groups/G/stationBlocking?prettyPrint=false",
                                          {"blocked": pause, "stationId": "a"})])

    def test_nothing_to_do(self):
        self.assertEqual(self.pause(True, self.off), "Kettle is already paused.")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.pause(False, self.on), "Kettle is not paused.")
        self.assertEqual(self.sent, [])

    def test_not_this_mac(self):
        with self.assertRaisesRegex(w.Failure, "this Mac"):
            self.pause(True, self.on, mac="10.0.0.5")
        self.assertEqual(self.sent, [])
        self.assertIn("unpaused", self.pause(False, self.off, self.on, mac="10.0.0.5"))

    def test_failures(self):
        with self.assertRaisesRegex(w.Failure, "after 30 seconds.$"):
            self.pause(True, self.on)
        with self.assertRaisesRegex(w.Failure, "schedule"):
            self.pause(False, self.off)
        with self.assertRaisesRegex(w.Failure, "not paused: .*FAILED"):
            self.pause(True, self.on, reply={"operation": {"operationState": "FAILED"}})
        with self.assertRaisesRegex(w.Failure, "no longer"):
            self.pause(True, None)
        self.assertEqual(self.sent, [])

    def test_offline(self):
        self.assertIn("can't confirm", self.pause(True, device("a", "Kettle")))
        self.assertEqual(len(self.sent), 1)


class Request(unittest.TestCase):
    def test_put_sends_its_body(self):
        reply = mock.Mock(status_code=200)
        with mock.patch.object(w.requests, "request", return_value=reply) as request:
            w.api("PUT", "/x", "t", {"blocked": False})
        self.assertEqual(request.call_args.kwargs["json"], {"blocked": False})

    def test_commands(self):
        args = argparse.Namespace(name="kettle")
        for command, pause in ((w.cmd_pause, True), (w.cmd_unpause, False)):
            with (mock.patch.object(w, "load", return_value={"group_id": "G"}),
                  mock.patch.object(w, "access_token", return_value="t"),
                  mock.patch.object(w, "api", return_value={"stations": [PauseStation.on]}),
                  mock.patch("builtins.print"),
                  mock.patch.object(w, "pause_station") as done):
                command(args)
            self.assertEqual(done.call_args.args[:2], ("a", pause))


if __name__ == "__main__":
    unittest.main()
