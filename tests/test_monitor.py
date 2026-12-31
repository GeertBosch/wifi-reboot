import argparse
import sys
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
            [[], ["RENAMED      Old -> New"], [],
             ["RENAMED      New -> iPhone  (automatic name)"]])

    def test_renamed_while_not_listed(self):
        self.assertEqual(self.renames([device("Old")], [], [device("New")]),
                         [[], ["RENAMED      Old -> New"]])

    def test_new_devices_are_not_renamed(self):
        self.assertEqual(self.renames([], [device("Old")]), [[]])

    def test_old_name_is_as_it_was_shown(self):
        other = device("Watch", "id-777777")
        self.assertEqual(self.renames([device("Watch"), other], [device("Kettle"), other],
                                      [device("Watch"), other]),
                         [["RENAMED      Watch (1A2B3C) -> Kettle"],
                          ["RENAMED      Kettle -> Watch (1A2B3C)"]])

    def test_hostnames(self):
        bare = device("Unnamed device", automatic="Unnamed device")
        host = {**bare, "dhcpHostname": "tv"}
        self.assertEqual(self.renames([host], [bare], [host], [device("tv")], [bare]),
                         [[], [], [], ["RENAMED      tv -> unnamed (1A2B3C)  (automatic name)"]])


class Monitor(FreshNames):
    def test_logs_a_rename_before_the_rest(self):
        online = {"connected": True, "wirelessBand": "BAND_5000_MHZ"}
        lists = [{s["id"]: s for s in found} for found in (
            [device("Old")], [device("New", **online)], [device("Newer", **online)])]
        group = {"accessPoints": [{"id": "p"}]}
        with (mock.patch.object(w, "load", return_value={"group_id": "G"}),
              mock.patch.object(w, "access_token", return_value="t"),
              mock.patch.object(w, "saved_group", return_value=group),
              mock.patch.object(w, "stations", side_effect=lists),
              mock.patch.object(w, "load_vendors", return_value={}),
              mock.patch.object(w, "mac_addresses", return_value={}),
              mock.patch.object(w.time, "sleep", side_effect=[None, None, KeyboardInterrupt]),
              mock.patch("builtins.print"),
              mock.patch.object(w, "log") as log):
            w.cmd_monitor(argparse.Namespace(once=False, all=False, interval=10))
        logged = [call.args[0] for call in log.call_args_list]
        self.assertEqual([logged[0], logged[2]],
                         ["RENAMED      Old -> New", "RENAMED      New -> Newer"])
        self.assertRegex(logged[1], "^JOINED +New ")
        self.assertEqual(len(logged), 3)


if __name__ == "__main__":
    unittest.main()
