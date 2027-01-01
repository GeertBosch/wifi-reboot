import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import wifi_reboot as w  # noqa: E402

DIRECT = """   route to: 10.0.0.1
destination: 10.0.0.0
       mask: 255.255.255.0
  interface: en0
      flags: <UP,DONE,CLONING,STATIC,PRCLONING>
"""
ROUTED = """   route to: 10.0.0.1
destination: default
       mask: default
    gateway: 172.16.0.1
  interface: en0
      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL>
"""
TUNNEL = """   route to: 10.0.0.1
destination: 10.0.0.0
  interface: utun4
      flags: <UP,DONE,STATIC>
"""


class SameNetwork(unittest.TestCase):
    def check(self, route, replies=()):
        """Run the check with fake commands; returns the addresses it pinged."""
        pinged = []

        def run(command, **_):
            out = {"/sbin/route": route, "/usr/sbin/ipconfig": "172.16.0.9\n"}[command[0]]
            return subprocess.CompletedProcess(command, 0, out, "")

        def ping(command, **_):
            pinged.append(command[-1])
            return mock.Mock(wait=lambda: 0 if command[-1] in replies else 2)

        with (mock.patch.object(w.subprocess, "run", run),
              mock.patch.object(w.subprocess, "Popen", ping)):
            w.check_same_network(["10.0.0.1", "10.0.0.2"])
        return pinged

    def test_on_the_same_network(self):
        self.assertEqual(self.check(DIRECT), [])  # even if no point would answer

    def test_elsewhere(self):
        for route in (ROUTED, TUNNEL, ""):
            with self.assertRaisesRegex(w.Failure, r"Not on the same network.*\n.*172.16.0.9.*10.0.0.1"):
                self.check(route)

    def test_points_reachable_through_a_router(self):
        self.assertEqual(self.check(ROUTED, {"10.0.0.2"}), ["10.0.0.1", "10.0.0.2"])


class PingInternet(unittest.TestCase):
    def check(self, route, replies, router="172.16.0.1"):
        def run(command, **_):
            return subprocess.CompletedProcess(command, 0, route, "")

        def ping(command, **_):
            ms = replies.get(command[-1])
            out = f"64 bytes from x: icmp_seq=0 ttl=57 time={ms} ms\n" if ms else "1 packets\n"
            return mock.Mock(communicate=lambda: (out, None))

        with (mock.patch.object(w.subprocess, "run", run),
              mock.patch.object(w.subprocess, "Popen", ping)):
            return w.ping_internet(router)

    def test_fastest_reply_counts(self):
        for replies, wanted in (
                ({"172.16.0.1": 4.1, "1.1.1.1": 9.5, "8.8.8.8": 8.2}, (4.1, 8.2)),
                ({"172.16.0.1": 4.1, "8.8.8.8": 12}, (4.1, 12)),
                ({"172.16.0.1": 4.1}, (4.1, None)), ({}, (None, None))):
            self.assertEqual(self.check(ROUTED, replies), wanted)

    def test_not_through_the_router(self):
        for route, router in ((ROUTED, "10.0.0.1"), (TUNNEL, "10.0.0.1"), ("", "10.0.0.1")):
            self.assertIsNone(self.check(route, {"1.1.1.1": 9}, router))


if __name__ == "__main__":
    unittest.main()
