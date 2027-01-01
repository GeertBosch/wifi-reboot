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

    def test_sort_by_any_column(self):
        def rated(word, score):
            return {"speedRating": word.upper(), "speedText": word, "numericSpeedRating": score}

        devices = [(station("a", "ap2", name="Mixer"), rated("Great", 100)),
                   (station("b", "ap1", name="amp"), rated("Weak", 9)),
                   (station("c", "ap2", name="Kettle"), rated("OK", 40)),
                   (station("d", "ap1", name="Zither"), None),
                   ({**station("e", "ap1", name="Lamp"), "connectionType": "WIRED"}, None),
                   (station("f", "ap2", name="Drill"), rated("Weak", 21))]
        response = live(*[(s, n, 0) for n, (s, _) in enumerate(devices)])
        for entry, (_, speed_) in zip(response["stationMetrics"], devices):
            entry["speed"] = speed_
        state = new_state()
        state.add_live(response, BASE)
        gone = station("g", connected=False, name="Beacon")
        state.set_history("1h", history([(60, 9, 9)], [(gone, [(60, 9, 0)])]), BASE)
        orders = {"now": "fedcbga", "range": "gfedcba", "name": "bgfcead", "point": "dbfcaeg",
                  "rating": "acfbedg"}

        def check(width, *wanted, key="s"):
            for sort in wanted:
                state.press(key)
                heading = text(top.frame(state, width, 34, BASE)[1:2])
                self.assertEqual("".join(names(state)), orders[sort], (width, sort))
                self.assertRegex(heading, {"now": "now▾", "range": "1h▾", "rating": "rating▾"}.get(
                    sort, sort + "▴"))
                self.assertEqual(len(re.findall("[▾▴]", heading)), 1)

        top.frame(state, 100, 34, BASE)
        check(100, "range", "name", "point", "rating", "now")
        check(100, "rating", "point", "name", "range", "now", key="S")
        top.frame(state, 80, 34, BASE)  # no rating column
        check(80, "range", "name", "point", "now")
        top.frame(state, 60, 34, BASE)  # nor points
        check(60, "range", "name", "now", "range")
        state.press("left")  # live has no totals, but the choice is kept
        self.assertEqual((state.sorted_by(), state.sort), ("now", "range"))
        self.assertIn("now▾", text(top.frame(state, 100, 34, BASE)))
        state.press("s")
        self.assertEqual(state.sorted_by(), "name")

    def test_average_covers_only_the_last_30_seconds(self):
        self.state.add_live(live((self.a, 100, 0), (self.b, 0, 0)), BASE + 100)
        self.state.add_live(live((self.a, 100, 0)), BASE + 105)
        self.assertEqual(self.state.recent(), {"a": 100, "b": 0})

    def test_offline_devices_show_only_with_usage(self):
        self.state.add_live(live((self.b, 1, 1)), BASE + 5)
        rows = {r["id"]: r for r in self.state.rows()}
        self.assertEqual(sorted(rows), ["a", "b", "c"])
        self.assertEqual((rows["a"]["point"], rows["a"]["rating"]), ("offline", ("", "")))
        self.state.press("left")
        self.assertEqual(sorted(names(self.state)), ["a", "b", "c"])  # they just left
        self.state.add_live(live((self.b, 1, 1)), BASE + 5 + top.RECENT_CHANGE)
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
        self.state.add_live(live((self.b, 1, 1)), BASE + 5 + top.RECENT_CHANGE)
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

    def test_pages_move_the_list_along(self):
        state = full_state(40)
        top.frame(state, 100, 30, BASE)
        state.press("down")
        for forward, back in ((" ", "backspace"), ("pgdn", "pgup")):
            state.press(forward)
            top.frame(state, 100, 30, BASE)
            self.assertEqual(state.scroll, state.page)
            self.assertEqual(state.selected, names(state)[state.page])
            state.press(back)
            top.frame(state, 100, 30, BASE)
            self.assertEqual((state.selected, state.scroll), (names(state)[0], 0))
        for _ in range(20):
            state.press(" ")
        self.assertEqual(state.selected, names(state)[-1])
        self.assertEqual(state.scroll, len(names(state)) - state.page)
        for _ in range(20):
            state.press("backspace")
        self.assertEqual((state.selected, state.scroll), (None, 0))

    def test_click(self):
        state = full_state(40)
        top.frame(state, 100, 30, BASE)
        state.press("down")
        state.press(" ")
        lines = text(top.frame(state, 100, 30, BASE)).split("\n")
        for n in (3, 0, state.page - 1):
            row = state.rows()[state.scroll + n]
            line = top.FIRST_DEVICE + n
            self.assertIn(row["name"][:5], lines[line])
            state.press("click", line)
            self.assertEqual(state.selected, row["id"])
            self.assertIn("▶", text(top.frame(state, 100, 30, BASE)).split("\n")[line])
        for line in (0, 1, 3, top.FIRST_DEVICE + state.page, 29):  # not on a row
            state.press("click", line)
            self.assertEqual(state.selected, row["id"])
        self.assertIn("Internet", lines[top.INTERNET])
        state.press("click", top.INTERNET)
        self.assertIsNone(state.selected)
        state.filter = "d01"
        top.frame(state, 100, 30, BASE)
        state.press("click", top.FIRST_DEVICE + 1)  # below the only match
        self.assertIsNone(state.selected)

    def test_any_key_closes_the_help(self):
        for key in ("q", "?", "esc", "enter", "x", "s", "left", "click", "other"):
            for height in (20, 200):
                self.state.press("?")
                top.frame(self.state, 100, height, BASE)
                before = self.state.sort, self.state.range, self.state.selected
                self.assertFalse(self.state.press(key))
                self.assertFalse(self.state.help)
                self.assertEqual((self.state.sort, self.state.range, self.state.selected), before)

    def test_scrolling_the_help(self):
        self.state.press("?")
        first = top.frame(self.state, 100, 20, BASE)
        for forward, back in (("down", "up"), ("wheeldown", "wheelup"), (" ", "backspace"),
                              ("pgdn", "pgup"), ("end", "home")):
            self.state.press(forward)
            self.assertNotEqual(top.frame(self.state, 100, 20, BASE), first)
            self.state.press(back)
            self.assertEqual(top.frame(self.state, 100, 20, BASE), first)
        self.assertTrue(self.state.help)
        top.frame(self.state, 100, 200, BASE)  # everything fits
        self.state.press("wheeldown")
        self.assertTrue(self.state.help)
        self.state.press(" ")
        self.assertFalse(self.state.help)

    def test_typing_a_filter_selects_the_first_match(self):
        self.state.press("/")
        self.assertIsNone(self.state.selected)
        for key in "toaster":
            self.state.press(key)
            self.assertEqual(self.state.selected, names(self.state)[0])
        self.state.press("down")
        second = self.state.selected
        self.assertEqual(second, names(self.state)[1])
        self.state.press("enter")
        self.assertEqual(self.state.selected, second)
        self.state.press("/")
        for key in "zz":
            self.state.press(key)
        self.assertIsNone(self.state.selected)
        for _ in "zz":
            self.state.press("backspace")
        self.assertEqual(self.state.selected, names(self.state)[0])
        self.state.press("esc")  # the whole list is back, with the match still selected
        self.assertEqual(self.state.selected, names(self.state)[0])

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


