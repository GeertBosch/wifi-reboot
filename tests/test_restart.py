import argparse
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

import wifi_reboot as w  # noqa: E402


def point(i, name, ip="10.0.0.1", root=False):
    return {"id": i, "accessPointSettings": {"accessPointOtherSettings": {"apName": name}},
            "accessPointProperties": {"ipAddress": ip, "isGroupRoot": root}}


ATTIC, SHED = point("A", "Attic", root=True), point("S", "Shed", "10.0.0.2")


class FindPoint(unittest.TestCase):
    def test_names(self):
        self.assertIs(w.find_point([ATTIC, SHED], " shed "), SHED)
        for aps, name in (([ATTIC, SHED], "sheds"), ([ATTIC, SHED], ""), ([SHED, SHED], "Shed")):
            with self.assertRaisesRegex(w.Failure, ": .*Shed"):
                w.find_point(aps, name)

    def test_partial_names(self):
        aps = [ATTIC, SHED, point("O", "Old Shed"), point("B", "Barn")]
        for name, wanted in (("att", "A"), (" OLD", "O"), ("arn", "B"), ("shed", "S")):
            self.assertEqual(w.find_point(aps, name)["id"], wanted)
        with self.assertRaisesRegex(w.Failure, "Several points match 'she': Old Shed, Shed$"):
            w.find_point(aps, "she")
        for name in ("", " ", "garage"):
            with self.assertRaisesRegex(w.Failure, "No point matches"):
                w.find_point(aps, name)


class RestartPoint(unittest.TestCase):
    def restart(self, ap, uptimes, reply=None, online=(True,)):
        """Restart with a fake clock and API; self.calls has the requests sent."""
        self.calls, clock, uptimes, online = [], [1000.0], iter(uptimes), iter(online)

        def call(method, path):
            self.calls.append((method, path))
            return reply or {"operation": {"operationState": "CREATED"}}

        def status(ip):
            self.assertEqual(ip, ap["accessPointProperties"]["ipAddress"])
            up = next(uptimes, None)
            return {} if up is None else {"uptime": up}

        def sleep(seconds):
            clock[0] += seconds

        with (mock.patch.object(w, "point_status", status),
              mock.patch.object(w, "online", lambda: next(online, False)),
              mock.patch.object(w.time, "monotonic", lambda: clock[0]),
              mock.patch.object(w.time, "sleep", sleep)):
            return w.restart_point(ap, call)

    def test_waits_for_the_new_uptime(self):
        # Still up, then unreachable, then freshly started.
        message = self.restart(SHED, [900, 905, None, None, 3])
        self.assertEqual(message, "Shed restarted and is back after 15 s.")
        self.assertEqual(self.calls, [("POST", "/accesspoints/S/reboot?prettyPrint=false")])

    def test_unconfirmed(self):
        self.assertIn("can't confirm", self.restart(SHED, [None]))
        self.assertEqual(len(self.calls), 1)
        with self.assertRaisesRegex(w.Failure, "no sign"):
            self.restart(SHED, range(900, 9000, 5))
        with self.assertRaisesRegex(w.Failure, "did not restart Shed"):
            self.restart(SHED, [900], {"operation": {"operationState": "FAILED"}})

    def test_main_router_also_waits_for_the_internet(self):
        self.assertIn("after 10 s", self.restart(ATTIC, [900, 1], online=(False, False, True)))
        with self.assertRaisesRegex(w.Failure, "internet is not back"):
            self.restart(ATTIC, [900, 1], online=())

    def test_a_request_that_may_have_arrived_is_not_repeated(self):
        source = w.UsageSource({"group_id": "G"}, "t")
        with (mock.patch.object(w, "point_status", return_value={}),
              mock.patch.object(w, "api", side_effect=requests.ReadTimeout()) as api,
              self.assertRaises(w.Failure)):
            w.restart_point(SHED, source.call)
        api.assert_called_once()


class Command(unittest.TestCase):
    def test_only_the_named_point(self):
        aps = [ATTIC, SHED, point("G", "Greenhouse")]
        args = argparse.Namespace(point="sh", scheduled_hour=None)
        with (mock.patch.object(w, "load", return_value={"group_id": "G"}),
              mock.patch.object(w, "access_token", return_value="t"),
              mock.patch.object(w, "saved_group", return_value={"accessPoints": aps}),
              mock.patch.object(w, "point_status", return_value={}),
              mock.patch.object(w, "log"),
              mock.patch.object(w, "api", return_value={}) as api):
            w.cmd_reboot(args)
            api.assert_called_once_with("POST", "/accesspoints/S/reboot?prettyPrint=false", "t")
            for args.point in ("Barn", "", "e"):  # none, none, several
                with self.assertRaises(w.Failure):
                    w.cmd_reboot(args)
            api.assert_called_once()


if __name__ == "__main__":
    unittest.main()
