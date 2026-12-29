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


if __name__ == "__main__":
    unittest.main()