class Restarting(unittest.TestCase):
    def setUp(self):
        self.state = top.State(POINTS, name_of, link_of, "ap1")
        self.state.add_live(live((station("a", "ap2"), 9, 0), (station("bb", "ap1"), 5, 0),
                                 (station("ccc", "ap9"), 1, 0)), BASE)
        gone = station("dddd", connected=False)
        self.state.set_history("1h", history([(60, 9, 9)], [(gone, [(60, 9, 0)])]), BASE)
        self.asked = []
        self.state.restart = self.asked.append

    def last(self, width=100, now=None):
        [(line, style)] = top.frame(self.state, width, 34, now)[-1]
        self.assertEqual(top.text_width(line), width)
        return line, style

    def test_only_y_restarts_the_point_of_the_device(self):
        self.state.selected = "a"
        for key in ("n", "esc", "enter", "r", "q", "down", " "):
            self.state.press("r")
            self.assertIn("Restart Greenhouse? Its 1 device disconnects.", self.last()[0])
            self.assertEqual(self.last()[1], "sel")
            self.assertFalse(self.state.press(key))
            self.assertEqual((self.asked, self.state.confirm, self.state.selected), ([], None, "a"))
        self.state.press("r")
        moved = station("a", "ap1")  # roaming meanwhile doesn't change what was asked
        self.state.add_live(live((moved, 9, 0)), BASE + 5)
        self.state.press("y")
        self.assertEqual(self.asked, ["ap2"])
        self.assertIn("Restarting Greenhouse…", self.last()[0])
        self.state.press("r")
        self.state.press("y")
        self.assertEqual(self.asked, ["ap2"])  # one at a time
        self.state.restarted("Greenhouse restarted\nand is back")
        self.assertIn("Greenhouse restarted and is back", self.last()[0])
        self.assertIn("r restart  ? ", self.last(now=time.time() + 60)[0])

    def test_nothing_to_restart(self):
        for selected, reason in ((None, "Select a device"), ("dddd", "offline"),
                                 ("ccc", "doesn't say")):
            self.state.selected = selected
            self.state.press("r")
            self.assertIn(reason, self.last()[0])
            self.state.press("y")
        self.state.selected, self.state.restart = "a", None
        self.state.press("r")
        self.assertIn("not available", self.last()[0])
        self.assertEqual(self.asked, [])

    def test_r_is_text_in_a_filter(self):
        for key in "/r":
            self.state.press(key)
        self.assertEqual((self.state.filter, self.state.confirm), ("r", None))

    def test_question_fits_and_warns_about_the_router(self):
        self.state.selected = "bb"
        self.state.press("r")
        for width in (40, 41, 50, 60, 76, 80, 100):
            line, _ = self.last(width)
            self.assertRegex(line, r"Restart Attic\?.*(offline|All).*(y/n|n no)")
        self.state.press("n")
        self.state.points = {"ap1": NASTY * 3}
        self.state.press("r")
        for width in (40, 80):
            self.assertRegex(self.last(width)[0], r"offline!? .*y/n|n no")

    def test_worker_reports_the_outcome(self):
        def fail(error):
            def restart(point):
                raise error
            return restart

        for restart, wanted in ((lambda point: f"{point} is back", "ap2 is back"),
                                (fail(OSError("no route")), "Restart failed: no route"),
                                (fail(KeyError("x")), "Restart failed: internal error: KeyError")):
            self.state.restarting = "ap2"
            top.restart_worker(self.state, "ap2", restart, (OSError,))
            self.assertIsNone(self.state.restarting)
            self.assertTrue(self.state.notice[0].startswith(wanted), self.state.notice)


class Pausing(unittest.TestCase):
    last = Restarting.last

    def setUp(self):
        self.state = top.State(POINTS, name_of, link_of, "ap1")
        held = {**station("bb"), "status": {"type": "STATION_MANUAL_PAUSE"}}
        self.state.add_live(live((station("a"), 9, 0), (held, 0, 0)), BASE)
        gone = station("dddd", connected=False)
        self.state.set_history("1h", history([(60, 9, 9)], [(gone, [(60, 9, 0)])]), BASE)
        self.asked = []
        self.state.pause = lambda i, on: self.asked.append((i, on))

    def test_only_y_pauses(self):
        self.state.selected = "a"
        for key in ("n", "esc", "enter", "p", "q", "down", " "):
            self.state.press("p")
            self.assertIn("Pause toaster-a? No internet until you unpause it.", self.last()[0])
            self.assertFalse(self.state.press(key))
            self.assertEqual((self.asked, self.state.confirm), ([], None))
        self.state.press("p")
        self.state.add_live(live(), BASE + 5)  # the device leaves meanwhile
        self.last()
        self.state.press("y")
        self.assertEqual(self.asked, [("a", True)])
        self.assertIn("Pausing toaster-a…", self.last()[0])
        self.state.press("p")
        self.assertIn("Still busy: Pausing toaster-a", self.last()[0])
        self.state.change_ended("toaster-a is paused.")
        self.assertIn("toaster-a is paused.", self.last()[0])
        self.assertIn("r restart  ? ", self.last(now=time.time() + 60)[0])

    def test_a_paused_device_is_unpaused(self):
        self.state.selected = "bb"
        self.state.press("p")
        self.assertRegex(self.last()[0], r"Unpause toaster-bb\?  y yes")
        self.state.press("y")
        self.assertEqual(self.asked, [("bb", False)])

    def test_nothing_to_pause(self):
        for selected, reason in ((None, "Select a device"), ("dddd", "offline")):
            self.state.selected = selected
            self.state.press("p")
            self.assertIn(reason, self.last()[0])
            self.state.press("y")
        self.state.selected, self.state.pause = "a", None
        self.state.press("p")
        self.assertIn("not available", self.last()[0])
        self.assertEqual(self.asked, [])

    def test_this_mac_is_refused_without_asking(self):
        self.state.is_self = lambda s: True
        self.state.selected = "a"
        self.state.press("p")
        self.assertIsNone(self.state.confirm)
        self.assertIn(top.NOT_SELF, self.last(80)[0])
        self.state.press("y")
        self.assertEqual(self.asked, [])
        self.assertLessEqual(len(f"2026-12-29 16:38:39 FAILED: {top.NOT_SELF}"), 80)
        self.state.selected = "bb"  # already paused, so p unpauses it
        self.state.press("p")
        self.assertEqual(self.state.confirm[0], "unpause")

    def test_question_fits(self):
        for name in ("tv", NASTY * 3):
            for i in ("a", "bb"):
                self.state.name = lambda s: name
                self.state.selected = i
                self.state.press("p")
                for width in (40, 41, 60, 80, 100):
                    self.assertRegex(self.last(width)[0], r"ause .*\?.*(y/n|n no)")
                self.state.press("n")

    def test_worker_reports_the_outcome(self):
        def refuse(i, on):
            raise OSError("no route")

        for on, pause, wanted in ((True, lambda i, on: f"{i} {on}", "a True"),
                                  (True, refuse, "Pause failed: no route"),
                                  (False, refuse, "Unpause failed: no route")):
            self.state.busy = "Pausing a"
            top.pause_worker(self.state, "a", on, pause, (OSError,))
            self.assertEqual((self.state.busy, self.state.notice[0]), ("", wanted))


