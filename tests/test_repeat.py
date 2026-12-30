"""ncurses 6.0 loses runs of "─" on terminals, such as Kitty, with a repeat capability."""
import fcntl
import os
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
import wifi_top
wifi_top.run(lambda: {}, lambda rng: {}, {}, str, str, (OSError,))
"""
ENTRY = "rep-test|has a repeat capability,\n\trep=%p1%c\\E[%p2%{1}%-%db, use=xterm-256color,\n"


class RepeatTest(unittest.TestCase):
    def test_lines_are_drawn_in_full(self):
        with tempfile.TemporaryDirectory() as home:
            source = Path(home, "entry")
            source.write_text(ENTRY)
            subprocess.run(["tic", "-x", "-o", home, source], check=True, capture_output=True)
            env = {**os.environ, "TERM": "rep-test", "TERMINFO": home, "LANG": "en_US.UTF-8"}
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 92, 0, 0))
            child = subprocess.Popen(
                [sys.executable, "-c", CHILD, str(Path(__file__).resolve().parent.parent)],
                stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True)
            os.close(slave)
            try:
                output, end = b"", time.monotonic() + 10
                while b"restart" not in output and time.monotonic() < end:
                    if select.select([master], [], [], 0.1)[0]:
                        output += os.read(master, 65536)
                os.write(master, b"q")
                while child.poll() is None and time.monotonic() < end:  # it can't exit unread
                    if select.select([master], [], [], 0.1)[0]:
                        os.read(master, 65536)
                self.assertEqual(child.wait(5), 0)
            finally:
                child.kill()
                child.wait()
                os.close(master)
        self.assertIn("─" * 40, output.decode(errors="replace"))
        self.assertNotRegex(output, rb"\x1b\[\d+b")


if __name__ == "__main__":
    unittest.main()
