import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import wifi_top as top  # noqa: E402

POINTS = {"ap1": "Attic", "ap2": "Greenhouse"}
NASTY = "漢字テレビ 🎮👍🏽 e\u0301\u0323 \x1b[31m\tbad\n\u202e🇳🇱 ❤\ufe0f 👨\u200d👩 and a long tail"


def station(i, ap="ap1", connected=True, name=None):
    s = {"id": i, "apId": ap, "ipAddress": f"10.0.0.{len(i)}", "name": name or f"toaster-{i}"}
    if connected:
        s["connected"] = True
    return s


def name_of(s):
    return s["name"]


def link_of(s):
    return "5 GHz"


def speed(down, up):
    return {"receiveSpeedBps": str(down), "transmitSpeedBps": str(up)}


def live(*devices, net=(5000, 700)):
    return {"groupTraffic": speed(*net),
            "stationMetrics": [{"station": s, "traffic": speed(d, u)} for s, d, u in devices]}


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record(t, down, up):
    return {"timestamp": stamp(t), "bytesReceived": str(down), "bytesTransmitted": str(up)}


def history(wan, devices=()):
    return {"wanUsageRecords": [record(*r) for r in wan],
            "stationUsageRecords": [{"station": s, "usageRecords": [record(*r) for r in rs]}
                                    for s, rs in devices]}


BASE = 1_800_000_000