class Renaming(unittest.TestCase):
    last = Restarting.last

    def setUp(self):
        self.state = top.State(POINTS, lambda s: s["friendlyName"], link_of, "ap1")
        self.device = {**station("a"), "friendlyName": "Kettle"}
        self.gone = {**station("dddd", connected=False), "friendlyName": "Unnamed device"}
        self.state.add_live(live((self.device, 9, 0)), BASE)
        self.state.set_history("1h", history([(60, 9, 9)], [(self.gone, [(60, 9, 0)]),
                                                            (self.device, [(60, 9, 0)])]), BASE)
        self.asked = []
        self.state.rename = lambda i, name: self.asked.append((i, name))
        self.state.selected = "a"

    def press(self, *keys):
        for key in keys:
            self.assertFalse(self.state.press(key))

    def test_typing_a_name(self):
        self.press("n")
        line, style = self.last()
        self.assertIn("Rename Kettle to: Kettle▏  Enter rename  Esc cancel", line)
        self.assertEqual(style, "sel")
        self.press("backspace", "q", "down", "", "p", " ", "é", " ")
        self.assertIn("to: Kettlqp é ▏", self.last()[0])
        self.assertEqual((self.state.selected, self.state.confirm), ("a", None))
        self.press("enter")
        self.assertEqual((self.asked, self.state.renaming), ([("a", "Kettlqp é")], None))
        self.assertIn("Renaming Kettle…", self.last()[0])
        for key in "np":  # one change at a time
            self.state.pause = self.fail
            self.press(key)
            self.assertIn("Still busy: Renaming Kettle", self.last()[0])
            self.assertEqual((self.state.renaming, self.state.confirm), (None, None))

    def test_cancel_and_empty_name(self):
        self.press("n", "x", "esc")
        self.assertEqual((self.asked, self.state.renaming), ([], None))
        self.state.selected = "dddd"  # offline, and without a name to start from
        self.press("n")
        self.assertIn("to: ▏  Enter automatic name", self.last()[0])
        self.press("enter")
        self.assertEqual(self.asked, [("dddd", "")])

    def test_nothing_to_rename(self):
        self.state.selected = None
        self.press("n")
        self.assertIn("Select a device", self.last()[0])
        self.state.selected, self.state.rename = "a", None
        self.press("n")
        self.assertIn("not available", self.last()[0])
        self.assertIsNone(self.state.renaming)

    def test_field_fits(self):
        self.press("n")
        for name in ("tv", NASTY * 3 + "end"):
            self.state.new_name = name
            for width in (40, 41, 60, 80, 100):
                self.assertIn(name[-2:] + "▏", self.last(width)[0])

    def test_worker_shows_the_new_name_at_once(self):
        def refuse(i, name):
            raise OSError("no route")

        self.state.busy = "Renaming Kettle"
        top.rename_worker(self.state, "a", "x", refuse, (OSError,))
        self.assertEqual((self.state.busy, self.state.notice[0]), ("", "Rename failed: no route"))
        self.state.add_live(live(), BASE + 5)  # it leaves, so it is in every kind of record
        top.rename_worker(self.state, "a", "Pot", lambda i, name: ("done", name), (OSError,))
        self.assertEqual(self.state.notice[0], "done")
        self.assertEqual(self.state.left["a"][1]["friendlyName"], "Pot")
        self.assertEqual(self.state.history["1h"]["stations"]["a"]["friendlyName"], "Pot")
        self.assertIn("Pot", [row["name"] for row in self.state.rows()])


