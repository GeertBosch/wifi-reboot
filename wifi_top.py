"""The full-screen internet usage display behind `wifi-reboot top`.

Everything up to "Terminal" is pure: State holds the data and the view settings,
press() applies a key and frame() lays the screen out as lines of (text, style)
segments. Only the code after that touches curses.
"""
import curses
import locale
import math
import os
import textwrap
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime, timezone
from statistics import median

RANGES = ("live", "1h", "24h", "30d")
BUCKET = {"1h": 60, "24h": 3600, "30d": 86400}  # seconds
SPAN = {"1h": 3600, "24h": 86400, "30d": 30 * 86400}
PER = {"1h": "minute", "24h": "hour", "30d": "day"}
PER_SECONDS = {"1h": 60, "24h": 3600, "30d": 86400}
INTERVAL = {"live": 5, "1h": 60, "24h": 600, "30d": 600,  # seconds between fetches
            "speeds": 60, "speed test": 60, "device speeds": 60, "points": 5,
            "pings": 5, "status": 15}
SORTS = ("name", "point", "rating", "now", "range")  # the columns, left to right
MAX_SAMPLES = 720
SORT_SECONDS = 30
MIN_WIDTH, MIN_HEIGHT = 40, 10
INTERNET, FIRST_DEVICE = 2, 4  # lines of the screen, counted from 0
BLOCKS = " ▁▂▃▄▅▆▇█"
QUARTERS = (" ▗▐", "▖▄▟", "▌▙█")  # by the height of the left and the right half, 0 to 2
BARS = {"live": 60, "1h": 60, "24h": 24, "30d": 30}  # bars that should fit in a chart
AXIS = 11  # columns left of the bars
PANEL_MIN, PANEL_MAX = 28, 50  # width of the details beside the charts
PANEL_FAIR = 36  # what the details keep before the charts get a column for every bar
PANEL_UP = 36  # from this width, the list of points shows how long they have been up
PANEL_AGED = 45  # from this width, it also shows how old the speeds are
MISSES = 3  # failed checks in a row before a point counts as down; busy ones can miss one
RECENT_BOOT = 1800  # seconds; Google can list devices on the wrong point for this long
RECENT_CHANGE = 60  # seconds that a device that joined, left or moved stands out
LOOKUP_RETRY = 600  # seconds before pinging a device without a known MAC again
WIFI = {"CAP_LEGACY": "Wi-Fi 1–3", "CAP_HT": "Wi-Fi 4", "CAP_VHT": "Wi-Fi 5",
        "CAP_HE": "Wi-Fi 6", "CAP_EHT": "Wi-Fi 7"}
RATINGS = {"WEAK": "weak", "OK": "ok", "GREAT": "great"}  # Google's word -> style, worst first
INTERNET_RATINGS = (("Great", 70), ("OK", 30), ("Weak", 1))  # the lowest score for each
DELAY_SCORES = ((10, 100), (30, 70), (100, 30), (500, 1))  # (ms of extra delay, score)
LOSS_SCORES = ((0, 100), (1, 80), (2, 50), (3, 29), (12, 1))  # (pings lost of about 24, score)
DOWN_SCORES = ((0, 1), (30, 30), (300, 70), (500, 100))  # (Mbps in the last speed test, score)
UP_SCORES = ((0, 1), (3, 30), (30, 70), (50, 100))
PING_SECONDS = 120  # how long a ping counts for the rating of the internet connection
ROUTER_SLOW = 50  # ms; if the router itself takes this long, pings say little about the internet
BUSY = 20e6  # bits per second that count as busy if the speed of the connection isn't known
KEYS = ("↑↓ select  ←→ range  s sort  / find  n rename  p pause  r restart  ? help  q quit",
        "↑↓ ←→  s sort  / find  n rename  p pause  r restart  ? help  q quit",
        "↑↓ select  ←→ range  s sort  / find  p pause  r restart  ? help  q quit",
        "↑↓ ←→  s sort  / find  p pause  r restart  ? help  q quit",
        "s sort  / find  p pause  r restart  ? help  q quit",
        "s sort  / find  p pause  r restart  ? q",
        "↑↓ ←→ s / n p r  ? help  q quit")  # the first that fits
NOT_SELF = "Can't pause this Mac from here; use Google Home"
NOTICE_SECONDS = 30  # how long the result of a restart, pause, rename or test stays on screen
HELP = (
    "↑ ↓ or k j       select; or click. Home and End go to the top and bottom",
    "Space ^F PgDn    a page down",
    "Bksp ^B PgUp     a page up; Bksp is Backspace",
    "← →              change range: live, 1h, 24h, 30d",
    "s S              sort by the next or previous column, marked ▾ or ▴",
    "/                filter by name, point or IP, and select the first match; Enter keeps, "
    "Esc clears",
    "n                rename the device, as in Google Home; Enter renames, Esc cancels, and "
    "an empty name brings back the automatic one",
    "p                pause or unpause the internet access of the device; asks first",
    "r                restart the point of the selected device; asks first",
    "t                test the speed from its point to the selected device, and between the "
    "main router and that point; with Internet selected, test the internet connection and "
    "every point, which takes a few minutes and briefly uses the full connection",
    "?                this help; any key that doesn't scroll closes it",
    "q or Ctrl-C      quit",
    "",
    "Sorting by rating puts the strongest connection first. Sorting by rate or total adds "
    "download and upload.",
    "",
    "Instead of a rate, paused marks a device whose internet access is paused, here or in "
    "Google Home. A pause started here lasts until you unpause the device.",
    "",
    "A point in red is down: it hasn't answered this Mac for about 15 seconds. One in yellow "
    "started less than 30 minutes ago; Google can then still list devices on the wrong point. "
    "It isn't yellow for a device that was tested there since, as that proves it is right. "
    "A speed in yellow was measured before the point last started.",
    "",
    "For a minute, the name of a device that joined is green, and that of one that left is dark "
    "red, as is the word offline. The point of a device that moved to it is green for as long, "
    "or dark red if the point is now unknown.",
    "",
    "Instead of a point, offline 3h marks a device that was last online 3 hours ago.",
    "",
    "Rates are bits per second (k = 1,000, M = 1,000,000). Totals are bytes, decimal.",
    "",
    "Data notes:",
    "• History counts internet traffic only, not transfers inside the home.",
    "• 1h shows the newest hour Google has, which ends about 10 minutes ago. Google spreads "
    "usage over blocks of about 5 minutes, so short bursts look lower and wider.",
    "• Live device rates may not add up to the internet rate, especially for upload.",
    "• 24h and 30d may disagree: Google counts each separately, and can split a device that "
    "is listed twice differently.",
    "• Live starts empty: it holds what was seen since the program started.",
    "• Ratings of devices are Google's own. On a point other than the main router they seem to be "
    "capped by a value that is the same for all points, whatever their speed.",
    "• The rating of the internet connection is this program's own. It is a score from "
    "1 to 100, the lowest of those for pings in the last 2 minutes and for the last speed test. "
    "Great is 70 or more: pings take at most 30 ms longer than those to the router, at most 1 is "
    "lost, and the speed is at least 300 Mbps down and 30 up. OK is 30 or more: at most 100 ms "
    "longer, 2 lost, and at least 30 Mbps down and 3 up. There is no rating if this Mac is elsewhere, uses a VPN or has "
    "a poor connection to the router.",
    "• Away from home, whether the internet connection and the points are down is what Google "
    "says.",
    "• The speed to the device is from its last test, here or in Google Home. It "
    "is the download speed over Wi-Fi alone, in a test of about a second, so it varies.",
    "• The speed to the router is from the last 'wifi-reboot speed --mesh'.",
    "• The speed of the internet connection is from the last test Google has stored, such as "
    "by 'wifi-reboot speed --internet'.",
    "• MAC addresses come from pinging the devices, so this Mac must be on the same network.",
)


# Text

def clean(text):
    """Text that is safe to draw and whose width we can predict."""
    out = []
    for ch in unicodedata.normalize("NFC", str(text)):
        code = ord(ch)
        kind = unicodedata.category(ch)
        if 0x1F1E6 <= code <= 0x1F1FF:  # flag letters: terminals disagree on their width
            out.append(chr(code - 0x1F1E6 + ord("A")))
        elif 0xFE00 <= code <= 0xFE0F or 0x1F3FB <= code <= 0x1F3FF or kind == "Cf":
            continue  # variation selectors, skin tones, joiners and direction marks
        elif kind[0] == "C" or kind in ("Zl", "Zp"):
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def char_width(ch):
    if unicodedata.category(ch) in ("Mn", "Me") or 0x1160 <= ord(ch) <= 0x11FF:
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def text_width(text):
    return sum(map(char_width, text))


def cut(text, width):
    """The longest start of text that fits in width columns."""
    used = 0
    for i, ch in enumerate(text):
        used += char_width(ch)
        if used > width:
            return text[:i]
    return text


def pad(text, width, right=False):
    """Exactly width columns: padded, or shortened with an ellipsis."""
    if width <= 0:
        return ""
    if text_width(text) > width:
        text = cut(text, width - 1) + "…"
    space = " " * (width - text_width(text))
    return space + text if right else text + space


def fit(segments, width):
    """Segments cut or padded to exactly width columns."""
    out, left = [], width
    for text, style in segments:
        part = cut(text, left)
        out.append((part, style))
        left -= text_width(part)
        if part != text:
            break
    if left > 0:
        out.append((" " * left, ""))
    return out


# Numbers

# A unit of one letter is a suffix, as in 12k; longer ones are words, as in 12 kbps.

def scaled(value, units):
    """value in the largest unit it reaches, such as (2.1, "GB"); None if below all."""
    for size, unit in units:
        if value >= size * 0.9995:  # so that 999,999 reads as 1.0 MB, not 1000 kB
            return value / size, unit


