import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

import wifi_reboot  # noqa: E402
import wifi_top  # noqa: E402


class UsageSourceTest(unittest.TestCase):
    def setUp(self):
        self.source = wifi_reboot.UsageSource({"group_id": "G"}, "old")

    def test_expired_sign_in_is_renewed_once(self):
        def api(method, path, token):
            if token == "old":
                raise wifi_reboot.Failure("Google API: GET returned HTTP 401: expired")
            return {"token": token}

        with (mock.patch.object(wifi_reboot, "api", api),
              mock.patch.object(wifi_reboot, "access_token", return_value="new") as renew):
            self.assertEqual(self.source.live(), {"token": "new"})
            self.assertEqual(self.source.live(), {"token": "new"})
        renew.assert_called_once()

    def test_other_failures_are_not_retried(self):
        with (mock.patch.object(wifi_reboot, "api",
                                side_effect=wifi_reboot.Failure("HTTP 500")) as api,
              self.assertRaises(wifi_reboot.Failure)):
            self.source.live()
        api.assert_called_once()

    def test_network_error_hides_the_url(self):
        with (mock.patch.object(wifi_reboot, "api",
                                side_effect=requests.ConnectionError("https://secret/G")),
              self.assertRaises(wifi_reboot.Failure) as caught):
            self.source.live()
        self.assertNotIn("secret", str(caught.exception))

    def test_history_request(self):
        with mock.patch.object(wifi_reboot, "api") as api:
            self.source.history("24h")
        method, path, _ = api.call_args.args
        self.assertEqual(method, "GET")
        self.assertRegex(path, r"^/groups/G/historicalUsage\?dateRange\.startTimestamp="
                               r"[\d-]+T[\d:]+Z&dateRange\.endTimestamp=[\d-]+T[\d:]+Z"
                               r"&granularity=3600&prettyPrint=false$")

    def test_history_keeps_the_newest_hour(self):
        def stamp(minute):
            return datetime.fromtimestamp(minute * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        records = [{"timestamp": stamp(m), "bytesReceived": "1"} for m in range(1000, 1080)]
        state = wifi_top.State({}, str, str)
        state.set_history("1h", {"wanUsageRecords": records}, 0)
        times = state.history["1h"]["times"]
        self.assertEqual((len(times), times[-1]), (60, 1079 * 60))


class Wired(unittest.TestCase):
    def test_what_is_plugged_in(self):
        def page(lan, wan):
            return {"system": {"lan0Link": lan}, "wan": {"ethernetLink": wan}}

        for status, is_router, wanted in (
                (page(True, True), True, True), (page(False, True), True, False),
                (page(True, False), False, True), (page(False, True), False, True),
                (page(False, False), False, False), ({}, False, None),
                ({"system": None}, True, None)):
            self.assertIs(wifi_reboot.has_wired(status, is_router), wanted)

    def test_check_has_only_points_that_answer(self):
        def ap(i):
            return {"id": i, "accessPointProperties": {"ipAddress": i}}

        pages = {"A": {"system": {"uptime": 60, "lan0Link": True}, "wan": {}},
                 "B": {}, "C": {"system": None}, "D": {"system": {}}}
        with mock.patch.object(wifi_reboot, "status_page", pages.get):
            self.assertEqual(wifi_reboot.check_points([*map(ap, pages), {"id": "E"}]),
                             {"A": (60, True), "D": (None, None)})


if __name__ == "__main__":
    unittest.main()