class Drawing(unittest.TestCase):
    def test_scale_and_minimum_bar(self):
        for value, expected in ((0, 1), (1, 1), (1.2, 1.5), (7, 8), (81, 100), (450e6, 500e6),
                                (173e6, 200e6), (0.3, 0.3)):
            self.assertAlmostEqual(top.nice(value), expected)
        self.assertEqual(top.bar_height(0, 100, 32), 0)
        self.assertEqual(top.bar_height(1, 10**12, 32), 1)
        self.assertEqual(top.bar_height(100, 100, 32), 32)
        bars = top.histogram([0, 1, 10**9], 2, 1, 0, top.axis_amount, "down")
        self.assertEqual(bars[-1][1][0], " ▁█")

    def test_two_bars_in_a_column(self):
        bars = top.histogram([4, 3, 2, 1, 0, 1, 4], 2, 0.5, 0, top.axis_amount, "down")
        self.assertEqual([line[1][0] for line in bars], ["▙  ▌", "█▙▗▌"])
        for width in range(76, 200):  # the whole hour stays visible beside the details
            self.assertGreaterEqual((1 if width >= 114 else 2)
                                    * (width - 7 - top.AXIS - top.panel_width(width)), 60)
        self.assertEqual([top.panel_width(w) for w in (75, 76, 80, 100, 113, 114, 130, 200)],
                         [0, 28, 32, 50, 50, 36, 50, 50])

    def test_number_formats(self):
        self.assertEqual([top.rate(n) for n in (0, 999, 12_300, 2_700_000, 999_999)],
                         ["·", "<1k", "12k", "2.7M", "1.0M"])
        self.assertEqual([top.rate(n, "bps") for n in (999, 12_300, 2_700_000)],
                         ["<1 kbps", "12 kbps", "2.7 Mbps"])
        self.assertEqual([top.axis_rate(n) for n in (0, 500, 15_000, 2_000_000)],
                         ["0", "500", "15k", "2M"])
        self.assertEqual([top.axis_amount(n) for n in (500, 15_000)], ["500B", "15 kB"])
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
        sizes = [(w, h) for w in (1, 2, 15, 39, 40, 41, 55, 66, 73, 75, 76, 80, 90, 100, 105, 106, 200)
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
        wide = text(top.frame(state, 100, 34, BASE))
        self.assertIn(" rating ", wide)
        self.assertRegex(wide, r"↓ down .* total, max [\d.]+ MB \(\d+ kbps\) +│")
        self.assertIn("busiest minute", text(top.frame(state, 120, 34, BASE)))
        medium = text(top.frame(state, 80, 34, BASE))
        self.assertRegex(medium, r"↓ down .* total, max [\d.]+ MB( \(\d+ kbps\))? +│")
        self.assertNotIn(" rating ", medium)
        self.assertIn("Greenhouse", medium)
        self.assertNotIn("Greenhouse", text(top.frame(state, 60, 34, BASE)))
        self.assertEqual([top.split(h) for h in (34, 20, 19, 16, 15, 10)],
                         [(17, 4), (3, 4), (4, 3), (3, 2), (10, 0), (5, 0)])
        short = text(top.frame(state, 92, 12, BASE))
        self.assertNotIn("busiest", short)
        self.assertIn("[1h]", short)
        self.assertIn("window too small", text(top.frame(state, 39, 30, BASE)))

    def test_rate_of_the_busiest_period(self):
        state = new_state()
        for rng, seconds in (("1h", 60), ("24h", 3600), ("30d", 86400)):
            # 1.5 MB/s is 12 Mbps
            state.set_history(rng, history([(seconds, 1_500_000 * seconds, 0)]), BASE)
            state.range = rng
            down, up = (text([line]) for line in top.chart(state, 4, 80)[::5][:2])
            self.assertIn(f"busiest {top.PER[rng]} ", down)
            self.assertTrue(down.endswith("B (12.0 Mbps)"), down)
            self.assertNotIn("bps", up)
        for room, wanted in ((50, "max 130 GB (12.0 Mbps)"), (35, "max 130 GB")):
            self.assertTrue(text(top.chart(state, 4, room)[:1]).endswith(wanted))

    def test_device_details(self):
        s = {**station("a", "ap2"), "wirelessCap": "CAP_VHT", "numberOfRxSpatialStream": 2,
             "friendlyType": "Toaster", "dhcpHostname": "*****"}
        response = live((s, 1, 1))
        response["stationMetrics"][0]["speed"] = {
            "speedRating": "WEAK", "speedText": "Weak", "numericSpeedRating": 21}
        response["meshMetrics"] = [{"apId": "ap2", "speed": {
            "speedRating": "GREAT", "speedText": "Great", "numericSpeedRating": 97}}, {}, None]
        state = top.State(POINTS, name_of, link_of, "ap1")
        state.add_live(response, BASE)
        state.set_history("1h", history([(60, 5, 5)], [(s, [(60, 5, 5)])]), BASE)
        self.assertRegex(text(top.frame(state, 100, 34, BASE)), r"Greenhouse +… +1 ")
        state.set_speeds({}, BASE)
        self.assertRegex(text(top.frame(state, 100, 34, BASE)), r"Greenhouse +untested +1 ")
        state.set_speeds({"speedTestResults": [
            {"clientApId": "ap2", "timestamp": stamp(BASE - 9000), "receiveSpeedBps": "7000000"},
            {"clientApId": "ap2", "timestamp": stamp(BASE - 600), "receiveSpeedBps": "120367680"},
            {"clientApId": "ap2", "timestamp": stamp(BASE - 60), "receiveSpeedBps": "-8"},
            {"clientApId": "ap2"}, {}, None]}, BASE)
        screen = text(top.frame(state, 100, 34, BASE))
        self.assertRegex(screen, r"Attic +\(router\) +0 ")
        self.assertRegex(screen, r"Greenhouse +120 Mbps +10m +1 ")
        self.assertRegex(screen, r"point +to router +tested +up +devices")
        state.press("down")
        for size in ((100, 34), (80, 34)):
            screen = text(top.frame(state, *size, BASE))
            for wanted in ("device +Weak 21", "IP +10.0.0.1", "MAC +looking up", "to router +120 Mbps · 10m ago",
                           " 5 GHz · Wi-Fi 5 · 2 Rx", "type +Toaster"):
                self.assertRegex(screen, wanted)
            self.assertNotIn("streams", screen)
        for rated, width, wanted in (  # the link joins the rating if all of it fits
                ("OK 43", 40, ["device    OK 43 · 5 GHz · Wi-Fi 5 · 2 Rx"]),
                ("OK 43", 39, ["device    OK 43", "link      5 GHz · Wi-Fi 5 · 2 Rx"]),
                ("Great 100", 40, ["device    Great 100", "link      5 GHz · Wi-Fi 5 · 2 Rx"]),
                ("Great 100", 31, ["device    Great 100", "link      5 GHz · Wi-Fi 5"]),
                ("", 32, ["device    5 GHz · Wi-Fi 5 · 2 Rx"])):
            state.quality = {"a": (rated, "ok")} if rated else {}
            lines = text(top.device_details(state, s, True, width, BASE)).splitlines()
            self.assertEqual([t for t in lines if t.startswith(("device", "link"))], wanted)
        self.assertNotIn("hostname", screen)  # masked by Google
        self.assertNotIn("to router", text(top.frame(state, 75, 34, BASE)))
        state.set_macs(state.unknown_macs(0), {"10.0.0.1": ("00:11:22:33:44:55", "Acme")}, 0)
        self.assertRegex(text(top.frame(state, 80, 34, BASE)), "MAC +00:11:22:33:44:55 +│")
        state.add_live({}, BASE + 5)  # offline, but with usage in this hour
        self.assertRegex(text(top.frame(state, 100, 34, BASE)), "status +offline")

    def test_last_internet_speed_test(self):
        def result(down, up, ago=10800):
            return {"speedTestResults": [{"timestamp": stamp(BASE - ago),
                                          "receiveWanSpeedBps": down, "transmitWanSpeedBps": up}]}

        state = full_state()
        state.selected = None

        def line(width):
            shown = text(top.details(state, width, 7, BASE)[1:2])
            self.assertLessEqual(len(shown), width)
            return shown

        self.assertEqual(line(40), "speed     …")
        with self.assertRaises(ValueError):
            state.set_speed_test([], BASE)
        for response, wanted in (
                ({}, "untested"), ({"speedTestResults": [{}, None]}, "untested"),
                (result("808569856", "739299904"), "↓809 ↑739 Mbps · 3h ago"),
                (result("-8", "-8"), "test failed · 3h ago")):
            state.set_speed_test(response, BASE)
            self.assertEqual(line(40), f"speed     {wanted}")
        state.set_speed_test(result("9400000000", "9300000000", 600), BASE)
        self.assertEqual(line(28), "speed     ↓9400 ↑9300 Mbps")
        self.assertIn("↓9400 ↑9300 Mbps", text(top.frame(state, 100, 34, BASE)))
        state.press("down")
        self.assertNotIn("↓9400", text(top.frame(state, 100, 34, BASE)))

    def test_device_rating_is_at_most_100(self):
        for given, wanted in (("436", "Great 100"), ("100", "Great 100"), ("72", "Great 72")):
            self.assertEqual(top.rating({"speed": {
                "speedRating": "GREAT", "speedText": "Great", "numericSpeedRating": given}}),
                (wanted, "great"))

    def test_internet_rating(self):
        for extra, lost, wanted in ((-3, 0, "Great 100"), (10, 0, "Great 100"), (20, 0, "Great 85"),
                                    (30, 0, "Great 70"), (31, 0, "OK 69"), (100, 0, "OK 30"),
                                    (110, 0, "Weak 29"), (500, 0, "Weak 1"), (9999, 24, "Weak 1"),
                                    (6, 1, "Great 80"), (6, 2, "OK 50"), (6, 3, "Weak 29"),
                                    (6, 12, "Weak 1"), (6, 24, "Weak 1"), (65, 1, "OK 50"),
                                    (300, 2, "Weak 16")):
            self.assertEqual(top.internet_rating(top.ping_score(extra, lost)),
                             (wanted, top.RATINGS[wanted.split()[0].upper()]))
        before = 100
        for extra in range(-50, 2000):  # it never leaves the range, or rises with the delay
            now = int(top.internet_rating(top.ping_score(extra, 0))[0].split()[1])
            self.assertTrue(1 <= now <= before, extra)
            before = now

    def test_list_shows_the_weakest_connection(self):
        def rated(word, score):
            return {"speedRating": word.upper(), "speedText": word, "numericSpeedRating": score}

        wire = {"connectionType": "WIRED"}
        cases = ((station("a"), rated("Weak", 9), ("Weak 9", "weak")),
                 (station("b", "ap2"), rated("Great", 100), ("OK 48", "ok")),
                 (station("c", "ap2"), rated("Weak", 0), ("Weak", "weak")),
                 (station("d", "ap2"), rated("OK", 50), ("OK 48", "ok")),
                 ({**station("e", "ap2"), **wire}, None, ("wired", "")),
                 ({**station("f"), **wire}, None, ("wired", "")),
                 (station("g", "ap2"), None, ("", "")))
        response = live(*[(s, 1, 1) for s, _, _ in cases])
        for entry, (_, speed_, _) in zip(response["stationMetrics"], cases):
            entry["speed"] = speed_
        response["meshMetrics"] = [{"apId": "ap2", "speed": rated("OK", 48)}]
        state = new_state()
        state.add_live(response, BASE)
        self.assertEqual({r["id"]: r["rating"] for r in state.rows()},
                         {s["id"]: wanted for s, _, wanted in cases})
        line = next(x for x in top.frame(state, 100, 34, BASE) if "toaster-a" in text([x]))
        self.assertIn(("Weak 9    ", "weak"), line)

    def test_paused_devices(self):
        def pausing(end, kind="STATION_MANUAL_PAUSE"):
            return {"type": kind, "text": "Paused", **({"endTime": end} if end else {})}

        until = time.strftime("%H:%M", time.localtime(BASE + 1800))
        later = time.strftime("%b %d %H:%M", time.localtime(BASE + 3 * 86400))
        for status, wanted in (
                (pausing(stamp(BASE + 1800)), f"paused until {until}"),
                (pausing(stamp(BASE + 3 * 86400)), f"paused until {later}"),
                (pausing(None), "paused"), (pausing("1970-01-01T00:00:00Z"), "paused"),
                (pausing("x", "STATION_SCHEDULED_PAUSE"), "paused"),
                ({"type": "STATION_OFFLINE"}, ""), ({}, ""), (None, ""), ("PAUSE", "")):
            self.assertEqual(top.paused({"status": status}, BASE), wanted)

        state = new_state()
        state.add_live(live(({**station("a"), "status": pausing(stamp(BASE + 1800))}, 0, 0),
                            (station("bb"), 0, 0)), BASE)
        state.range = "live"
        for width in (40, 60, 80, 100):
            lines = top.frame(state, width, 34, BASE)
            marked = [text([x]) for x in lines if "paused" in text([x])]
            self.assertEqual(len(marked), 1, width)
            self.assertIn("toaster-a", marked[0])
        self.assertTrue(any(t.strip() == "paused" and style == "ok"
                            for line in lines for t, style in line))
        state.press("down")
        self.assertRegex(text(top.frame(state, 80, 34, BASE)), f"status +paused until {until}")

    def test_wired_devices_are_on_an_unknown_point(self):
        state = new_state()
        state.router, state.restart = "ap1", lambda point: self.fail("restarted")
        wired = {**station("a", "ap1"), "connectionType": "WIRED"}
        state.add_live(live((wired, 9, 9), (station("bb", "ap2"), 1, 1)), BASE)
        self.assertEqual({r["id"]: r["point"] for r in state.rows()},
                         {"a": "unknown", "bb": "Greenhouse"})
        counts = text(top.point_details(state, 36, 10, BASE))
        self.assertRegex(counts, r"Attic .* 0\n")
        self.assertRegex(counts, r"Greenhouse .* 1")
        state.set_points({"ap1": (9000, True), "ap2": (9000, False)}, BASE)
        state.set_points({"ap1": (9000, None)}, BASE)  # no answer: keep what is known
        for width in range(top.PANEL_MIN, top.PANEL_MAX + 1):
            lines = [text([x]) for x in top.point_details(state, width, 10, BASE)]
            self.assertTrue(lines[1].endswith("  0+wired"), lines[1])
            self.assertTrue(lines[2].endswith("  1"), lines[2])
            self.assertLessEqual(max(map(len, lines)), width)
        state.selected = "a"
        screen = text(top.details(state, 36, 10, BASE))
        self.assertRegex(screen, "point +unknown")
        self.assertNotIn("to router", screen)
        state.press("r")
        self.assertIsNone(state.confirm)
        self.assertIn("wired device", state.notice[0])

    def test_mac_lookups(self):
        state = new_state()
        state.add_live(live((station("a"), 1, 1), (station("bb"), 1, 1)), BASE)
        pairs = state.unknown_macs(5)
        self.assertEqual(pairs, [("a", "10.0.0.1"), ("bb", "10.0.0.2")])
        state.set_macs(pairs, {"10.0.0.1": ("00:11:22:33:44:55", "")}, 5)
        self.assertEqual(state.unknown_macs(6), [])
        self.assertEqual(state.unknown_macs(5 + top.LOOKUP_RETRY), pairs[1:])
        moved = {**station("a"), "ipAddress": "10.0.0.9"}
        state.add_live(live((moved, 1, 1)), BASE + 5)
        self.assertEqual(state.unknown_macs(7), [("a", "10.0.0.9")])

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
        self.assertRegex(text(top.frame(state, 92, 30, BASE + 2)).splitlines()[0],
                         r"^┌─ wifi-reboot top ─+ \d\d:\d\d:\d\d ─┐$")

    def test_network_name(self):
        state = new_state()
        state.set_history("1h", history([(60, 5, 5)]), BASE)
        for name in ("Home", "漢字 net", "x" * 32):
            state.network, shown = name, []
            for width in range(40, 130):
                line = text(top.frame(state, width, 30, BASE)[:1])
                self.assertEqual(top.text_width(line), width)
                before, found, after = line.partition(f"─ {name} ─")
                shown.append(bool(found))
                if found:
                    self.assertLessEqual(abs(top.text_width(before) - top.text_width(after)), 1)
            self.assertEqual(shown, sorted(shown))  # once there is room, it stays
            self.assertEqual((shown[0], shown[-1]), (False, True))
        state.fail("1h", "HTTP 503 " * 20)
        line = text(top.frame(state, 100, 30, BASE)[:1])
        self.assertIn("HTTP 503", line)
        self.assertNotIn("xx", line)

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
             lambda s: "wired", (OSError,), restart=lambda point: "QUUX", pause=lambda i, on: "ZYGOTE",
             rename=lambda i, name: (f"NAMED{name}", name),
             router="p", fetch_speeds=dict, fetch_speed_test=dict, measure=lambda point: [1, 1],
             fetch_device_speeds=dict, check_points=lambda: {"p": (300, None)},
             ping=lambda: (1.0, 7.0), fetch_status=dict)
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