def amount(n):
    """Bytes for a table cell."""
    if not n:
        return "·"
    found = scaled(n, ((1e12, "TB"), (1e9, "GB"), (1e6, "MB"), (1e3, "kB")))
    if not found:
        return "<1 kB"
    number, unit = found
    return f"{number:.1f} {unit}" if number < 99.95 else f"{number:.0f} {unit}"


def rate(n, word=""):
    """Bits per second for a table cell; word completes the unit for use in a text."""
    if not n:
        return "·"
    found = scaled(n, ((1e9, "G"), (1e6, "M"), (1e3, "k")))
    if not found:
        found = "<1", "k"
    number, unit = found
    if number != "<1":
        number = f"{number:.1f}" if unit != "k" and number < 99.95 else f"{number:.0f}"
    return f"{number} {unit}{word}" if word else f"{number}{unit}"


def axis_amount(n):
    for size, unit in ((1e12, "TB"), (1e9, "GB"), (1e6, "MB"), (1e3, "kB")):
        if n >= size:
            return f"{n / size:g} {unit}"
    return f"{n:g}B"


def axis_rate(n):
    for size, unit in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if n >= size:
            return f"{n / size:g}{unit}"
    return f"{n:g}"


def nice(value):
    """The top of a chart's scale: the next round number."""
    if value <= 0:
        return 1
    e = 10 ** math.floor(math.log10(value))
    for k in (1, 1.5, 2, 3, 4, 5, 6, 8, 10):
        if k * e >= value * (1 - 1e-9):
            return k * e


def bar_height(value, top, steps):
    """Height of a bar in steps; anything above zero shows."""
    return min(steps, max(1, round(value / top * steps))) if value > 0 else 0


# Responses

def number(record, key):
    try:
        return max(0, int(record.get(key, 0)))
    except (TypeError, ValueError, OverflowError):
        return 0