def sample_history(step, n, devices):
    wan = [(BASE + k * step, 1000 * (k + 1) ** 2, 300 * k) for k in range(n)]
    return history(wan, [(s, [(t, d // 3 + i, u // 3) for t, d, u in wan[i % 3:]])
                         for i, s in enumerate(devices)])


def new_state():
    return top.State(POINTS, name_of, link_of)


def full_state(count=14):
    state = new_state()
    devices = [station(f"d{k:02}", "ap2" if k % 2 else "ap1", k % 5 != 4) for k in range(count)]
    devices.append(station("wide", name=NASTY))
    online = [d for d in devices if d.get("connected")]
    for k in range(9):
        state.add_live(live(*[(d, 1000 * n, 10 * k) for n, d in enumerate(online)]), BASE + 5 * k)
    for rng, step, n in (("1h", 60, 53), ("24h", 3600, 24), ("30d", 86400, 30)):
        state.set_history(rng, sample_history(step, n, devices), BASE)
    return state


def text(lines):
    return "\n".join("".join(t for t, _ in line) for line in lines)


def names(state):
    return [row["id"] for row in state.rows()]


class Parsing(unittest.TestCase):
    def test_alignment_by_timestamp_and_sums(self):
        a = station("a")
        parsed = top.parse_history(history([(60, 10, 1), (120, 20, 2), (180, 30, 3)],
                                           [(a, [(180, 7, 8), (60, 1, 2)])]))
        self.assertEqual(parsed["times"], [60, 120, 180])
        self.assertEqual(parsed["dev"]["a"], [(1, 2), (0, 0), (7, 8)])
        self.assertEqual(top.total(parsed["wan"]), (60, 6))
        self.assertEqual(top.total(parsed["dev"]["a"]), (8, 10))

    def test_missing_and_malformed_fields(self):
        sample, stations = top.parse_live({}, 1)
        self.assertEqual((sample["net"], sample["dev"], stations), ((0, 0), {}, {}))
        sample, _ = top.parse_live(
            {"groupTraffic": {"receiveSpeedBps": "x", "transmitSpeedBps": None},
             "stationMetrics": [None, {}, {"station": {}}, {"station": {"id": "a"}},
                                {"station": {"id": "b"}, "traffic": {}}]}, 1)
        self.assertEqual(sample["net"], (0, 0))
        self.assertEqual(sample["dev"], {"a": (0, 0), "b": (0, 0)})
        parsed = top.parse_history({"wanUsageRecords": [{}, {"timestamp": "nonsense"}, 5,
                                                        {"timestamp": "2026-01-02T03:04:00Z"}],
                                    "stationUsageRecords": [{"station": {"id": "a"}}]})
        self.assertEqual(parsed["wan"], [(0, 0)])
        self.assertEqual(parsed["dev"], {"a": [(0, 0)]})
        self.assertEqual(top.parse_history({})["times"], [])
        with self.assertRaises(ValueError):
            top.parse_history([])

    def test_bare_station_is_drawable(self):
        state = top.State({}, lambda s: s["nothing"], lambda s: None)
        state.add_live({"stationMetrics": [{"station": {"id": "a", "connected": True}}]}, BASE)
        self.assertEqual(state.rows()[0]["name"], "?")
        top.frame(state, 100, 30, BASE)


class Devices(unittest.TestCase):
    def setUp(self):
        self.a, self.b, self.c = station("a"), station("b", "ap2"), station("c")
        self.state = new_state()
        self.state.add_live(live((self.a, 100, 0), (self.b, 300, 0), (self.c, 0, 0)), BASE)
        self.state.set_history("1h", history(
            [(60, 1, 1)], [(self.a, [(60, 500, 0)]), (self.c, [(60, 9, 0)])]), BASE)

    def test_sort_now_total_and_ties(self):
        self.assertEqual(names(self.state), ["b", "a", "c"])
        self.state.press("s")
        self.assertEqual(names(self.state), ["a", "c", "b"])
        self.state.press("right")
        self.state.press("left")
        self.state.press("left")
        self.assertEqual((self.state.range, names(self.state)), ("live", ["b", "a", "c"]))
        idle = new_state()
        idle.add_live(live(*[(station(i, name=n), 0, 0)
                             for i, n in (("z", "Kettle"), ("y", "kettle"), ("x", "Amp"))]), BASE)
        self.assertEqual(names(idle), ["x", "y", "z"])

    def test_average_covers_only_the_last_30_seconds(self):
        self.state.add_live(live((self.a, 100, 0), (self.b, 0, 0)), BASE + 100)
        self.state.add_live(live((self.a, 100, 0)), BASE + 105)
        self.assertEqual(self.state.recent(), {"a": 100, "b": 0})

    def test_offline_devices_show_only_with_usage(self):
        self.state.add_live(live((self.b, 1, 1)), BASE + 5)
        rows = {r["id"]: r for r in self.state.rows()}
        self.assertEqual(sorted(rows), ["a", "b", "c"])
        self.assertEqual((rows["a"]["point"], rows["a"]["link"]), ("offline", ""))
        self.state.press("left")
        self.assertEqual(names(self.state), ["b"])

    def test_selection_follows_the_device(self):
        self.state.press("down")
        self.state.press("down")
        self.assertEqual(self.state.selected, "a")
        self.state.press("s")
        self.assertEqual(self.state.resolve(self.state.rows()), 1)
        self.state.press("right")  # 24h is not loaded, but a is online
        self.assertEqual(self.state.selected, "a")
        self.state.add_live(live((self.b, 1, 1)), BASE + 5)
        self.state.press("left")
        self.assertEqual(self.state.selected, "a")  # offline, with usage in 1h
        self.state.press("left")
        self.assertIsNone(self.state.selected)

    def test_navigation_and_scrolling(self):
        state = full_state(40)
        top.frame(state, 100, 30, BASE)
        state.press("end")
        screen = text(top.frame(state, 100, 30, BASE))
        self.assertIn(f"of {len(state.rows())}", screen)
        self.assertEqual(state.selected, names(state)[-1])
        self.assertIn("▶ " + state.rows()[-1]["name"][:5], screen)
        before = state.resolve(state.rows())
        state.press("pgup")
        self.assertEqual(state.resolve(state.rows()), before - state.page)
        state.press("home")
        top.frame(state, 100, 30, BASE)
        self.assertEqual((state.selected, state.scroll), (None, 0))

    def test_filter(self):
        for key in "/GREEN":
            self.state.press(key)
        self.assertEqual(names(self.state), ["b"])
        self.state.press("enter")
        self.assertEqual((self.state.typing, self.state.filter), (False, "GREEN"))
        self.state.press("esc")
        self.assertEqual(len(names(self.state)), 3)
        for key in "/q":
            self.assertFalse(self.state.press(key))
        self.assertEqual(names(self.state), [])
        self.state.press("backspace")
        for key in "10.0.0.1":
            self.state.press(key)
        self.assertEqual(len(names(self.state)), 3)
        self.state.press("esc")
        self.assertTrue(self.state.press("q"))


class Drawing(unittest.TestCase):
    def test_scale_and_minimum_bar(self):
        for value, expected in ((0, 1), (1, 1), (1.2, 1.5), (7, 8), (81, 100), (450e6, 500e6),
                                (173e6, 200e6), (0.3, 0.3)):
            self.assertAlmostEqual(top.nice(value), expected)
        self.assertEqual(top.eighths(0, 100, 4), 0)
        self.assertEqual(top.eighths(1, 10**12, 4), 1)
        self.assertEqual(top.eighths(100, 100, 4), 32)
        bars = top.histogram([0, 1, 10**9], 2, 1, 0, top.axis_amount, "down")
        self.assertEqual(bars[-1][1][0], " ▁█")

    def test_number_formats(self):
        self.assertEqual([top.rate(n) for n in (0, 999, 12_300, 2_700_000, 999_999)],
                         ["·", "<1 k", "12 k", "2.7 M", "1.0 M"])
        self.assertEqual([top.amount(n) for n in (0, 5, 55_900, 2_100_000_000, 999_999)],
                         ["·", "<1 kB", "55.9 kB", "2.1 GB", "1.0 MB"])

    def test_text_widths(self):
        cleaned = top.clean(NASTY)
        self.assertNotRegex(cleaned, "[\x00-\x1f\u200d\u202e\ufe0f]")
        for width in range(40):
            self.assertEqual(top.text_width(top.pad(cleaned, width)), width)

    def test_labels_are_local_bucket_starts_across_dst(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        try:
            # Clocks jump from 02:00 to 03:00 on 2026-03-08 (07:00 UTC).
            def at(hour, day=8):
                return int(datetime(2026, 3, day, hour, tzinfo=timezone.utc).timestamp())
            hours = [at(h) for h in (7, 8, 9)]
            line = top.axis(hours, 3600, 8, 40, False)
            self.assertEqual(line.split(), ["01:00", "03:00", "04:00"])
            days = [at(5, 8), at(4, 10)]  # they start at midnight, EST then EDT
            line = top.axis(days, 86400, 10, 40, False)
            self.assertEqual(line.split(), ["Mar", "07", "Mar", "09"])
        finally:
            if old is None:
                del os.environ["TZ"]
            else:
                os.environ["TZ"] = old
            time.tzset()

    def test_every_line_has_exact_width(self):
        empty, partial, failed = new_state(), new_state(), full_state(3)
        partial.add_live({}, BASE)
        partial.set_history("24h", {}, BASE)
        for rng in top.RANGES:
            failed.fail(rng, "Google API: GET returned HTTP 500: " + NASTY * 3)
            empty.fail(rng, "boom")
        states = [new_state(), empty, partial, failed, full_state()]
        sizes = [(w, h) for w in (1, 2, 15, 39, 40, 41, 55, 66, 73, 74, 89, 90, 92, 200)
                 for h in (1, 2, 9, 10, 11, 14, 17, 18, 20, 34, 60)]
        for n, state in enumerate(states):
            for rng in top.RANGES:
                state.range = rng
                for mode in ("list", "selected", "filter", "help"):
                    state.help = mode == "help"
                    state.typing = mode == "filter"
                    state.filter = "漢字" * 30 if mode == "filter" else ""
                    if mode == "selected":
                        state.press("end")
                    for width, height in sizes:
                        lines = top.frame(state, width, height, BASE + 50)
                        self.assertEqual(len(lines), height)
                        for line in lines:
                            self.assertEqual(top.text_width("".join(t for t, _ in line)), width,
                                             (n, rng, mode, width, height, line))

    def test_layout_gives_up_columns_and_charts_in_turn(self):
        state = full_state()
        wide = text(top.frame(state, 92, 34, BASE))
        self.assertIn("5 GHz", wide)
        self.assertIn("busiest minute", wide)
        medium = text(top.frame(state, 80, 34, BASE))
        self.assertNotIn("5 GHz", medium)
        self.assertIn("Greenhouse", medium)
        self.assertNotIn("Greenhouse", text(top.frame(state, 60, 34, BASE)))
        self.assertEqual([top.split(h) for h in (34, 20, 19, 16, 15, 10)],
                         [(17, 4), (3, 4), (4, 3), (3, 2), (10, 0), (5, 0)])
        short = text(top.frame(state, 92, 12, BASE))
        self.assertNotIn("busiest", short)
        self.assertIn("[1h]", short)
        self.assertIn("window too small", text(top.frame(state, 39, 30, BASE)))

    def test_status_and_errors(self):
        state = new_state()
        self.assertIn("loading…", text(top.frame(state, 92, 30, BASE)))
        state.fail("1h", "HTTP 503")
        screen = text(top.frame(state, 92, 30, BASE))
        self.assertIn("HTTP 503", screen.splitlines()[0])
        state.set_history("1h", history([(60, 5, 5)]), BASE)
        state.fail("live", "no route")
        screen = text(top.frame(state, 92, 30, BASE + 2)).splitlines()
        self.assertIn("live: no route", screen[0])
        state.errors.clear()
        self.assertIn("updated 2 s ago", text(top.frame(state, 92, 30, BASE + 2)))

    def test_workers_report_errors_and_back_off(self):
        class Stop:
            delays = []

            def is_set(self):
                return len(self.delays) >= 6

            def wait(self, delay):
                self.delays.append(delay)

        def expected(rng):
            raise OSError("cable fell out")

        state = new_state()
        top.worker(state, "1h", expected, (OSError,), Stop())
        self.assertEqual(Stop.delays, [5, 10, 20, 40, 60, 60])
        self.assertEqual(state.errors["1h"], "cable fell out")
        Stop.delays = []
        top.worker(state, "24h", lambda rng: None, (OSError,), Stop())
        self.assertIn("internal error: ValueError", state.errors["24h"])


CHILD = """
import sys, termios, threading, time
sys.path.insert(0, sys.argv[1])
import fcntl
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
import wifi_top

def attrs():
    a = termios.tcgetattr(0)
    a[3] &= ~getattr(termios, "PENDIN", 0)
    return a

station = {"id": "a", "apId": "p", "connected": True}

def fetch_live():
    return {"groupTraffic": {"receiveSpeedBps": "5"},
            "stationMetrics": [{"station": station}]}

def fetch_history(rng):
    if sys.argv[2] == "block":
        time.sleep(60)
    if rng == "30d":
        raise KeyError("surprise")
    return {"wanUsageRecords": [{"timestamp": "2026-01-02T03:04:00Z", "bytesReceived": "9"}]}

if sys.argv[2] == "block":
    fetch_live = lambda: time.sleep(60)
before = attrs()
wifi_top.run(fetch_live, fetch_history, {"p": "Attic"}, lambda s: "kettle \\U0001F3AE",
             lambda s: "wired", (OSError,))
print("RESTORED" if attrs() == before else "CHANGED", flush=True)
"""


class Terminal:
    def __init__(self, mode, width, height):
        self.master, slave = pty.openpty()
        self.resize(width, height)
        env = {k: v for k, v in os.environ.items() if k not in ("LINES", "COLUMNS")}
        env.update(TERM="xterm-256color", LC_ALL="en_US.UTF-8")
        self.process = subprocess.Popen(
            [sys.executable, "-c", CHILD, str(ROOT), mode], stdin=slave, stdout=slave,
            stderr=slave, env=env, start_new_session=True)
        os.close(slave)
        self.output, self.seen = b"", 0

    def resize(self, width, height):
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))

    def read(self):
        if select.select([self.master], [], [], 0.02)[0]:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                data = b""
            self.output += data
            if not data:
                time.sleep(0.02)

    def screen_text(self, start=0):
        """What was written, without escape sequences and spaces."""
        plain = self.output[start:].decode("utf-8", "replace")
        return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b[()][A-Z0-9]|\x1b.|\s", "", plain)

    def expect(self, wanted):
        """Wait for text written since the last key."""
        end = time.monotonic() + 5
        while wanted not in self.screen_text(self.seen):
            if time.monotonic() > end:
                raise AssertionError(f"no {wanted!r} in {self.screen_text(self.seen)[-800:]!r}")
            self.read()

    def send(self, keys):
        self.seen = len(self.output)
        os.write(self.master, keys)

    def finish(self):
        end = time.monotonic() + 5
        while self.process.poll() is None and time.monotonic() < end:
            self.read()
        for _ in range(5):
            self.read()
        return self.process.poll()

    def close(self):
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL)
            self.process.wait()
        os.close(self.master)


class InATerminal(unittest.TestCase):
    def start(self, mode, width, height):
        terminal = Terminal(mode, width, height)
        self.addCleanup(terminal.close)
        return terminal

    def ended_cleanly(self, terminal):
        self.assertEqual(terminal.finish(), 0, terminal.screen_text()[-2000:])
        output = terminal.screen_text()
        self.assertIn("RESTORED", output)
        self.assertNotIn("Traceback", output)
        self.assertNotIn("Exception", output)

    def test_keys_resize_and_quit(self):
        t = self.start("ok", 100, 34)
        t.expect("kettle")
        t.expect("busiestminute")
        t.send(b"\x1bOB")
        t.expect("kettle🎮·perminute")
        t.send(b"/")
        t.expect("filter:")
        t.send(b"zzz")
        t.expect("nodevicematches")
        t.send(b"\x1b")
        t.expect("kettle")
        t.send(b"\x1bOC")
        t.expect("hour")
        t.send(b"\x1bOC")
        t.expect("surprise")  # the unexpected exception reaches the header
        t.send(b"?")
        t.expect("Datanotes")
        t.send(b"\x1b")
        t.expect("Devices")
        t.send(b"s\x1bOD\x1bOD\x1bOD")
        t.expect("every5s")
        t.resize(30, 8)
        t.seen = len(t.output)
        t.expect("windowtoosmall")
        t.seen = len(t.output)
        t.resize(40, 10)
        t.expect("Devices")
        t.send(b"q")
        self.ended_cleanly(t)

    def test_ctrl_c(self):
        t = self.start("ok", 60, 16)
        t.expect("Devices")
        t.send(b"\x03")
        self.ended_cleanly(t)

    def test_quitting_does_not_wait_for_a_blocked_fetch(self):
        for keys in (b"q", b"\x03"):
            t = self.start("block", 92, 34)
            t.expect("loading")
            started = time.monotonic()
            t.send(keys)
            self.ended_cleanly(t)
            self.assertLess(time.monotonic() - started, 2)


if __name__ == "__main__":
    unittest.main()