class PointStatus(unittest.TestCase):
    def setUp(self):
        self.state = top.State(POINTS, name_of, link_of, "ap1")
        self.state.add_live(live((station("a", "ap2"), 1, 1)), BASE)
        self.state.set_history("1h", history([(60, 5, 5)]), BASE)

    def styles(self, wanted, width=100):
        """The styles in which a text is on screen, from top to bottom."""
        return [style for line in top.frame(self.state, width, 34, BASE)
                for text_, style in line if wanted in text_]

    def test_down_only_after_several_misses(self):
        answer = {"ap1": (9000, None)}
        self.state.set_points({**answer, "ap2": (9000, None)}, BASE)
        for wanted in (("2h", ""), ("2h", ""), ("down", "weak"), ("down", "weak")):
            self.state.set_points(answer, BASE)
            self.assertEqual(self.state.point_status("ap2", BASE), wanted)
        self.assertEqual(self.styles("Greenhouse"), ["weak", "weak"])  # the list and the points
        self.state.selected = "a"
        self.assertIn("Greenhouse · down", text(top.frame(self.state, 100, 34, BASE)))
        self.assertIn([("point     ", "dim"), ("Greenhouse", ""), (" · ", ""), ("down", "weak")],
                      top.details(self.state, 40, 11, BASE))
        self.state.set_points({**answer, "ap2": (60, None)}, BASE)  # it is back
        self.assertEqual(self.state.point_status("ap2", BASE), ("60s", "ok"))

    def test_uptime_in_the_list_of_points(self):
        self.state.set_points({"ap1": (400000, None), "ap2": (300, None)}, BASE)
        for width in range(top.PANEL_MIN, top.PANEL_MAX + 1):
            lines = top.point_details(self.state, width, 10, BASE)
            shown = [text([x]) for x in lines]
            self.assertLessEqual(max(map(len, shown)), width)
            if width < top.PANEL_UP:
                self.assertNotIn(" up ", shown[0])
                continue
            end = shown[0].index(" up ") + 3  # the values line up with the heading
            self.assertEqual([x[:end].split()[-1] for x in shown[1:]], ["4d", "5m"])
            self.assertIn(("   5m", "ok"), lines[2])
        for _ in range(top.MISSES):
            self.state.set_points({"ap1": (400000, None)}, BASE)
        self.assertIn((" down", "weak"), top.point_details(self.state, 50, 10, BASE)[2])

    def test_not_known_away_from_the_network(self):
        self.assertEqual(self.state.point_status("ap2", BASE), ("", ""))
        self.state.set_points({"ap1": (9000, None), "ap2": (60, None)}, BASE)
        for _ in range(top.MISSES):
            self.state.set_points({}, BASE)
        for point in ("ap1", "ap2", "gone", None):
            self.assertEqual(self.state.point_status(point, BASE), ("", ""))
        self.assertEqual(self.styles("Greenhouse"), ["", ""])

    def test_recent_start_and_older_tests(self):
        def result(i, ago):
            return {i: "ap2", "timestamp": stamp(BASE - ago), "receiveSpeedBps": "90000000"}

        self.state.set_device_speeds({"stationResults": [
            {**result("apId", 400), "stationId": "a", "throughputBps": "526000000"}]}, BASE)
        self.state.set_speeds({"speedTestResults": [result("clientApId", 200)]}, BASE)
        # The point stands out for the device until a test shows that it is really there.
        for uptime, point, on, device, router in (
                (300, "ok", "ok", "ok", ""), (100, "ok", "ok", "ok", "ok"),
                (1799, "ok", "", "", ""), (1800, "", "", "", "")):
            self.state.set_points({"ap1": (9000, None), "ap2": (uptime, None)}, BASE)
            self.state.selected = None
            self.assertEqual(self.styles("Greenhouse"), [on, point])
            self.assertEqual(self.styles("90 Mbps"), [router])
            self.state.selected = "a"
            self.assertEqual(self.styles(" uptime"), [on])
            self.assertEqual(self.styles("526 Mbps"), [device])
            self.assertEqual(self.styles("90 Mbps"), [router])
        for ap, tested, missed, wanted in (("ap2", 50, 0, ""), ("ap1", 50, 0, "ok"),
                                           ("ap2", 70, 0, "ok"), ("ap2", 50, 3, "weak")):
            self.state.booted["ap2"], self.state.missed["ap2"] = BASE - 60, missed
            self.state.device_speeds = {"a": (ap, 5e6, BASE - tested)}
            self.assertEqual(self.state.device_point_status("a", "ap2", BASE)[1], wanted)
        self.state.set_points({"ap1": (9000, None), "ap2": (1800, None)}, BASE)
        self.assertIn("Greenhouse · 30m uptime", text(top.frame(self.state, 100, 34, BASE)))
        self.state.points = {**POINTS, "ap2": "Greenhouse at the back of the garden"}
        for width in range(76, 101):  # the name gives way to the uptime
            self.assertRegex(text(top.frame(self.state, width, 34, BASE)), r"point +Green.*… · up 30m +│")