def dicts(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def station_of(entry):
    s = entry.get("station")
    return s if isinstance(s, dict) and isinstance(s.get("id"), str) else None


def speeds(traffic):
    """(download, upload) in bits per second."""
    traffic = traffic if isinstance(traffic, dict) else {}
    return number(traffic, "receiveSpeedBps"), number(traffic, "transmitSpeedBps")


def parse_live(response, now):
    """One sample, and the stations it lists."""
    if not isinstance(response, dict):
        raise ValueError("unexpected response")
    rates, stations = {}, {}
    for entry in dicts(response.get("stationMetrics")):
        station = station_of(entry)
        if station:
            stations[station["id"]] = station
            rates[station["id"]] = speeds(entry.get("traffic"))
    return {"t": now, "net": speeds(response.get("groupTraffic")), "dev": rates}, stations


def rating(record):
    """(text, style) for Google's rating of a connection; None if it gives none."""
    speed = record.get("speed")
    if not isinstance(speed, dict):
        return None
    word = str(speed.get("speedRating") or "")
    text = clean(speed.get("speedText") or word.capitalize())
    # Google's scale ends at 100, but some old devices get hundreds.
    score = min(100, number(speed, "numericSpeedRating"))
    if score:
        text = f"{text} {score}".strip()
    return (text, RATINGS.get(word, "")) if text else None


def rank(rated):
    """Sorts ratings from worst to best."""
    text, style = rated
    order = list(RATINGS.values())
    score = text.rpartition(" ")[2]
    return (order.index(style) if style in order else len(order),
            int(score) if score.isdecimal() else 0)


def parse_quality(response):
    """The ratings by station id, and those of the points' own connections by point id."""
    devices, mesh = {}, {}
    for entry in dicts(response.get("stationMetrics")):
        station, found = station_of(entry), rating(entry)
        if station and found:
            devices[station["id"]] = found
    for entry in dicts(response.get("meshMetrics")):
        found = rating(entry)
        if found and isinstance(entry.get("apId"), str):
            mesh[entry["apId"]] = found
    return devices, mesh


def parse_speeds(response):
    """{point id: (bits per second, when)} from the newest valid mesh speed tests."""
    if not isinstance(response, dict):
        raise ValueError("unexpected response")
    out = {}
    for r in dicts(response.get("speedTestResults")):
        point, t = r.get("clientApId"), timestamp(r.get("timestamp"))
        bps = number(r, "receiveSpeedBps")  # 0 for an aborted test, stored as negative
        if isinstance(point, str) and t and bps and t > out.get(point, (0, 0))[1]:
            out[point] = (bps, t)
    return out


def parse_device_speeds(response):
    """{station id: (point id, bits per second, when)} from the newest valid device tests."""
    if not isinstance(response, dict):
        raise ValueError("unexpected response")
    out = {}
    for r in dicts(response.get("stationResults")):
        i, t, bps = r.get("stationId"), timestamp(r.get("timestamp")), number(r, "throughputBps")
        if isinstance(i, str) and t and bps and t > out.get(i, (None, 0, 0))[2]:
            out[i] = (r.get("apId"), bps, t)
    return out


def parse_speed_test(response):
    """(download, upload, when) of the newest internet speed test; None if there is none.

    The speeds are in bits per second, and 0 for an aborted test.
    """
    if not isinstance(response, dict):
        raise ValueError("unexpected response")
    return max(((number(r, "receiveWanSpeedBps"), number(r, "transmitWanSpeedBps"), t)
                for r in dicts(response.get("speedTestResults"))
                if (t := timestamp(r.get("timestamp")))), key=lambda r: r[2], default=None)


def is_up(state):
    """Google's word for a state, such as WAN_ONLINE, as True or False; None if unclear."""
    return {"ONLINE": True, "OFFLINE": False}.get(str(state or "").rpartition("_")[2])


def parse_status(response):
    """(is the internet connection up?, {point id: is it up?}) according to Google."""
    if not isinstance(response, dict):
        raise ValueError("unexpected response")
    return (is_up(response.get("wanConnectionStatus")),
            {r["apId"]: is_up(r.get("apState")) for r in dicts(response.get("apStatuses"))
             if r.get("apId")})


def score(value, scale):
    """The score for a value, on straight lines between the (value, score) pairs of a scale."""
    for (low, above), (high, below) in zip(scale, scale[1:]):
        if value <= high:
            return above + (below - above) * max(0, value - low) / (high - low)
    return scale[-1][1]


def ping_score(extra, lost):
    """A score from 1 to 100 for the pings to the internet: the worst of delay and loss.

    extra is how many ms longer they take than those to the router, and lost how many got no
    reply.
    """
    return min(score(extra, DELAY_SCORES), score(lost, LOSS_SCORES))


def speed_scores(result):
    """Scores from 1 to 100 for the download and upload speed; none without a good test."""
    down, up, _ = result or (0, 0, 0)
    if down <= 0 or up <= 0:  # no test, or an aborted one
        return ()
    return score(down / 1e6, DOWN_SCORES), score(up / 1e6, UP_SCORES)


def internet_rating(*scores):
    """(text, style) for our own rating of the internet connection: the lowest score counts."""
    points = round(min(scores))
    word = next(word for word, least in INTERNET_RATINGS if points >= least)
    return f"{word} {points}", RATINGS[word.upper()]


def timestamp(text):
    try:
        parsed = datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return int(parsed.replace(tzinfo=timezone.utc).timestamp())


def paused(station, now):
    """"paused", with the end if Google gives one; empty if the device isn't paused."""
    status = station.get("status")
    if not isinstance(status, dict) or "PAUSE" not in str(status.get("type")):
        return ""
    end = timestamp(status.get("endTime"))
    if end is None or end < now:
        return "paused"
    form = "%H:%M" if end - now < 86400 else "%b %d %H:%M"
    return "paused until " + time.strftime(form, time.localtime(end))


def by_time(records):
    """{end of bucket: (bytes down, bytes up)}"""
    out = {}
    for r in dicts(records):
        t = timestamp(r.get("timestamp"))
        if t is not None:
            down, up = out.get(t, (0, 0))
            out[t] = (down + number(r, "bytesReceived"), up + number(r, "bytesTransmitted"))
    return out


def parse_history(response, span=math.inf):
    """The internet's and each device's buckets in the newest span seconds, on one axis."""
    if not isinstance(response, dict):
        raise ValueError("unexpected response")
    wan = by_time(response.get("wanUsageRecords"))
    stations, found = {}, {}
    for entry in dicts(response.get("stationUsageRecords")):
        station = station_of(entry)
        if station:
            stations[station["id"]] = station
            mine = found.setdefault(station["id"], {})
            for t, (down, up) in by_time(entry.get("usageRecords")).items():
                old = mine.get(t, (0, 0))
                mine[t] = (old[0] + down, old[1] + up)
    times = sorted(set(wan).union(*found.values()))
    times = [t for t in times if t > times[-1] - span]
    return {"times": times, "wan": [wan.get(t, (0, 0)) for t in times], "stations": stations,
            "dev": {i: [mine.get(t, (0, 0)) for t in times] for i, mine in found.items()}}


def total(values):
    return sum(v[0] for v in values), sum(v[1] for v in values)


# State

class State:
    def __init__(self, points, name, link, router=None):
        self.points, self.name, self.link = points, name, link
        self.router = router  # id of the main router
        self.network = ""  # name of the Wi-Fi network
        self.seen = {}  # id: when a sample last had the device online
        self.lock = threading.RLock()
        self.samples = deque(maxlen=MAX_SAMPLES)
        self.live_stations = {}
        self.online = {}  # those to compare the next sample with, from online_stations
        self.joined, self.moved = {}, {}  # station id -> when, for recent changes
        self.left = {}  # station id -> (when, its last record while online), if recent
        self.quality, self.mesh = {}, {}  # ratings by station and by point id
        self.speeds = None  # mesh speed tests by point id, once loaded
        self.device_speeds = {}  # speed tests by station id
        self.speed_test = None  # the last internet speed test, if there is any
        self.pings = deque()  # (when, ms to the router, ms to the internet); None if no reply
        self.wan_up, self.points_up = None, {}  # what Google says: True, False or None
        self.wired = {}  # point id -> is something plugged into it? Only those known
        self.booted = {}  # point id -> when it started, for those that ever answered
        self.missed = {}  # point id -> how many checks in a row it didn't answer
        self.macs = {}  # (station id, IP) -> (MAC, vendor), ("", "") if not found
        self.looked_up = {}  # (station id, IP) -> when
        self.history = {}
        self.updated = {}  # range -> time of the last successful fetch
        self.errors = {}  # range -> message, until a fetch succeeds
        self.range = "1h"
        self.sort = "now"
        self.sortable = SORTS  # the columns on screen
        self.selected = None  # station id; None is the Internet row
        self.scroll = 0
        self.page = 10
        self.filter = ""
        self.typing = False
        self.help = False
        self.help_top = 0
        self.help_page = 10
        self.help_end = 0  # the last value for help_top; 0 if everything fits
        self.restart = None  # function that starts restarting a point, given its id
        self.pause = None  # function that starts (un)pausing: station id, True to pause
        self.rename = None  # function that starts renaming: station id, name ("" for automatic)
        self.renaming = None  # (station id, name) of the device whose new name is being typed
        self.new_name = ""
        self.is_self = lambda station: False  # is it the computer this runs on?
        self.confirm = None  # what y does: "restart", "pause" or "unpause", id, name
        self.restarting = None  # id of the point being restarted
        self.busy = ""  # what is being done, such as "Pausing toaster"; one change at a time
        self.notice = ("", 0)  # text, and when it goes away
        self.test = None  # function that starts speed tests, given what test_targets returns
        self.testing = False
        self.test_status = ("", 0)  # text, and when it goes away
        self.panel = False  # is there room for the details beside the charts?

    def add_live(self, response, now):
        sample, stations = parse_live(response, now)
        quality, mesh = parse_quality(response)
        with self.lock:
            self.quality, self.mesh = quality, mesh
            self.note_changes(stations, now)
            self.samples.append(sample)
            self.live_stations = stations
            self.seen.update((i, now) for i, s in stations.items() if s.get("connected"))
            self.updated["live"] = now
            self.errors.pop("live", None)

    def note_changes(self, stations, now):
        """Remember which devices joined, left or moved since the last sample."""
        since = now - RECENT_CHANGE
        self.joined = {i: t for i, t in self.joined.items() if t > since}
        self.moved = {i: t for i, t in self.moved.items() if t > since}
        self.left = {i: found for i, found in self.left.items() if found[0] > since}
        old, self.online = self.online, online_stations(self.online, stations, self.link)
        if not self.samples or self.samples[-1]["t"] <= since:
            return  # nothing to compare with, or too old to tell when things changed
        joined, left, moved = compare(old, self.online, self.points)
        for i in left:
            self.left[i] = now, old[i]
            self.joined.pop(i, None)
            self.moved.pop(i, None)
        for i in joined:
            self.joined[i] = now
            before = self.left.pop(i, None)
            if before and compare({i: before[1]}, {i: self.online[i]}, self.points)[2]:
                moved.add(i)  # it is back on another point
        self.moved.update(dict.fromkeys(moved, now))

    def name_style(self, station, now):
        """The style for the name of a device, given its id: did it just join or leave?"""
        if now - self.joined.get(station, -math.inf) < RECENT_CHANGE:
            return "great"
        return "left" if now - self.left.get(station, (-math.inf,))[0] < RECENT_CHANGE else ""

    def point_style(self, station, point, now):
        """The style for the point a device is on, given their ids, or for "offline".

        A point that is down matters more than that the device just moved to it. That it
        started recently doesn't: Google has just updated where the device is.
        """
        if self.name_style(station, now) == "left":
            return "left"
        style = self.device_point_status(station, point, now)[1]
        if style == "weak" or now - self.moved.get(station, -math.inf) >= RECENT_CHANGE:
            return style
        return "great" if point in self.points else "left"

    def set_speeds(self, response, now):
        speeds = parse_speeds(response)
        with self.lock:
            self.speeds = speeds
            self.updated["speeds"] = now
            self.errors.pop("speeds", None)

    def set_device_speeds(self, response, now):
        speeds = parse_device_speeds(response)
        with self.lock:
            self.device_speeds = speeds
            self.updated["device speeds"] = now
            self.errors.pop("device speeds", None)

    def set_speed_test(self, response, now):
        result = parse_speed_test(response)
        with self.lock:
            self.speed_test = result
            self.updated["speed test"] = now
            self.errors.pop("speed test", None)

    def add_ping(self, result, now):
        """Store one round of pings: (ms to the router, ms to the internet), None for no reply.

        It is None instead if this Mac doesn't reach the internet through the router.
        """
        with self.lock:
            if result is None:
                self.pings.clear()
            else:
                self.pings.append((now, *result))
            while self.pings and self.pings[0][0] <= now - PING_SECONDS:
                self.pings.popleft()
            self.updated["pings"] = now
            self.errors.pop("pings", None)

    def set_status(self, response, now):
        wan_up, points_up = parse_status(response)
        with self.lock:
            self.wan_up, self.points_up = wan_up, points_up
            self.updated["status"] = now
            self.errors.pop("status", None)

    def google_says(self, up, now):
        """What Google said about a connection, unless that is too old to rely on."""
        return up if now - self.updated.get("status", -math.inf) < 60 else None

    def busy_line(self, now):
        """Did traffic use much of the internet connection while it was pinged?"""
        nets = [s["net"] for s in self.samples if s["t"] > now - PING_SECONDS]
        limits = [speed / 2 or BUSY for speed in (self.speed_test or (0, 0))[:2]]
        return bool(nets) and any(sum(net[n] for net in nets) / len(nets) >= limit
                                  for n, limit in enumerate(limits))

    def internet(self, now):
        """(is it up?, its rating, what pings say) for the internet connection.

        Whether it is up is None if not known. The others are (text, style); the rating also
        counts the last speed test, but there is none without pings, as only they are recent.
        """
        pings = [p for p in self.pings if p[0] > now - PING_SECONDS]
        if not pings:  # this Mac is elsewhere, so there is only what Google says
            up = self.google_says(self.wan_up, now)
            says = {True: "online, per Google", False: "down, per Google"}
            return up, ("", ""), (says.get(up, "…"), "weak" if up is False else "")
        # Without a reply from the router, a lost ping says nothing about the internet.
        fair = [p for p in pings if p[1] is not None]
        recent = pings[-MISSES:]
        google = self.updated.get("live", -math.inf)  # proof that the internet works
        if (len(recent) == MISSES and google < recent[0][0]
                and all(p[1] is not None and p[2] is None for p in recent)):
            return False, ("", ""), ("down · no replies", "weak")
        if len(pings) < MISSES:
            return None, ("", ""), ("measuring…", "")
        if len(fair) < 0.75 * len(pings) or median(p[1] for p in fair) >= ROUTER_SLOW:
            return None, ("", ""), ("Mac's link is poor", "")
        replies = [p for p in fair if p[2] is not None]
        if not replies:  # but Google can be reached, so something blocks them
            return None, ("", ""), ("no ping replies", "")
        ms = median(p[2] for p in replies)
        extra = ms - median(p[1] for p in replies)
        lost = len(fair) - len(replies)
        points = ping_score(extra, lost)
        style = internet_rating(points)[1]
        text = f"{ms:.0f} ms · {100 * lost / len(fair):.0f}% loss"
        if style != "great" and self.busy_line(now):
            text += " · while busy"
        return True, internet_rating(points, *speed_scores(self.speed_test)), (text, style)

    def set_points(self, found, now):
        """Store a check of the points: {id: (uptime, is something plugged in?)}.

        It has only the points that answered; either value can be None if not known.
        """
        with self.lock:
            for i in self.points:
                self.missed[i] = 0 if i in found else self.missed.get(i, 0) + 1
            for i, (uptime, wired) in found.items():
                if uptime is not None:
                    self.booted[i] = now - uptime
                if wired is not None:
                    self.wired[i] = wired
            self.updated["points"] = now
            self.errors.pop("points", None)

    def point_status(self, point, now):
        """(text, style): how long a point has been up, or that it is down; "" if not known."""
        if point not in self.missed or min(self.missed.values()) >= MISSES:
            # If none of them answers, this Mac is probably elsewhere. Google may know.
            down = self.google_says(self.points_up.get(point), now) is False
            return ("down", "weak") if down else ("", "")
        if self.missed[point] >= MISSES:
            return "down", "weak"
        if point not in self.booted:
            return "", ""
        up = now - self.booted[point]
        return age(up), "ok" if up < RECENT_BOOT else ""

    def device_point_status(self, station, point, now):
        """The status of the point a device is on, given their ids.

        It doesn't stand out if the device was tested there since the point started: only
        the point that a device is really on can test it.
        """
        text, style = self.point_status(point, now)
        tested_on, _, t = self.device_speeds.get(station, (None, 0, 0))
        if style == "ok" and tested_on == point and not self.tested_style(point, t):
            style = ""
        return text, style

    def tested_style(self, point, t):
        """The style for a speed test of a point; it stands out if the point restarted since."""
        return "ok" if t < self.booted.get(point, 0) else ""

    def to_router(self, point, now):
        """(speed, age, style) of a point's last mesh speed test."""
        if point == self.router:
            return "(router)", "", ""
        if self.speeds is None:
            return "…", "", ""
        if point not in self.speeds:
            return "untested", "", ""
        bps, t = self.speeds[point]
        return f"{bps / 1e6:.0f} Mbps", age(now - t), self.tested_style(point, t)

    def to_device(self, station, now):
        """(text, style) of the last speed test between a device and the point it is on now."""
        point, bps, t = self.device_speeds.get(station["id"], (None, 0, 0))
        if not bps or point != point_id(station):  # it says nothing about another point
            return "", ""
        mbps = bps / 1e6
        return (f"{mbps:.{0 if mbps >= 9.95 else 1}f} Mbps · {age(now - t)} ago",
                self.tested_style(point, t))

    def set_history(self, rng, response, now):
        parsed = parse_history(response, SPAN[rng])
        with self.lock:
            self.history[rng] = parsed
            self.updated[rng] = now
            self.errors.pop(rng, None)

    def unknown_macs(self, now):
        """The (station id, IP) pairs of online devices to look up."""
        with self.lock:
            pairs = [(i, s.get("ipAddress")) for i, s in self.live_stations.items()
                     if s.get("connected") and isinstance(s.get("ipAddress"), str)]
            return [p for p in pairs if not self.macs.get(p, ("",))[0]
                    and now - self.looked_up.get(p, -math.inf) >= LOOKUP_RETRY]

    def set_macs(self, pairs, found, now):
        """Store a lookup's {IP: (MAC, vendor)}."""
        with self.lock:
            for pair in pairs:
                self.looked_up[pair] = now
                self.macs[pair] = found.get(pair[1], ("", ""))

    def fail(self, rng, message):
        with self.lock:
            self.errors[rng] = " ".join(clean(message).split()) or "fetch failed"

    def loaded(self):
        return bool(self.samples) if self.range == "live" else self.range in self.history

    def stations(self):
        """{id: (station, online)} from the freshest record of each."""
        out = {}
        for rng in sorted(self.history, key=lambda r: self.updated[r]):
            for i, s in self.history[rng]["stations"].items():
                out[i] = (s, not self.samples and bool(s.get("connected")))
        for i, s in self.live_stations.items():
            out[i] = (s, bool(s.get("connected")))
        for i, (_, s) in self.left.items():
            out.setdefault(i, (s, False))  # Google may not list it anymore
        return out

    def last_seen(self, station):
        """When an offline device was last online; None if unknown.

        Google's record can be minutes old, from before the device was last online.
        """
        return max(last_seen(station) or 0, self.seen.get(station["id"], 0)) or None

    def recent(self):
        """{id: average down+up over the last SORT_SECONDS of samples}"""
        if not self.samples:
            return {}
        since = self.samples[-1]["t"] - SORT_SECONDS
        window = [s for s in self.samples if s["t"] > since]
        sums = {}
        for sample in window:
            for i, (down, up) in sample["dev"].items():
                sums[i] = sums.get(i, 0) + down + up
        return {i: v / len(window) for i, v in sums.items()}

    def rating(self, station):
        """(text, style) of the weakest connection between a device and the main router."""
        own = self.quality.get(station["id"])
        mesh = self.mesh.get(point_id(station))
        if not own:
            # Without its own rating, the point's alone could look too good.
            return ("wired" if station.get("connectionType") == "WIRED" else "", "")
        return min(own, mesh, key=rank) if mesh else own

    def label(self, func, station):
        try:
            return clean(func(station))
        except Exception:
            return "?"

    def sorts(self):
        """The columns that can be sorted by at the moment."""
        return [s for s in SORTS if s == "now" or s in self.sortable
                and not (s == "range" and self.range == "live")]

    def sorted_by(self):
        """The chosen column, or the current rate while that column isn't shown."""
        return self.sort if self.sort in self.sorts() else "now"

    def rows(self):
        """The devices to list, sorted and filtered."""
        history = self.history.get(self.range)
        recent = self.recent()
        latest = self.samples[-1]["dev"] if self.samples else {}
        wanted = self.filter.casefold()
        rows = []
        for i, (s, online) in self.stations().items():
            used = total(history["dev"].get(i, [])) if history else (0, 0)
            if not online and not sum(used) and i not in self.left:
                continue
            point = point_label(s, self.points) if online else "offline"
            row = {"id": i, "name": self.label(self.name, s), "point": clean(point),
                   "on": point_id(s) if online else None,
                   "rating": self.rating(s) if online else ("", ""), "online": online,
                   "seen": None if online else self.last_seen(s),
                   "paused": online and bool(paused(s, 0)),
                   "now": latest.get(i, (0, 0)), "total": used, "recent": recent.get(i, 0)}
            searched = (row["name"], row["point"] if online else "", str(s.get("ipAddress", "")))
            if not wanted or any(wanted in text.casefold() for text in searched):
                rows.append(row)
        by = self.sorted_by()

        def key(row):
            first, second = row["recent"], sum(row["total"])
            if by == "range":
                first, second = second, first
            name = row["name"].casefold()
            column = ()
            if by == "name":
                column = (name,)
            elif by == "point":
                column = (not row["online"], row["point"].casefold())
            elif by == "rating":  # strongest first; then wired, then those without any
                text, style = row["rating"]
                level, score = rank(row["rating"])
                column = (not text, style not in RATINGS.values(), -level, -score)
            return *column, -first, -second, name, row["id"]

        return sorted(rows, key=key)

    def resolve(self, rows):
        """Position of the selection: 0 is Internet, n the n-th device."""
        for n, row in enumerate(rows, 1):
            if row["id"] == self.selected:
                return n
        if self.loaded():  # until then the device may still turn up
            self.selected = None
        return 0

    def press(self, key, line=0):
        """Apply a key, or a "click" on a line of the screen; True means quit."""
        with self.lock:
            if self.confirm:
                self.press_confirm(key)
                return False
            if self.help:
                self.press_help(key)
                return False
            if self.renaming:
                self.press_renaming(key)
                return False
            if self.typing and self.press_typing(key):
                return False
            pages = {"pgup": -self.page, "backspace": -self.page,
                     "pgdn": self.page, " ": self.page}
            moves = {"up": -1, "k": -1, "wheelup": -1, "down": 1, "j": 1, "wheeldown": 1,
                     **pages, "home": -10 ** 9, "end": 10 ** 9}
            if key in moves:
                rows = self.rows()
                n = max(0, min(len(rows), self.resolve(rows) + moves[key]))
                self.selected = rows[n - 1]["id"] if n else None
                # The list moves along, so that the selection stays on the same line.
                self.scroll = max(0, min(len(rows) - self.page, self.scroll + pages.get(key, 0)))
            elif key == "click":
                rows, n = self.rows(), line - FIRST_DEVICE
                if line == INTERNET:
                    self.selected = None
                elif 0 <= n < self.page and self.scroll + n < len(rows):
                    self.selected = rows[self.scroll + n]["id"]
            elif key in ("left", "right"):
                at = RANGES.index(self.range) + (1 if key == "right" else -1)
                self.range = RANGES[max(0, min(len(RANGES) - 1, at))]
                self.resolve(self.rows())
            elif key in ("s", "S"):
                sorts = self.sorts()
                at = sorts.index(self.sorted_by()) + (1 if key == "s" else -1)
                self.sort = sorts[at % len(sorts)]
            elif key == "/":
                self.typing = True
            elif key == "n":
                self.ask_name()
            elif key == "p":
                self.ask_pause()
            elif key == "r":
                self.ask_restart()
            elif key == "t":
                self.start_test()
            elif key == "?":
                self.help, self.help_top = True, 0
            elif key == "esc":
                self.filter = ""
            return key == "q"

    def tell(self, text, now=None):
        with self.lock:
            now = time.time() if now is None else now
            self.notice = (" ".join(clean(text).split()), now + NOTICE_SECONDS)

    def ask_restart(self):
        """Handle r: ask whether to restart the point of the selected device."""
        station, online = self.stations().get(self.selected, (None, False))
        if not self.restart:
            self.tell("Restarting points is not available")
        elif self.restarting:
            self.tell(f"Still restarting {clean(self.points[self.restarting])}")
        elif not station:
            self.tell("Select a device first, to restart its point")
        elif not online:
            self.tell("This device is offline, so it is on no point")
        elif station.get("connectionType") == "WIRED":
            self.tell("Google doesn't say which point a wired device is on")
        elif station.get("apId") not in self.points:
            self.tell("Google doesn't say which point this device is on")
        else:
            self.confirm = "restart", station["apId"], clean(self.points[station["apId"]])

    def ask_pause(self):
        """Handle p: ask whether to pause the selected device, or to unpause it."""
        station, online = self.stations().get(self.selected, (None, False))
        if not self.pause:
            self.tell("Pausing devices is not available")
        elif self.busy:
            self.tell(f"Still busy: {self.busy}")
        elif not station:
            self.tell("Select a device first, to pause it")
        elif not online:
            self.tell("This device is offline")
        elif not paused(station, 0) and self.is_self(station):
            self.tell(NOT_SELF)
        else:
            self.confirm = ("unpause" if paused(station, 0) else "pause", station["id"],
                            self.label(self.name, station))

    def ask_name(self):
        """Handle n: let the user type a new name for the selected device."""
        station, _ = self.stations().get(self.selected, (None, False))
        if not self.rename:
            self.tell("Renaming devices is not available")
        elif self.busy:
            self.tell(f"Still busy: {self.busy}")
        elif not station:
            self.tell("Select a device first, to rename it")
        else:
            self.renaming = station["id"], self.label(self.name, station)
            name = station.get("friendlyName")
            self.new_name = name if isinstance(name, str) and name != "Unnamed device" else ""

    def press_renaming(self, key):
        """Keys that edit the new name; other special keys do nothing."""
        if key == "enter":
            (i, name), self.renaming = self.renaming, None
            self.notice = ("", 0)
            self.busy = f"Renaming {name}"
            self.rename(i, self.new_name.strip())
        elif key == "esc":
            self.renaming = None
        elif key == "backspace":
            self.new_name = self.new_name[:-1]
        elif len(key) == 1 and (key.isprintable() or unicodedata.category(key) == "Cf"):
            self.new_name += key  # Cf has the joiners inside some emoji

    def renamed(self, i, name):
        """Show a new name now, as Google's usage history is fetched only every 10 minutes."""
        with self.lock:
            for stations in (self.live_stations,
                             *(history["stations"] for history in self.history.values())):
                if i in stations:
                    stations[i] = {**stations[i], "friendlyName": name}
            if i in self.left:
                when, station = self.left[i]
                self.left[i] = when, {**station, "friendlyName": name}

    def test_targets(self):
        """What t tests: (ids of devices and points, None for the internet; why there are none)."""
        if self.selected is None:
            others = [i for i in self.ordered_points() if i != self.router]
            return [None, *(others if self.router else [])], ""
        station, online = self.stations().get(self.selected, (None, False))
        if not station or not online:
            return [], "This device is offline, so it is on no point"
        point = point_id(station)
        if station.get("connectionType") == "WIRED":
            return [], "Google doesn't say which point a wired device is on"
        if point not in self.points:
            return [], "Google doesn't say which point this device is on"
        return [station["id"], *([point] if self.router and point != self.router else [])], ""

    def start_test(self):
        """Handle t: test the speeds that belong to the selection."""
        targets, problem = self.test_targets()
        if not self.test:
            self.tell("Speed tests are not available")
        elif self.testing:
            self.tell("Still testing speeds")
        elif self.restarting:
            self.tell(f"Still restarting {clean(self.points[self.restarting])}")
        elif not targets:
            self.tell(problem)
        elif not self.panel:
            self.tell("Enlarge the window first, to see the speeds")
        else:
            self.testing = True
            self.notice = ("", 0)
            self.set_test_status("starting tests…")
            self.test(targets)

    def set_test_status(self, text, until=math.inf):
        with self.lock:
            self.test_status = (clean(text), until)

    def tests_ended(self, message, now=None):
        with self.lock:
            self.testing = False
            self.set_test_status(message, (time.time() if now is None else now) + NOTICE_SECONDS)

    def ordered_points(self):
        """The ids of the points: the main router, then the others by name."""
        return sorted(self.points, key=lambda i: (i != self.router, self.points[i].casefold()))

    def press_confirm(self, key):
        """Only y goes ahead; every other key cancels and does nothing else."""
        (action, i, name), self.confirm = self.confirm, None
        if key not in ("y", "Y"):
            return
        self.notice = ("", 0)
        if action == "restart":
            self.restarting = i
            self.restart(i)
        else:
            self.busy = f"{'Pausing' if action == 'pause' else 'Unpausing'} {name}"
            self.pause(i, action == "pause")

    def change_ended(self, message):
        with self.lock:
            self.busy = ""
            self.tell(message)

    def restarted(self, message):
        with self.lock:
            self.restarting = None
            self.tell(message)

    def press_help(self, key):
        """Keys that scroll the help, if it doesn't fit; every other key only closes it."""
        moves = {"up": -1, "k": -1, "wheelup": -1, "down": 1, "j": 1, "wheeldown": 1,
                 "pgup": -self.help_page, "backspace": -self.help_page,
                 "pgdn": self.help_page, " ": self.help_page,
                 "home": -self.help_end, "end": self.help_end}
        if self.help_end and key in moves:
            self.help_top = max(0, min(self.help_end, self.help_top + moves[key]))
        elif key not in ("wheelup", "wheeldown"):
            self.help = False

    def press_typing(self, key):
        """Keys that edit the filter; False leaves the key to the list."""
        if key == "enter":
            self.typing = False
        elif key == "esc":
            self.typing, self.filter = False, ""
        elif key == "backspace":
            self.filter = self.filter[:-1]
        elif len(key) == 1 and key.isprintable():
            self.filter += key
        else:
            return False
        rows = self.rows()
        if rows and self.filter and key not in ("enter", "esc"):
            self.selected = rows[0]["id"]
        self.resolve(rows)
        return True


# Layout

def boxed(segments, width):
    return [("│ ", ""), *fit(segments, width - 4), (" │", "")]


def rule(width, left, right, title="", note=""):
    room = width - 4
    note = f" {note} " if note else ""
    note = cut(note, room)
    title = f" {title} " if title else ""
    if text_width(title) > room - text_width(note):
        title = pad(title.rstrip(), room - text_width(note))
    fill = "─" * (room - text_width(title) - text_width(note))
    return [(f"{left}─{title}{fill}{note}─{right}", "")]


def columns(width, rng):
    """Column widths by name; 0 means the column is left out."""
    inner = width - 4
    c = {"point": 16 if width >= 74 else 0, "rating": 10 if width >= 90 else 0, "now": 8,
         "total": 10, "spare": 2}

    def name_width():
        return inner - 2 - c["point"] - c["rating"] - 2 * c["now"] - 2 * c["total"] - c["spare"]

    if name_width() < 12:
        c.update(now=7, total=8, spare=0)
        if rng == "live":
            c["total"] = 0
        elif name_width() < 10:
            c["now"] = 0
    c["name"] = name_width()
    return c


def table_row(c, marker, name, point, rated, cells, style=""):
    """One line of the table.

    name, point and rated are a (text, style); cells are the ↓ now, ↑ now, ↓ total and
    ↑ total texts.
    "paused" as a cell stands out. The styles of the name and the point show
    even if the line is dim.
    """
    def over(own):
        return style if style == "sel" else own or style

    out = [(marker + pad(name[0], c["name"] - 1) + " ", over(name[1]))]
    if c["point"]:
        out.append((pad(point[0], c["point"] - 1) + " ", over(point[1])))
    if c["rating"]:
        out.append((pad(rated[0], c["rating"]), style or rated[1]))
    for n, text in enumerate(cells):
        size = c["now" if n < 2 else "total"]
        if size:
            color = style or ("ok" if text == "paused" else "down" if n % 2 == 0 else "up")
            out.append((pad(text, size, right=True), color))
    out.append((" " * c["spare"], style))
    return out


def age(seconds):
    seconds = max(0, int(seconds))
    if seconds < 120:
        return f"{seconds}s"
    if seconds < 7200:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h" if seconds < 172800 else f"{seconds // 86400}d"


def header(state, width, now):
    """The top border: the network, the clock, and any error or that data is still loading."""
    rng = state.range
    failed = sorted(state.errors, key=lambda r: (r != rng, r != "live", r))
    status = "" if rng in state.updated else "loading…"
    if failed:
        status = ("" if failed[0] == rng else f"{failed[0]}: ") + state.errors[failed[0]]
    clock = time.strftime("%H:%M:%S", time.localtime(now))
    title, room = "wifi-reboot top", width - 4
    # Drop the clock, then the title, before cutting an error short.
    for name, parts in ((title, (clock, status)), (title, (status,)), ("", (status,))):
        note = " · ".join(p for p in parts if p)
        if text_width(note) + 2 + (len(name) + 2 if name else 0) <= room:
            break
    else:
        note = pad(status, room - 2)
    [(line, style)] = rule(width, "┌", "┐", name, note)
    network = f" {clean(state.network)} "
    size = text_width(network)
    start = (width - size) // 2
    # Centered, if that leaves some of the line on both sides.
    if state.network and set(line[start - 1:start + size + 1]) == {"─"}:
        line = line[:start] + network + line[start + size:]
    return [(line, style)]


def axis(stamps, bucket, step, available, live):
    """Time labels under the bars, each at its bar's column."""
    form = "%H:%M:%S" if live else "%H:%M" if bucket < 86400 else "%b %d"
    size = len(time.strftime(form, time.localtime(0)))
    every = max(1, len(stamps) // 4, math.ceil((size + 2) / step))
    line = [" "] * available
    for n in range(0, len(stamps), every):
        at = int(n * step)
        if at + size <= available:
            # A timestamp marks the end of its bucket; label where it starts.
            start = stamps[n] - (0 if live else bucket)
            line[at:at + size] = time.strftime(form, time.localtime(start))
    return " " * AXIS + "".join(line).rstrip()


def histogram(values, rows, step, gap, form, style):
    """Bars of step columns each, gap of them blank; a step of 0.5 puts two in a column."""
    top = nice(max(values, default=0))
    parts = 2 if step == 0.5 else 8  # steps per row
    heights = [bar_height(v, top, rows * parts) for v in values]
    if parts == 2 and len(heights) % 2:
        heights.append(0)
    out = []
    for r in range(rows - 1, -1, -1):
        here = [max(0, min(parts, h - r * parts)) for h in heights]
        if parts == 2:
            bars = "".join(QUARTERS[a][b] for a, b in zip(here[::2], here[1::2]))
        else:
            bars = "".join(BLOCKS[h] * (step - gap) + " " * gap for h in here)
        half = rows >= 4 and rows % 2 == 0 and r == rows // 2 - 1
        label = form(top) if r == rows - 1 else form(top / 2) if half else ""
        out.append([(f"{label:>9} ┤", ""), (bars, style)])
    return out


def chart(state, rows_high, inner):
    """The two histograms of the selection: 2 * rows_high + 3 lines."""
    live = state.range == "live"
    size = 2 * rows_high + 3
    if not state.loaded():
        message = state.errors.get(state.range, "loading…")
        return [[(message, "")]] + [[] for _ in range(size - 1)]
    chosen = state.selected
    if live:
        stamps = [s["t"] for s in state.samples]
        values = [s["dev"].get(chosen, (0, 0)) if chosen else s["net"] for s in state.samples]
    else:
        history = state.history[state.range]
        stamps = history["times"]
        values = (history["dev"].get(chosen, [(0, 0)] * len(stamps)) if chosen
                  else history["wan"])
    available = max(1, inner - AXIS)
    if available < BARS[state.range]:
        step = 0.5
    else:
        step = 1 if live else max(1, min(9, available // max(1, len(stamps))))
    gap = 1 if step > 1 else 0
    shown = max(1, int(available / step))
    out = []
    for n, (title, style) in enumerate((("↓ down", "down"), ("↑ up", "up"))):
        series = [v[n] for v in values]
        if live:
            text = (f"now {rate(series[-1])}, peak {rate(max(series))} bit/s")
        else:
            peak = max(series, default=0)
            most = amount(peak)
            speed = f" ({rate(peak * 8 / PER_SECONDS[state.range], 'bps')})" if peak else ""
            whole = f"{amount(sum(series)) if sum(series) else '0B'} total"
            busiest = f"{whole}, busiest {PER[state.range]} {most}"
            shortest = f"{whole}, max {most}"
            # The longest that fits, rather than cut a number short.
            text = next((t for t in (busiest + speed, shortest + speed, busiest)
                         if len(t) <= inner - 7), shortest)
        out.append([(f"{title:<7}", style), (text, "")])
        out += histogram(series[-shown:], rows_high, step, gap,
                         axis_rate if live else axis_amount, style)
    bucket = BUCKET.get(state.range, 0)
    out.append([(axis(stamps[-shown:], bucket, step, available, live), "")])
    return out


def panel_width(width):
    """Width of the details beside the charts; 0 if there is no room for them."""
    room = width - 4 - 3 - AXIS  # what the bars and the panel share
    if room - PANEL_FAIR >= BARS["1h"]:
        return min(PANEL_MAX, room - BARS["1h"])
    panel = min(PANEL_MAX, room - BARS["1h"] // 2)  # with two bars in a column
    return panel if panel >= PANEL_MIN else 0


def last_seen(station):
    """When Google last saw an offline device online, or None if it has no record."""
    t = timestamp(station.get("lastSeen"))
    return t if t and t > 365 * 86400 else None  # Google sends 1970 when it has no record


def point_id(station):
    """The point a device is on; None if wired, as Google then always says the main router."""
    return None if station.get("connectionType") == "WIRED" else station.get("apId")


def online_stations(old, stations, link):
    """The online ones of {id: station}, to compare with an earlier result of this.

    Mid-move, Google briefly lists a device at the main router with no band, for which
    link returns "?". Such a device keeps its old record until the new place is known.
    """
    return {i: old[i] if i in old and link(s) == "?" else s
            for i, s in stations.items() if s.get("connected")}


def compare(old, new, points):
    """The ids of the devices that (joined, left, moved) between two online_stations."""
    moved = set()
    for i in old.keys() & new.keys():
        was, point = point_id(old[i]), point_id(new[i])
        if was != point and (was in points or point in points):
            moved.add(i)
    return new.keys() - old.keys(), old.keys() - new.keys(), moved


def point_label(station, points):
    if station.get("connectionType") == "WIRED":
        return "unknown"
    return points.get(point_id(station), "?")


def device_details(state, station, online, width, now):
    """Lines about a device, most important first; what Google doesn't tell is left out."""
    def known(key):
        return clean(station.get(key) or "")

    ip = known("ipAddress")
    pair = (station["id"], station.get("ipAddress"))
    mac, vendor = state.macs.get(pair, ("", ""))
    if not mac and online and ip:
        mac = "not found" if pair in state.macs else "looking up…"
    point = point_id(station)
    cap = known("wirelessCap")
    link = state.label(state.link, station) if online else ""
    wifi = WIFI.get(cap, cap.removeprefix("CAP_"))
    streams = number(station, "numberOfRxSpatialStream")
    parts = [t for t in (link, wifi, f"{streams} Rx" if streams else "") if t]
    while len(parts) > 1 and text_width(" · ".join(parts)) > width - 10:
        parts.pop()  # rather than cutting it short
    link = " · ".join(parts)
    rated, style = state.quality.get(station["id"], ("", "")) if online else ("", "")
    device = [(rated, style)] if rated else []
    joined = f" · {link}" if rated else link
    if online and link and text_width(rated + joined) <= width - 10:
        device.append((joined, ""))
        link = ""
    point_name = clean(point_label(station, state.points)) if online else ""
    status, status_style = (state.device_point_status(station["id"], point, now) if online
                            else ("", ""))
    changed = state.point_style(station["id"], point, now)
    if changed not in ("great", "left"):  # any other style is for the note
        changed = ""
    if status:
        room = width - 10
        note = "down" if status == "down" else f"{status} uptime"
        room -= 3  # for the dot
        if status != "down" and text_width(point_name + note) > room:
            note = f"up {status}"
        if text_width(point_name + note) > room:
            point_name = pad(point_name, room - text_width(note))
    else:
        note = ""
    speed, tested, speed_style = (state.to_router(point, now) if online and point
                                  and point != state.router else ("", "", ""))
    if tested:
        speed += f" · {tested} ago"
    to_device = state.to_device(station, now) if online else ("", "")
    seen = None if online else state.last_seen(station)
    fields = [("status", [(paused(station, now), "ok") if online else ("offline", changed)]),
              ("last seen", [(time.strftime("%b %d %H:%M", time.localtime(seen)) if seen else "", "")]),
              ("device", device),
              ("link", [(link, "")]),
              ("point", [(point_name, changed),
                         (" · " if note else "", ""), (note, status_style)]),
              ("to device", [to_device]),
              ("to router", [(speed, speed_style)]),
              ("IP", [(ip, "")]),
              ("MAC", [(mac, "")]),
              ("vendor", [(clean(vendor) or known("curatedOuiName"), "")]),
              ("type", [(known("friendlyType") or known("unfilteredFriendlyType"), "")]),
              ("hostname", [(known("dhcpHostname").strip("*"), "")])]
    return [[(f"{name:<10}", "dim"), *value] for name, value in fields
            if any(text for text, _ in value)]


def internet_details(state, width, now):
    """A line with the condition of the internet connection now."""
    text, style = state.internet(now)[2]
    return [(f"{'internet':<10}", "dim"), (pad(text, width - 10).rstrip(), style)]


def speed_details(state, width, now):
    """A line with the result of the last internet speed test."""
    name = (f"{'speed':<10}", "dim")
    if state.speed_test is None:
        return [name, ("untested" if "speed test" in state.updated else "…", "")]
    down, up, t = state.speed_test
    if down and up:
        rated = [internet_rating(points)[1] for points in speed_scores(state.speed_test)]
        styles = [style if style != "great" else usual  # one that lowers the rating stands out
                  for style, usual in zip(rated, ("down", "up"))]
        result = [(f"↓{down / 1e6:.0f}", styles[0]), (" ", ""), (f"↑{up / 1e6:.0f}", styles[1]),
                  (" Mbps", "")]
    else:
        result = [("test failed", "")]
    tested = f" · {age(now - t)} ago"
    if sum(text_width(text) for text, _ in [name, *result]) + len(tested) <= width:
        result.append((tested, ""))
    return [name, *result]


def point_details(state, width, height, now):
    """The points, with the speed of their connection to the router, uptime and devices."""
    aged = 7 if width >= PANEL_AGED else 0  # width of the column with the age of the speed
    up = 5 if width >= PANEL_UP else 0  # and of the one with the uptime
    left = width - aged - up - 9  # name and speed; the rest is for " 17+wired"
    out = [[(pad("point", left - 9) + "to router" + pad("tested", aged, True)
             + pad("up", up, True) + " devices", "dim")]]
    counts = {}
    for s in state.live_stations.values():
        if s.get("connected"):
            counts[point_id(s)] = counts.get(point_id(s), 0) + 1
    for i in state.ordered_points():
        speed, tested, speed_style = state.to_router(i, now)
        status, status_style = state.point_status(i, now)
        count = str(counts.get(i, 0))
        if not state.samples:
            count = "…"
        plug = "+wired" if state.wired.get(i) else ""
        out.append([(pad(clean(state.points[i]), left - 1 - len(speed)) + " ",
                     status_style),
                    (speed + pad(tested, aged, True), speed_style),
                    (pad(status, up, True), status_style), (f"{count:>3}{plug}", "")])
    if len(out) > height:
        out[height - 1:] = [[(f"and {len(out) - height + 1} more", "dim")]]
    return out


def details(state, width, height, now):
    """What the panel shows for the selection: exactly height lines."""
    if state.selected is None:
        lines = [internet_details(state, width, now), speed_details(state, width, now),
                 *point_details(state, width, height - 2, now)]
    else:
        station, online = state.stations().get(state.selected, (None, False))
        lines = device_details(state, station, online, width, now) if station else []
    return (lines + [[]] * height)[:height]


def join(line, column, mark):
    """A rule with a junction at a column, unless text is there."""
    [(text, style)] = line
    before = cut(text, column)
    if text_width(before) == column and text[len(before)] == "─":
        text = before + mark + text[len(before) + 1:]
    return [(text, style)]


def split(height):
    """(device rows, chart rows); 0 chart rows means no charts."""
    # 5 lines are borders, column titles and Internet; charts add 4 + twice their rows.
    for chart_rows in (4, 3, 2):
        devices = height - 5 - 4 - 2 * chart_rows
        if devices >= 3:
            return devices, chart_rows
    return height - 5, 0


def question(state, room):
    """What r or p asks, in the longest form that fits."""
    action, point, name = state.confirm
    if action != "restart":
        effect = " No internet until you unpause it." if action == "pause" else ""
        start, keys = f"{action.capitalize()} ", "  y yes  n no"
        for ending in (f"?{effect}{keys}", f"?{keys}"):
            if text_width(start + name + ending) <= room:
                return start + name + ending
        return start + pad(name, room - len(start) - 5) + "? y/n"
    count = sum(1 for s in state.live_stations.values()
                if s.get("connected") and point_id(s) == point)
    effect = f" Its {count} devices disconnect." if count != 1 else " Its 1 device disconnects."
    if point == state.router:
        effect = " The whole network goes offline."
    keys = "  y yes  n no"
    for text in (f"Restart {name}?{effect}{keys}",
                 f"Restart {name}?{' All go offline.' if point == state.router else ''}{keys}"):
        if text_width(text) <= room:
            return text
    ending = f"?{' All offline!' if point == state.router else ''} y/n"
    return "Restart " + pad(name, max(1, room - 8 - len(ending))).rstrip() + ending


def name_field(state, room):
    """What n asks, with as much of the old name and the keys as fits."""
    typed = clean(state.new_name) + "▏"
    enter = "Enter rename" if state.new_name.strip() else "Enter automatic name"
    for start, keys in ((f"Rename {state.renaming[1]} to: ", f"  {enter}  Esc cancel"),
                        ("New name: ", f"  {enter}  Esc cancel"), ("New name: ", "")):
        if text_width(start + typed + keys) <= room:
            return start + typed + keys
    while text_width(start + typed) > room:  # keep the end, where the typing happens
        typed = typed[1:]
    return start + typed


def keys_room(state, width):
    """Width for the keys in the bottom border: up to the details, if those are shown."""
    return width - 4 - panel_width(width) - 4 if state.panel else width - 6


def footer(state, width, now):
    """What the bottom border says."""
    room = width - 6
    if state.confirm:
        return question(state, room)
    if state.renaming:
        return name_field(state, room)
    if not state.typing:
        text, until = state.notice
        if now >= until or not text:
            text = (f"{state.busy}…" if state.busy
                    else f"Restarting {clean(state.points[state.restarting])}…"
                    if state.restarting else "")
        if text:
            return text if text_width(text) <= room else pad(text, room)
    if not (state.typing or state.filter):
        return next((k for k in KEYS if len(k) <= keys_room(state, width)), KEYS[-1])
    hint = "Enter keep  Esc clear" if state.typing else "Esc clears"
    typed = clean(state.filter) + ("▏" if state.typing else "")
    room = width - 4 - 2 - len("filter: ")
    while text_width(typed) > room:  # keep the end, where the typing happens
        typed = typed[1:]
    text = f"filter: {typed}"
    return f"{text}  {hint}" if text_width(f"{text}  {hint}") <= width - 6 else text


def test_label(state, now):
    """How the speed tests are going, or else the key that starts them, if it can."""
    text, until = state.test_status
    if now < until:
        return text
    return "t test" if state.test and not state.testing and state.test_targets()[0] else ""


def last_line(state, width, now):
    text = footer(state, width, now)
    [(line, _)] = rule(width, "└", "┘", text)
    # The label goes below the details, as t replaces the possibly old speeds in there.
    asking = state.confirm or state.renaming
    label = test_label(state, now) if state.panel and not asking else ""
    room = keys_room(state, width)
    if text_width(text) > room and label not in ("", "t test") and not (state.typing or state.filter):
        text = pad(text, room)  # a message gives way to the status of a test, but not to a key
    if label and text_width(text) <= room:
        panel = panel_width(width)
        if text_width(label) > panel - 2:
            label = pad(label, panel - 2)
        column = width - 4 - panel  # of the line left of the details
        start = f"└─ {text} " if text else "└"
        start += "─" * (column - text_width(start)) + f"┴─ {label} "
        line = start + "─" * (width - 1 - text_width(start)) + "┘"
    return [(line, "sel" if asking else "")]


def help_frame(state, width, height):
    lines = []
    for text in HELP:
        indent = "  " if text.startswith("•") else " " * 17 if text[15:17] == "  " else ""
        lines += textwrap.wrap(text, width - 4, subsequent_indent=indent,
                               drop_whitespace=True) or [""]
    body = height - 2
    state.help_page, state.help_end = body, max(0, len(lines) - body)
    state.help_top = min(state.help_top, state.help_end)
    shown = lines[state.help_top:state.help_top + body]
    shown += [""] * (body - len(shown))
    note = "↑↓ Space scroll  q close" if state.help_end else "any key closes"
    return [rule(width, "┌", "┐", "help"), *(boxed([(t, "")], width) for t in shown),
            rule(width, "└", "┘", note)]


def frame(state, width, height, now=None):
    """The whole screen: height lines of (text, style) segments, each width wide."""
    now = time.time() if now is None else now
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        return [fit([("window too small" if y == 0 else "", "")], width) for y in range(height)]
    with state.lock:
        if state.help:
            return help_frame(state, width, height)
        return main_frame(state, width, height, now)


def main_frame(state, width, height, now):
    rng, live = state.range, state.range == "live"
    loaded = state.loaded()
    c = columns(width, rng)
    state.sortable = [s for s in SORTS if c.get(s, 1)]  # the range's column has another name
    rows = state.rows()
    at = state.resolve(rows)
    visible, chart_rows = split(height)
    state.page = visible
    state.panel = bool(chart_rows and panel_width(width))
    if at == 0:
        state.scroll = 0
    else:
        state.scroll = max(at - visible, min(state.scroll, at - 1))
    state.scroll = max(0, min(state.scroll, len(rows) - visible))

    mark = state.sorted_by()
    titles = ["↓ now", "↑ now" + ("▾" if mark == "now" else ""),
              "" if live else f"↓ {rng}",
              "" if live else f"↑ {rng}" + ("▾" if mark == "range" else "")]
    unit = "rates in bit/s" if c["name"] > 15 else "bit/s"
    if mark == "name":
        unit = next((t for t in (f"name▴ · {unit}", "name▴ · bit/s")
                     if len(t) < c["name"]), "name▴")
    heading = table_row(c, "  ", (unit, ""), ("point" + ("▴" if mark == "point" else ""), ""),
                        ("rating" + ("▾" if mark == "rating" else ""), ""), titles, "bold")

    net = state.samples[-1]["net"] if state.samples else None
    cells = [rate(net[0]), rate(net[1])] if net else ["…", "…"]
    history = state.history.get(rng)
    if live:
        cells += ["", ""]
    else:
        cells += [amount(n) for n in total(history["wan"])] if history else ["…", "…"]
    is_up, rated, _ = state.internet(now)
    status = (("down", "weak") if is_up is False
              else ("online" if is_up or net and "live" not in state.errors else "", ""))
    internet = table_row(c, "▶ " if at == 0 else "  ", ("Internet", ""), status, rated, cells,
                         "sel" if at == 0 else "")

    first = state.scroll
    shown = rows[first:first + visible]
    count = f"{first + 1}–{first + len(shown)} of {len(rows)}" if rows else "0"
    tabs = "  ".join(f"[{r}]" if r == rng else r for r in RANGES)
    title = f'Devices matching "{clean(state.filter)}"' if state.filter else "Devices"
    if not chart_rows:  # the range tabs move up here; the count gives way to the title
        both = f"{count} · {tabs}"
        count = both if len(title) + len(both) + 8 <= width else tabs
    out = [header(state, width, now), boxed(heading, width), boxed(internet, width),
           rule(width, "├", "┤", title, count)]

    for n, row in enumerate(shown, first + 1):
        cells = [rate(row["now"][0]), rate(row["now"][1])] if net else ["…", "…"]
        if row["paused"]:
            cells[0] = "paused"
        cells += ["", ""] if live else (
            [amount(v) for v in row["total"]] if history else ["…", "…"])
        style = "sel" if n == at else "" if row["online"] else "dim"
        point = row["point"] + (f" {age(now - row['seen'])}" if row["seen"] else "")
        out.append(boxed(table_row(c, "▶ " if n == at else "  ",
                                   (row["name"], state.name_style(row["id"], now)),
                                   (point, state.point_style(row["id"], row["on"], now)),
                                   row["rating"], cells, style), width))
    empty = "no device matches" if state.filter else "no devices"
    if not loaded:
        empty = state.errors.get(rng, "loading…")
    for n in range(len(shown), visible):
        out.append(boxed([("  " + empty if n == 0 else "", "dim")], width))

    if chart_rows:
        chosen = rows[at - 1]["name"] if at else "Internet"
        per = f"every {INTERVAL['live']}s" if live else f"per {PER[rng]}"
        note = f" {tabs} "
        # The name gives way before the period and the range tabs do.
        room = width - 4 - len(note) - len(per) - 5
        top = rule(width, "├", "┤", f"{cut(chosen, max(1, room))} · {per}", tabs)
        bottom = last_line(state, width, now)
        panel = panel_width(width)
        if panel:
            left = width - 4 - panel - 3
            column = left + 3  # of the line between the charts and the details
            charts = chart(state, chart_rows, left)
            out.append(join(top, column, "┬"))
            out += [boxed([*fit(a, left), (" │ ", ""), *fit(b, panel)], width)
                    for a, b in zip(charts, details(state, panel, len(charts), now))]
            out.append(join(bottom, column, "┴"))
        else:
            out += [top, *(boxed(line, width) for line in chart(state, chart_rows, width - 4)),
                    bottom]
    else:
        out.append(last_line(state, width, now))
    return out


# Terminal

def worker(state, rng, fetch, errors, stop):
    failures = 0
    while not stop.is_set():
        started = time.monotonic()
        try:
            if rng == "live":
                state.add_live(fetch(), time.time())
            elif rng == "speeds":
                state.set_speeds(fetch(), time.time())
            elif rng == "device speeds":
                state.set_device_speeds(fetch(), time.time())
            elif rng == "speed test":
                state.set_speed_test(fetch(), time.time())
            elif rng == "pings":
                state.add_ping(fetch(), time.time())
            elif rng == "status":
                state.set_status(fetch(), time.time())
            elif rng == "points":
                state.set_points(fetch(), time.time())
            else:
                state.set_history(rng, fetch(rng), time.time())
        except Exception as e:
            failures += 1
            known = isinstance(e, errors)
            state.fail(rng, str(e) if known else f"internal error: {type(e).__name__}: {e}")
            delay = min(60, 5 * 2 ** min(failures - 1, 4))
        else:
            failures = 0
            delay = max(1, INTERVAL[rng] - (time.monotonic() - started))
        stop.wait(delay)


def mac_worker(state, lookup, stop):
    """Find the MAC addresses of devices as they come online."""
    while not stop.wait(1):
        pairs = state.unknown_macs(time.monotonic())
        if pairs:
            try:
                found = lookup([ip for _, ip in pairs])
            except Exception:  # not essential; they show as not found until the next try
                found = {}
            state.set_macs(pairs, found, time.monotonic())


def outcome(what, action, errors):
    """Do something that returns a message: that message, or why it failed."""
    try:
        return action()
    except Exception as e:
        return (f"{what} failed: {e}" if isinstance(e, errors)
                else f"{what} failed: internal error: {type(e).__name__}: {e}")


def restart_worker(state, point, restart, errors):
    """Restart a point and show how that went."""
    state.restarted(outcome("Restart", lambda: restart(point), errors))


def pause_worker(state, station, on, pause, errors):
    """Pause or unpause a device and show how that went."""
    state.change_ended(outcome("Pause" if on else "Unpause", lambda: pause(station, on), errors))


def rename_worker(state, station, name, rename, errors):
    """Rename a device and show how that went."""
    def change():
        message, new = rename(station, name)
        state.renamed(station, new)
        return message

    state.change_ended(outcome("Rename", change, errors))


def test_worker(state, targets, measure, refresh, errors):
    """Run speed tests one at a time, as simultaneous ones would compete.

    targets has the ids of the devices and points to test, None for the internet connection.
    refresh has a function for each part of the state that fetches its new results.
    """
    failed = []
    for n, target in enumerate(targets, 1):
        if target is None:
            name = "internet"
        elif target in state.points:
            name = clean(state.points[target])
        else:
            with state.lock:
                name = state.label(state.name, state.stations().get(target, ({},))[0])
        count = f"{n}/{len(targets)}: " if len(targets) > 1 else ""
        state.set_test_status(f"testing {count}{name}…")
        problem = outcome(f"Testing {name}", lambda: measure(target) and None, errors)
        if problem:
            failed.append(name)
            state.tell(problem)
        try:
            if target is None:
                state.set_speed_test(refresh["speed test"](), time.time())
            elif target not in state.points:
                state.set_device_speeds(refresh["device speeds"](), time.time())
            else:
                state.set_speeds(refresh["speeds"](), time.time())
        except Exception:
            pass  # the regular fetch tries again within a minute, and shows any error
        if problem and target is not None and target not in state.points:
            break  # the device is probably on another point than the one that is next
    state.tests_ended(f"failed: {', '.join(failed)}" if failed
                      else "tests done" if len(targets) > 1 else "test done")


def styles():
    out = {"": 0, "bold": curses.A_BOLD, "sel": curses.A_REVERSE, "dim": curses.A_DIM,
           "down": 0, "up": 0, "great": 0, "ok": 0, "weak": curses.A_BOLD, "left": 0}
    if "NO_COLOR" not in os.environ:
        try:
            curses.use_default_colors()
            dark_red = 124 if curses.COLORS >= 256 else curses.COLOR_RED
            for n, (style, color) in enumerate((("down", curses.COLOR_CYAN),
                                                ("up", curses.COLOR_MAGENTA),
                                                ("great", curses.COLOR_GREEN),
                                                ("ok", curses.COLOR_YELLOW),
                                                ("weak", curses.COLOR_RED),
                                                ("left", dark_red)), 1):
                curses.init_pair(n, color, -1)
                out[style] |= curses.color_pair(n)
        except curses.error:
            pass  # a terminal without color
    return out


def put(screen, y, x, text, attr):
    try:
        try:
            screen.addstr(y, x, text, attr)
        except UnicodeError:  # a terminal whose locale can't show it
            screen.addstr(y, x, text.encode("ascii", "replace").decode(), attr)
    except curses.error:
        pass  # writing the bottom-right cell "fails" after drawing it


def draw(screen, lines, attrs):
    screen.erase()
    for y, segments in enumerate(lines):
        x = 0
        for text, style in segments:
            if text:
                put(screen, y, x, text, attrs[style])
                x += text_width(text)
    screen.refresh()


def key_name(key):
    special = {curses.KEY_UP: "up", curses.KEY_DOWN: "down", curses.KEY_LEFT: "left",
               curses.KEY_RIGHT: "right", curses.KEY_PPAGE: "pgup", curses.KEY_NPAGE: "pgdn",
               curses.KEY_HOME: "home", curses.KEY_END: "end", curses.KEY_ENTER: "enter",
               curses.KEY_BACKSPACE: "backspace", "\n": "enter", "\r": "enter",
               "\x1b": "esc", "\x7f": "backspace", "\b": "backspace",
               "\x06": "pgdn", "\x02": "pgup", curses.KEY_RESIZE: ""}
    return special.get(key, key if isinstance(key, str) else "other")


# The ncurses of macOS has no name for button 5, and reports it as this.
WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", curses.REPORT_MOUSE_POSITION)


def mouse_event():
    """(key, line) for press(); the key is empty if nothing should happen."""
    try:
        _, _, line, _, buttons = curses.getmouse()
    except curses.error:  # such as for releasing the button
        return "", 0
    for button, key in ((curses.BUTTON1_PRESSED, "click"), (curses.BUTTON4_PRESSED, "wheelup"),
                        (WHEEL_DOWN, "wheeldown")):
        if buttons & button:
            return key, line
    return "", 0


def interact(screen, state):
    attrs = styles()
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    if hasattr(curses, "set_escdelay"):
        curses.set_escdelay(25)
    # The wheel needs handling too: terminals only turn it into arrow keys without this.
    curses.mousemask(curses.BUTTON1_PRESSED | curses.BUTTON4_PRESSED | WHEEL_DOWN)
    curses.mouseinterval(0)  # report a press at once, rather than wait for a click
    screen.timeout(250)  # also how often new data and the clock appear
    while True:
        height, width = screen.getmaxyx()
        draw(screen, frame(state, width, height), attrs)
        try:
            key = screen.get_wch()
        except curses.error:
            continue  # no key within the timeout
        name, line = mouse_event() if key == curses.KEY_MOUSE else (key_name(key), 0)
        if name and state.press(name, line):
            return


def avoid_repeat():
    """Pick a terminal type without "repeat character".

    macOS's ncurses 6.0 mangles it for non-ASCII characters: runs of ─ are never sent,
    so old text shows through. Kitty and some others have it; they also understand
    xterm-256color, which on macOS doesn't.
    """
    curses.setupterm()
    if curses.tigetstr("rep"):
        os.environ["TERM"] = "xterm-256color"


def run(fetch_live, fetch_history, points, name, link, errors, router=None, lookup=None,
        fetch_speeds=None, restart=None, pause=None, is_self=None, check_points=None,
        fetch_speed_test=None, measure=None, fetch_device_speeds=None, network="",
        rename=None, ping=None, fetch_status=None):
    """Show the display until q or Ctrl-C. Fetches happen on background threads.

    lookup turns a list of IPs into {IP: (MAC, vendor)}. restart restarts the point with
    the given id, waits until it is back and returns a message. pause does the same for
    pausing a device, given its id and True, or unpausing it, given False.
    is_self tells whether a station is this computer, which can't be paused.
    check_points returns {point id: (uptime in seconds, is something plugged into it?)} for
    the points that answer.
    measure runs a speed test and waits for it: between the main router and the point with
    the given id, between the device with that id and its point, or of the internet
    connection if it is None. The results come from fetch_speeds, fetch_device_speeds and
    fetch_speed_test, which it needs. network is the name to show for the Wi-Fi network.
    rename gives the device with the given id a name, or its automatic one if that is empty,
    and returns a message and the name it has now.
    ping returns the times in ms to the main router and to the internet, None for no reply, or
    just None if this computer doesn't reach the internet through that router. fetch_status
    returns what Google says about the internet connection and the points.
    """
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    os.environ.setdefault("ESCDELAY", "25")
    avoid_repeat()
    state = State(points, name, link, router)
    state.network = network
    if restart:
        state.restart = lambda point: threading.Thread(
            target=restart_worker, args=(state, point, restart, errors), daemon=True).start()
    if is_self:
        state.is_self = is_self
    if pause:
        state.pause = lambda station, on: threading.Thread(
            target=pause_worker, args=(state, station, on, pause, errors), daemon=True).start()
    if rename:
        state.rename = lambda station, name: threading.Thread(
            target=rename_worker, args=(state, station, name, rename, errors), daemon=True).start()
    stop = threading.Event()
    fetches = {rng: fetch_live if rng == "live" else fetch_history for rng in RANGES}
    if fetch_speeds:
        fetches["speeds"] = fetch_speeds
    if fetch_device_speeds:
        fetches["device speeds"] = fetch_device_speeds
    if fetch_speed_test:
        fetches["speed test"] = fetch_speed_test
    if ping:
        fetches["pings"] = ping
    if fetch_status:
        fetches["status"] = fetch_status
    if check_points:
        fetches["points"] = check_points
    if measure:
        state.test = lambda targets: threading.Thread(
            target=test_worker, args=(state, targets, measure, fetches, errors), daemon=True).start()
    for rng, fetch in fetches.items():
        threading.Thread(target=worker, args=(state, rng, fetch, errors, stop),
                         daemon=True).start()
    if lookup:
        threading.Thread(target=mac_worker, args=(state, lookup, stop), daemon=True).start()
    try:
        curses.wrapper(interact, state)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
