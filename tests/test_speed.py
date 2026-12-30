import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wifi_reboot as w  # noqa: E402


def point(i, name, root=False):
    return {"id": i, "accessPointSettings": {"accessPointOtherSettings": {"apName": name}},
            "accessPointProperties": {"isGroupRoot": root}}


APS = [point("A", "Attic", root=True), point("S", "Shed"), point("B", "Barn")]


class Speed(unittest.TestCase):
    def run_speed(self, *options):
        """The tests that were run, in order: "internet" or a point's id."""
        self.tests = []

        def internet(group_id, call):
            self.tests.append("internet")
            return [800, 700]

        def mesh(group_id, ap_id, root_id, call):
            self.assertEqual(root_id, "A")
            self.tests.append(ap_id)
            return [90]

        output = io.StringIO()
        with (mock.patch.object(w, "load", return_value={"group_id": "G"}),
              mock.patch.object(w, "access_token", return_value="t"),
              mock.patch.object(w, "saved_group", return_value={"accessPoints": APS}),
              mock.patch.object(w, "internet_speed", internet),
              mock.patch.object(w, "mesh_speed", mesh),
              mock.patch.object(sys, "argv", ["wifi-reboot", "speed", *options]),
              contextlib.redirect_stdout(output), contextlib.redirect_stderr(output)):
            try:
                w.main()
            finally:
                self.output = output.getvalue()
        return self.tests

    def test_parts(self):
        for options, wanted in (((), ["internet", "S", "B"]), (("--internet",), ["internet"]),
                                (("--mesh",), ["S", "B"]), (("--point", "sh"), ["S"])):
            self.assertEqual(self.run_speed(*options), wanted)

    def test_refused_before_testing_anything(self):
        for options, message in ((("--point", "Garage"), "The points are: Attic, Barn, Shed"),
                                 (("--point", ""), "The points are"),
                                 (("--point", "Attic"), "use --internet"),
                                 (("--point", "Shed", "--internet"), "not allowed")):
            with self.assertRaises(SystemExit) as caught:
                self.run_speed(*options)
            self.assertNotEqual(caught.exception.code, 0)
            self.assertEqual(self.tests, [])
            self.assertIn(message, self.output)


class DeviceSpeed(unittest.TestCase):
    def measure(self, station, results):
        """Test device "D"; results are the stored speeds before and after."""
        self.posts, stored = [], iter(results)

        def api(method, path, token, body=None):
            if method == "POST":
                self.posts.append((path, body))
                return {"operation": {"operationId": "O", "operationState": "CREATED"}}
            if path.startswith("/operations/O"):
                return {"operationState": "DONE"}
            if "/stations" in path:
                return {"stations": [{"id": "D", "apId": "S", **station}]}
            n, bps = next(stored)
            return {"stationResults": [
                {"stationId": "other", "timestamp": "9", "throughputBps": "1"},
                {"stationId": "D", "timestamp": str(n), "throughputBps": str(bps)}]}

        with mock.patch.object(w, "api", api), mock.patch.object(w.time, "sleep"):
            return w.device_speed("D", w.UsageSource({"group_id": "G"}, "t"))

    def test_waits_for_the_new_result(self):
        self.assertEqual(self.measure({"connected": True}, [(1, 5000000), (1, 5000000), (2, 526000000)]),
                         [526])
        self.assertEqual(self.posts, [("/accesspoints/S/wifiblasterSpeedTest?prettyPrint=false",
                                       {"stationIds": ["D"]})])

    def test_refused_without_testing(self):
        for station, message in (({}, "offline"),
                                 ({"connected": True, "connectionType": "WIRED"}, "wired")):
            with self.assertRaisesRegex(w.Failure, message):
                self.measure(station, [])
            self.assertEqual(self.posts, [])


if __name__ == "__main__":
    unittest.main()