class InternetCondition(unittest.TestCase):
    def setUp(self):
        self.state = top.State(POINTS, name_of, link_of, "ap1")

    def ping(self, *results, every=5):
        """Replace the pings by these rounds, the last one at BASE."""
        self.state.pings.clear()
        for n, result in enumerate(results, 1 - len(results)):
            self.state.add_ping(result, BASE + n * every)

    def check(self, up, rating, description, now=BASE):
        found = self.state.internet(now)
        self.assertEqual((found[0], found[1][0], found[2][0]), (up, rating, description))

    def row(self):
        return top.frame(self.state, 100, 34, BASE)[top.INTERNET]

    def test_delay_beyond_the_router(self):
        self.ping((4, 10), (4, 10))
        self.check(None, "", "measuring…")
        self.ping((4, 10), (4, 300), (5, 10), (4, 10))  # a spike doesn't matter
        self.check(True, "Great 100", "10 ms · 0% loss")
        self.assertRegex(text([self.row()]), "Internet +online +Great 100 ")
        self.ping(*[(18, 15)] * 24)  # Wi-Fi varies more than the internet adds
        self.check(True, "Great 100", "15 ms · 0% loss")
        self.assertEqual(len(self.state.pings), 24)
        self.check(None, "", "…", BASE + top.PING_SECONDS)  # such as after sleep

    def test_loss_counts_only_if_the_router_answers(self):
        good, lost, unfair = (4, 10), (4, None), (None, None)
        self.ping(*[good] * 20, lost, lost, lost, good)
        self.check(True, "Weak 29", "10 ms · 12% loss")
        self.ping(*[good] * 18, *[unfair] * 6)
        self.check(True, "Great 100", "10 ms · 0% loss")
        self.ping(*[good] * 17, *[unfair] * 7)
        self.check(None, "", "Mac's link is poor")
        for result in (unfair, (80, 90)):
            self.ping(*[result] * 24)
            self.check(None, "", "Mac's link is poor")

    def test_down_only_if_google_cannot_be_reached_either(self):
        self.state.add_live(live((station("a"), 1, 1)), BASE - 60)
        self.ping(*[(4, 10)] * 20, (4, None), (4, None))
        self.assertTrue(self.state.internet(BASE)[0])
        self.ping(*[(4, 10)] * 5, *[(4, None)] * 3)
        self.check(False, "", "down · no replies")
        self.state.selected = "a"  # the selected row has no colors
        self.assertIn("down", [part.strip() for part, style in self.row() if style == "weak"])
        self.state.selected = None
        self.assertIn(("down · no replies", "weak"), top.details(self.state, 40, 11, BASE)[0])
        self.state.add_live(live(), BASE - 1)
        self.assertEqual(self.state.internet(BASE)[1][1], "weak")  # lossy, but not down
        self.ping(*[(4, None)] * 24)
        self.check(None, "", "no ping replies")

    def test_lowest_of_the_pings_and_the_last_speed_test(self):
        self.ping(*[(4, 10)] * 5)
        for down, up, wanted in ((809, 739, "Great 100"), (500, 50, "Great 100"), (300, 739, "Great 70"),
                                 (299, 739, "Great 70"), (290, 739, "OK 69"), (809, 30, "Great 70"),
                                 (30, 50, "OK 30"), (809, 3, "OK 30"), (809, 2, "Weak 20"),
                                 (1, 1, "Weak 2"), (0, 0, "Great 100"), (-1, -1, "Great 100")):
            self.state.speed_test = (down * 1e6, up * 1e6, BASE - 90 * 86400)
            self.check(True, wanted, "10 ms · 0% loss")
        self.state.speed_test = (809e6, 2e6, BASE)  # only what lowers the rating stands out
        lines = top.details(self.state, 40, 11, BASE)
        self.assertIn(("10 ms · 0% loss", "great"), lines[0])
        self.assertEqual(lines[1][1:4], [("↓809", "down"), (" ", ""), ("↑2", "weak")])
        self.ping(*[(4, 400)] * 5)
        self.state.speed_test = (809e6, 739e6, BASE)
        self.check(True, "Weak 9", "400 ms · 0% loss")
        self.state.add_ping(None, BASE)  # elsewhere, an old test alone says too little
        self.check(None, "", "…")

    def test_while_busy(self):
        self.state.add_live(live(net=(18_000_000, 0)), BASE)
        self.ping(*[(4, 200)] * 5)
        self.check(True, "Weak 23", "200 ms · 0% loss")
        self.state.speed_test = (30e6, 5e6, BASE)
        self.check(True, "Weak 23", "200 ms · 0% loss · while busy")
        self.state.speed_test = (100e6, 5e6, BASE)
        self.check(True, "Weak 23", "200 ms · 0% loss")
        for width in range(top.PANEL_MIN, top.PANEL_MAX + 1):
            self.assertLessEqual(len(text(top.details(self.state, width, 11, BASE)[:1])), width)

    def test_what_google_says_away_from_home(self):
        def status(wan, *points):
            return {"wanConnectionStatus": wan,
                    "apStatuses": [{"apId": i, "apState": s} for i, s in points] + [{}, None]}

        self.ping(*[(4, 10)] * 5)
        self.state.add_ping(None, BASE)  # left home
        self.check(None, "", "…")
        with self.assertRaises(ValueError):
            self.state.set_status([], BASE)
        self.state.set_status(status("WAN_ONLINE", ("ap1", "AP_ONLINE"), ("ap2", "AP_OFFLINE")), BASE)
        self.check(True, "", "online, per Google")
        self.check(None, "", "…", BASE + 60)  # too old
        for _ in range(top.MISSES):
            self.state.set_points({}, BASE)
        self.assertEqual([self.state.point_status(i, BASE) for i in ("ap1", "ap2")],
                         [("", ""), ("down", "weak")])
        self.state.set_points({"ap1": (9000, None), "ap2": (9000, None)}, BASE)
        self.assertEqual(self.state.point_status("ap2", BASE), ("2h", ""))  # it answers here
        self.state.set_status(status("WAN_OFFLINE"), BASE)
        self.check(False, "", "down, per Google")
        for word in (None, "WAN_UNKNOWN", "NOT_ONLINE_YET", 7):
            self.state.set_status(status(word), BASE)
            self.check(None, "", "…")


class Changes(unittest.TestCase):
    def setUp(self):
        self.state = top.State(POINTS, name_of, link_of, "ap1")
        self.state.range = "live"
        self.a, self.b = station("a"), station("b", "ap2")
        self.add(0, self.a, self.b)

    def add(self, t, *devices):
        self.state.add_live(live(*((s, 1, 1) for s in devices)), BASE + t)

    def styles(self, name, t):
        """The styles of a device's name and point in the list; None if it isn't there."""
        for line in top.frame(self.state, 100, 34, BASE + t):
            if len(line) > 2 and name in line[1][0]:
                return line[1][1], line[2][1]

    def test_nothing_stands_out_at_the_start_or_after_a_gap(self):
        self.assertEqual(self.styles("toaster-a", 0), ("", ""))
        self.add(top.RECENT_CHANGE, station("a", "ap2"), station("new"))
        self.assertEqual(self.styles("toaster-a", 60), ("", ""))
        self.assertEqual(self.styles("toaster-new", 60), ("", ""))
        self.assertIsNone(self.styles("toaster-b", 60))

    def test_joined(self):
        for offline in ((), (station("new", connected=False),)):  # listed before, or not
            self.setUp()
            self.add(5, self.a, self.b, *offline)
            self.add(10, self.a, self.b, station("new"))
            self.assertEqual(self.styles("toaster-new", 69), ("great", ""))
            self.assertEqual(self.styles("toaster-new", 70), ("", ""))
            self.assertEqual(self.styles("toaster-a", 10), ("", ""))

    def test_left(self):
        for offline in ((), (station("b", "ap2", False),)):  # still listed, or not
            self.setUp()
            self.add(5, self.a, *offline)
            self.assertEqual(self.styles("toaster-b", 5), ("left", "left"))
            self.add(50, self.a, *offline)
            self.assertEqual(self.styles("toaster-b", 64), ("left", "left"))
            self.add(65, self.a, *offline)
            self.assertIsNone(self.styles("toaster-b", 65))
        self.setUp()
        self.add(5, self.a)
        self.state.selected = "b"
        self.assertEqual(self.styles("toaster-b", 5), ("sel", "sel"))
        self.assertIn([("status    ", "dim"), ("offline", "left")],
                      top.details(self.state, 40, 11, BASE + 5))
        self.add(10, self.a, self.b)
        self.state.selected = None
        self.assertEqual(self.styles("toaster-b", 10), ("great", ""))
        self.add(15, self.a)
        self.assertEqual(self.styles("toaster-b", 15), ("left", "left"))

    def test_moved(self):
        moved = station("a", "ap2")
        self.add(5, moved, self.b)
        self.assertEqual(self.styles("toaster-a", 64), ("", "great"))
        self.assertEqual(self.styles("toaster-a", 65), ("", ""))
        self.state.selected = "a"
        self.assertIn([("point     ", "dim"), ("Greenhouse", "great"), ("", ""), ("", "")],
                      top.details(self.state, 40, 11, BASE + 5))
        self.state.selected = None
        self.state.set_points({"ap1": (9000, None), "ap2": (60, None)}, BASE + 5)
        self.assertEqual(self.styles("toaster-a", 5), ("", "great"))
        self.assertEqual(self.styles("toaster-b", 5), ("", "ok"))
        self.state.missed["ap2"] = top.MISSES
        self.assertEqual(self.styles("toaster-a", 5), ("", "weak"))

    def test_moved_while_briefly_offline_or_to_a_cable(self):
        self.add(5, self.b)
        self.add(10, station("a", "ap2"), self.b)
        self.assertEqual(self.styles("toaster-a", 10), ("great", "great"))
        self.add(15, station("a", "ap2"), {**self.b, "connectionType": "WIRED"})
        self.assertEqual(self.styles("toaster-b", 74), ("", "left"))
        self.assertEqual(self.styles("toaster-b", 75), ("", ""))
        self.state.selected = "b"
        self.assertIn([("point     ", "dim"), ("unknown", "left"), ("", ""), ("", "")],
                      top.details(self.state, 40, 11, BASE + 15))

    def test_no_move_while_the_band_is_unknown(self):
        self.state.link = lambda s: s.get("band", "5 GHz")
        between = {**station("b"), "band": "?"}
        self.add(5, self.a, between)  # on the main router, for a moment
        self.assertEqual(self.styles("toaster-b", 5), ("", ""))
        self.add(10, self.a, self.b)
        self.assertEqual(self.styles("toaster-b", 10), ("", ""))
        self.add(15, self.a, between)
        self.add(20, self.a, station("b"))
        self.assertEqual(self.styles("toaster-b", 20), ("", "great"))

    def test_offline_for_longer_is_dim(self):
        self.state.range = "1h"
        self.state.set_history("1h", history([(60, 5, 5)], [(self.b, [(60, 5, 5)])]), BASE)
        self.add(5, self.a)
        self.assertEqual(self.styles("toaster-b", 64), ("left", "left"))
        self.assertEqual(self.styles("toaster-b", 65), ("dim", "dim"))

    def test_how_long_a_device_has_been_offline(self):
        def point(after):
            lines = text(top.frame(self.state, 100, 34, BASE + after)).splitlines()
            return next(re.search(r"offline( \d+\w)?|Greenhouse", line)[0]
                        for line in lines if "toaster-b" in line)

        def listed(**fields):
            self.state.set_history("1h", history([(60, 5, 5)], [
                ({**station("b", "ap2", False), **fields}, [(60, 5, 5)])]), BASE)

        self.state.range = "1h"
        self.state.seen.clear()  # b has not been online since top started
        self.add(1, self.a)
        for fields, wanted in (({"lastSeen": stamp(BASE - 3 * 3600)}, "offline 3h"),
                               ({"lastSeen": stamp(BASE - 26 * 86400)}, "offline 26d"),
                               ({"lastSeen": "1970-01-01T00:00:00Z"}, "offline"),
                               ({}, "offline")):
            listed(**fields)
            self.assertEqual(point(5), wanted)
        listed(lastSeen=stamp(BASE - 3 * 3600))
        self.add(10, self.a, self.b)
        self.assertEqual(point(10), "Greenhouse")
        self.add(15, self.a)  # Google's record is now from before it was online
        self.assertEqual(point(310), "offline 5m")
        listed(lastSeen=stamp(BASE + 70))  # it was back while top had no data
        self.assertEqual(point(310), "offline 4m")
        self.state.selected = "b"
        self.assertIn(time.strftime("last seen %b %d %H:%M", time.localtime(BASE + 70)),
                      text(top.details(self.state, 40, 11, BASE + 310)))


class SpeedTests(unittest.TestCase):
    def setUp(self):
        self.state = top.State({"ap1": "Zolder", "ap2": "Greenhouse", "ap3": "Barn"},
                               name_of, link_of, "ap1")
        self.state.add_live(live((station("a", "ap2"), 1, 1)), BASE)
        self.started = []
        self.state.test = self.started.append

    def label(self, now=BASE, width=100):
        """What the border says below the details."""
        line = self.last_line(width, now)
        return line.partition("┴─ ")[2].rstrip("─┘").strip()

    def last_line(self, width=100, now=BASE):
        line = text(top.frame(self.state, width, 34, now)[-1:])
        self.assertEqual(len(line), width)
        return line

    def test_when_it_starts(self):
        for width in range(66, 120):
            above, last = text(top.frame(self.state, width, 34, BASE)).splitlines()[-9::8]
            self.assertIn("p pause  r restart  ? ", last)
            self.assertEqual("┴─ t test ─" in last, top.panel_width(width) > 0, last)
            if "t test" in last:
                self.assertEqual(last.index("┴"), above.rindex("│", 0, -1))
        room = top.keys_room(self.state, 100)
        for length in (room, room + 1):
            self.state.tell("x" * length, BASE)
            self.assertIn("x" * length, self.last_line(100))
            self.assertEqual("t test" in self.last_line(100), length == room)
        self.state.notice = ("", 0)
        top.frame(self.state, 60, 20, BASE)
        self.state.press("t")  # no room for the details
        self.assertIn("Enlarge", self.state.notice[0])
        top.frame(self.state, 100, 34, BASE)
        self.state.restarting = "ap2"
        self.state.press("t")
        self.assertIn("Still restarting", self.state.notice[0])
        self.assertEqual(self.started, [])
        self.state.restarting = None
        self.state.press("t")
        self.assertEqual(self.label(), "starting tests…")
        self.state.press("t")
        self.assertIn("Still testing", self.state.notice[0])
        self.assertEqual(self.started, [[None, "ap3", "ap2"]])

    def test_a_device_tests_itself_and_its_point(self):
        devices = [station("a", "ap2"), station("bb", "ap1"), station("ccc", "gone"),
                   {**station("dddd", "ap1"), "connectionType": "WIRED"},
                   station("eeeee", "ap2", connected=False)]
        self.state.add_live(live(*[(d, 1, 1) for d in devices]), BASE)
        top.frame(self.state, 100, 34, BASE)
        for selected, wanted in (("ccc", "which point this"), ("dddd", "wired device"), ("eeeee", "offline")):
            self.state.selected, self.state.notice = selected, ("", 0)
            self.assertNotIn("t test", self.last_line())
            self.state.press("t")
            self.assertIn(wanted, self.state.notice[0])
        self.assertEqual(self.started, [])
        self.state.selected, self.state.notice = "a", ("", 0)
        self.assertEqual(self.label(), "t test")
        self.state.press("t")
        self.assertEqual(self.started, [["a", "ap2"]])
        now, seen = int(time.time()), []
        result = {"stationId": "a", "apId": "ap2", "timestamp": stamp(now),
                  "throughputBps": "526487936"}
        top.test_worker(self.state, ["a", "ap2"], lambda i: seen.append((i, self.label())),
                        {"speeds": dict, "device speeds": lambda: {"stationResults": [result]}},
                        (OSError,))
        self.assertEqual(seen, [("a", "testing 1/2: toaster-a…"),
                                ("ap2", "testing 2/2: Greenhouse…")])
        self.assertEqual(self.label(now), "tests done")
        self.assertRegex(text(top.frame(self.state, 100, 34, now)), "to device +526 Mbps · ")
        self.state.testing, self.state.selected = False, "bb"  # on the main router
        self.state.press("t")
        self.assertEqual(self.started[1:], [["bb"]])

    def test_a_failed_device_test_skips_its_point(self):
        def measure(target):
            tested.append(target)
            raise OSError("no new result")

        tested = []
        self.state.testing = True
        top.test_worker(self.state, ["a", "ap2"], measure,
                        {"speeds": dict, "device speeds": dict}, (OSError,))
        self.assertEqual(tested, ["a"])
        self.assertFalse(self.state.testing)
        self.assertEqual(self.label(time.time()), "failed: toaster-a")
        self.assertIn("no new result", self.state.notice[0])

    def test_device_speeds(self):
        def result(ago, bps, i="a", ap="ap2"):
            return {"stationId": i, "apId": ap, "timestamp": stamp(BASE - ago),
                    "throughputBps": bps}

        a = station("a", "ap2")
        for results, wanted in (
                ([], ""), ([{}, None, {"stationId": "a"}], ""), ([result(60, "9", "b")], ""),
                ([result(60, "90000000", ap="ap1")], ""),  # it was on another point then
                ([result(600, "538722")], "0.5 Mbps · 10m ago"),
                ([result(600, "9960000"), result(900, "5")], "10 Mbps · 10m ago"),
                ([result(600, "23160778"), result(60, "-8")], "23 Mbps · 10m ago")):
            self.state.set_device_speeds({"stationResults": results}, BASE)
            self.assertEqual(self.state.to_device(a, BASE), (wanted, ""))
        with self.assertRaises(ValueError):
            self.state.set_device_speeds([], BASE)

    def test_results_and_status_appear_as_they_arrive(self):
        now, seen, results = int(time.time()), [], []

        def measure(point):
            screen = text(top.details(self.state, 40, 11, now))
            seen.append((point, self.label(now), "↓800" in screen,
                         "90 Mbps" in screen))
            self.assertNotIn("testing", screen)
            if point == "ap2":
                raise OSError("aborted")
            if point:
                results.append({"clientApId": point, "timestamp": stamp(now),
                                "receiveSpeedBps": "90000000"})
            return [1]

        refresh = {"speeds": lambda: {"speedTestResults": results},
                   "speed test": lambda: {"speedTestResults": [
                       {"timestamp": stamp(now), "receiveWanSpeedBps": "800000000",
                        "transmitWanSpeedBps": "700000000"}]}}
        self.state.testing = True
        top.test_worker(self.state, [None, "ap3", "ap2"], measure, refresh, (OSError,))
        self.assertEqual(seen, [(None, "testing 1/3: internet…", False, False),
                                ("ap3", "testing 2/3: Barn…", True, False),
                                ("ap2", "testing 3/3: Greenhouse…", True, True)])
        self.assertFalse(self.state.testing)
        self.assertEqual(self.label(now), "failed: Greenhouse")
        self.assertEqual(self.state.notice[0], "Testing Greenhouse failed: aborted")
        self.assertEqual(self.label(now + 99), "t test")

    def test_failing_to_fetch_a_result_does_not_stop_the_tests(self):
        def refuse():
            raise OSError("offline")

        points = []
        top.test_worker(self.state, [None, "ap3", "ap2"], lambda p: points.append(p) or [1],
                        {"speeds": refuse, "speed test": refuse}, (OSError,))
        self.assertEqual(points, [None, "ap3", "ap2"])
        self.assertEqual(self.label(time.time()), "tests done")

    def test_status_beside_a_long_message(self):
        self.state.set_test_status("failed: " + "Greenhouse, " * 9)
        self.state.tell("x" * 200, BASE)
        for width in (76, 90, 100, 120):  # last_line checks that it fits
            line = self.last_line(width)
            self.assertIn("xx… ", line)
            self.assertRegex(line, r"┴─ failed: Greenhouse.*… ─┘$")
        self.state.selected = "a"
        self.state.press("r")  # not available, so there is still no question
        self.state.confirm = "restart", "ap2", "Greenhouse"
        self.assertNotIn("failed", self.last_line())


class InATerminal(unittest.TestCase):
    def start(self, mode, width, height):
        terminal = Terminal(mode, width, height)
        self.addCleanup(terminal.close)
        return terminal

    def ended_cleanly(self, terminal):
        self.assertEqual(terminal.finish(), 0, terminal.screen_text()[-2000:])
        output = terminal.screen_text()
        self.assertIn("RESTORED", output)
        self.assertGreater(terminal.output.rfind(b"\x1b[?1000l"),
                           terminal.output.rfind(b"\x1b[?1000h"))  # the mouse is released
        self.assertNotIn("Traceback", output)
        self.assertNotIn("Exception", output)

    def test_keys_resize_and_quit(self):
        t = self.start("ok", 100, 34)
        t.expect("kettle")
        t.expect("busiestminute")
        t.expect("ttest")
        t.send(b"t")
        t.expect("testdone")
        t.send(b"\x1bOB")
        t.expect("kettle🎮·perminute")
        t.expect("Attic·5muptime")
        t.send(b"r")
        t.expect("RestartAttic?")
        t.send(b"y")
        t.expect("QUUX")
        t.send(b"p")
        t.expect("Pausekettle")
        t.send(b"y")
        t.expect("ZYGOTE")
        t.send(b"n")
        t.expect("Renamekettle")
        t.send(b"q\xc3\xa9\r")
        t.expect("NAMEDqé")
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
        t.expect("Instead")
        t.send(b"q")
        t.expect("Devices")
        for keys, wanted in ((b"\x1b[M !%\x1b[M#!%", "uptime"),  # press and release
                             (b"\x1b[M !#\x1b[M#!#", "untested"),
                             (b"\x1b[Ma!!", "uptime"), (b"\x1b[M`!!", "untested"),  # the wheel
                             (b"\x06", "uptime"), (b"\x02", "untested")):
            t.send(keys)
            t.expect(wanted)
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
