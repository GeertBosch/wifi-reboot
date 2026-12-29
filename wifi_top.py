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

RANGES = ("live", "1h", "24h", "30d")
BUCKET = {"1h": 60, "24h": 3600, "30d": 86400}  # seconds
SPAN = {"1h": 3600, "24h": 86400, "30d": 30 * 86400}
PER = {"1h": "minute", "24h": "hour", "30d": "day"}
INTERVAL = {"live": 5, "1h": 60, "24h": 600, "30d": 600}  # seconds between fetches
MAX_SAMPLES = 720
SORT_SECONDS = 30
MIN_WIDTH, MIN_HEIGHT = 40, 10
BLOCKS = " ▁▂▃▄▅▆▇█"
KEYS = "↑↓ select  ←→ range  s sort  / find  ? help  q quit"
SHORT_KEYS = "↑↓ ←→ s /  ? help  q quit"
HELP = (
    "↑ ↓ or k j       select      PgUp PgDn Home End",
    "← →              change range: live, 1h, 24h, 30d",
    "s                sort by current rate or by range total (▾)",
    "/                filter by name, point or IP; Enter keeps, Esc clears",
    "?                close this help",
    "q or Ctrl-C      quit",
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


def rate(n):
    """Bits per second for a table cell."""
    if not n:
        return "·"
    found = scaled(n, ((1e9, "G"), (1e6, "M"), (1e3, "k")))
    if not found:
        return "<1 k"
    number, unit = found
    return f"{number:.1f} {unit}" if unit != "k" and number < 99.95 else f"{number:.0f} {unit}"


def axis_amount(n):
    for size, unit in ((1e12, "TB"), (1e9, "GB"), (1e6, "MB"), (1e3, "kB")):
        if n >= size:
            return f"{n / size:g} {unit}"
    return f"{n:g} B"


def axis_rate(n):
    for size, unit in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if n >= size:
            return f"{n / size:g} {unit}"
    return f"{n:g}"


def nice(value):
    """The top of a chart's scale: the next round number."""
    if value <= 0:
        return 1
    e = 10 ** math.floor(math.log10(value))
    for k in (1, 1.5, 2, 3, 4, 5, 6, 8, 10):
        if k * e >= value * (1 - 1e-9):
            return k * e


def eighths(value, top, rows):
    """Height of a bar in eighths of a row; anything above zero shows."""
    return min(rows * 8, max(1, round(value / top * rows * 8))) if value > 0 else 0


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


def timestamp(text):
    try:
        parsed = datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return int(parsed.replace(tzinfo=timezone.utc).timestamp())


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
    def __init__(self, points, name, link):
        self.points, self.name, self.link = points, name, link
        self.lock = threading.RLock()
        self.samples = deque(maxlen=MAX_SAMPLES)
        self.live_stations = {}
        self.history = {}
        self.updated = {}  # range -> time of the last successful fetch
        self.errors = {}  # range -> message, until a fetch succeeds
        self.range = "1h"
        self.sort = "now"
        self.selected = None  # station id; None is the Internet row
        self.scroll = 0
        self.page = 10
        self.filter = ""
        self.typing = False
        self.help = False
        self.help_top = 0

    def add_live(self, response, now):
        sample, stations = parse_live(response, now)
        with self.lock:
            self.samples.append(sample)
            self.live_stations = stations
            self.updated["live"] = now
            self.errors.pop("live", None)

    def set_history(self, rng, response, now):
        parsed = parse_history(response, SPAN[rng])
        with self.lock:
            self.history[rng] = parsed
            self.updated[rng] = now
            self.errors.pop(rng, None)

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
        return out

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

    def label(self, func, station):
        try:
            return clean(func(station))
        except Exception:
            return "?"

    def rows(self):
        """The devices to list, sorted and filtered."""
        history = self.history.get(self.range)
        recent = self.recent()
        latest = self.samples[-1]["dev"] if self.samples else {}
        wanted = self.filter.casefold()
        rows = []
        for i, (s, online) in self.stations().items():
            used = total(history["dev"].get(i, [])) if history else (0, 0)
            if not online and not sum(used):
                continue
            point = self.points.get(s.get("apId"), "?") if online else "offline"
            row = {"id": i, "name": self.label(self.name, s), "point": clean(point),
                   "link": self.label(self.link, s) if online else "", "online": online,
                   "now": latest.get(i, (0, 0)), "total": used, "recent": recent.get(i, 0)}
            searched = (row["name"], row["point"] if online else "", str(s.get("ipAddress", "")))
            if not wanted or any(wanted in text.casefold() for text in searched):
                rows.append(row)
        by_total = self.sort == "range" and self.range != "live"

        def key(row):
            first, second = row["recent"], sum(row["total"])
            if by_total:
                first, second = second, first
            return -first, -second, row["name"].casefold(), row["id"]

        return sorted(rows, key=key)

    def resolve(self, rows):
        """Position of the selection: 0 is Internet, n the n-th device."""
        for n, row in enumerate(rows, 1):
            if row["id"] == self.selected:
                return n
        if self.loaded():  # until then the device may still turn up
            self.selected = None
        return 0

    def press(self, key):
        """Apply a key; True means quit."""
        with self.lock:
            if self.help:
                return self.press_help(key)
            if self.typing and self.press_typing(key):
                return False
            moves = {"up": -1, "k": -1, "down": 1, "j": 1, "pgup": -self.page,
                     "pgdn": self.page, "home": -10 ** 9, "end": 10 ** 9}
            if key in moves:
                rows = self.rows()
                n = max(0, min(len(rows), self.resolve(rows) + moves[key]))
                self.selected = rows[n - 1]["id"] if n else None
            elif key in ("left", "right"):
                at = RANGES.index(self.range) + (1 if key == "right" else -1)
                self.range = RANGES[max(0, min(len(RANGES) - 1, at))]
                self.resolve(self.rows())
            elif key == "s":
                self.sort = "range" if self.sort == "now" else "now"
            elif key == "/":
                self.typing = True
            elif key == "?":
                self.help, self.help_top = True, 0
            elif key == "esc":
                self.filter = ""
            return key == "q"

    def press_help(self, key):
        if key in ("?", "esc", "enter"):
            self.help = False
        elif key in ("up", "k"):
            self.help_top = max(0, self.help_top - 1)
        elif key in ("down", "j"):
            self.help_top += 1
        return key == "q"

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
        self.resolve(self.rows())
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
    c = {"point": 16 if width >= 74 else 0, "link": 9 if width >= 90 else 0, "now": 8,
         "total": 10, "spare": 2}

    def name_width():
        return inner - 2 - c["point"] - c["link"] - 2 * c["now"] - 2 * c["total"] - c["spare"]

    if name_width() < 12:
        c.update(now=7, total=8, spare=0)
        if rng == "live":
            c["total"] = 0
        elif name_width() < 10:
            c["now"] = 0
    c["name"] = name_width()
    return c


def table_row(c, marker, name, point, link, cells, style=""):
    """One line of the table; cells are the ↓ now, ↑ now, ↓ total and ↑ total texts."""
    head = marker + pad(name, c["name"] - 1) + " "
    if c["point"]:
        head += pad(point, c["point"] - 1) + " "
    if c["link"]:
        head += pad(link, c["link"])
    out = [(head, style)]
    for n, text in enumerate(cells):
        size = c["now" if n < 2 else "total"]
        if size:
            color = style or ("down" if n % 2 == 0 else "up")
            out.append((pad(text, size, right=True), color))
    out.append((" " * c["spare"], style))
    return out


def age(seconds):
    seconds = max(0, int(seconds))
    if seconds < 120:
        return f"{seconds} s"
    return f"{seconds // 60} min" if seconds < 7200 else f"{seconds // 3600} h"


def header(state, width, now):
    """The top border: the clock, the age of the data shown and any error."""
    rng = state.range
    failed = sorted(state.errors, key=lambda r: (r != rng, r != "live", r))
    source = failed[0] if failed else rng
    fresh = (f"updated {age(now - state.updated[source])} ago" if source in state.updated
             else "loading…" if not failed else "")
    error = ""
    if failed:
        error = ("" if source == rng else f"{source}: ") + state.errors[source]
    clock = time.strftime("%H:%M:%S", time.localtime(now))
    title, room = "wifi-reboot top", width - 4
    # Drop the clock, then the title, before cutting an error short.
    for name, parts in ((title, (clock, fresh, error)), (title, (fresh, error)),
                        ("", (fresh, error))):
        note = " · ".join(p for p in parts if p)
        if text_width(note) + 2 + (len(name) + 2 if name else 0) <= room:
            break
    else:
        note = pad(" · ".join(p for p in (error, fresh) if p), room - 2)
    return rule(width, "┌", "┐", name, note)


def axis(stamps, bucket, step, available, live):
    """Time labels under the bars, each at its bar's column."""
    form = "%H:%M:%S" if live else "%H:%M" if bucket < 86400 else "%b %d"
    size = len(time.strftime(form, time.localtime(0)))
    every = max(1, len(stamps) // 4, math.ceil((size + 2) / step))
    line = [" "] * available
    for n in range(0, len(stamps), every):
        at = n * step
        if at + size <= available:
            # A timestamp marks the end of its bucket; label where it starts.
            start = stamps[n] - (0 if live else bucket)
            line[at:at + size] = time.strftime(form, time.localtime(start))
    return " " * 11 + "".join(line).rstrip()


def histogram(values, rows, step, gap, form, style):
    top = nice(max(values, default=0))
    heights = [eighths(v, top, rows) for v in values]
    out = []
    for r in range(rows - 1, -1, -1):
        bars = "".join(BLOCKS[max(0, min(8, h - r * 8))] * (step - gap) + " " * gap
                       for h in heights)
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
    available = max(1, inner - 11)
    step = 1 if live else max(1, min(9, available // max(1, len(stamps))))
    gap = 1 if step > 1 else 0
    shown = max(1, available // step)
    out = []
    for n, (title, style) in enumerate((("↓ download", "down"), ("↑ upload", "up"))):
        series = [v[n] for v in values]
        if live:
            text = (f"now {rate(series[-1])}, peak {rate(max(series))} bit/s")
        else:
            text = (f"{amount(sum(series)) if sum(series) else '0 B'} total, busiest "
                    f"{PER[state.range]} {amount(max(series, default=0))}")
        out.append([(f"{title:<11}", style), (text, "")])
        out += histogram(series[-shown:], rows_high, step, gap,
                         axis_rate if live else axis_amount, style)
    bucket = BUCKET.get(state.range, 0)
    out.append([(axis(stamps[-shown:], bucket, step, available, live), "")])
    return out


def split(height):
    """(device rows, chart rows); 0 chart rows means no charts."""
    # 5 lines are borders, column titles and Internet; charts add 4 + twice their rows.
    for chart_rows in (4, 3, 2):
        devices = height - 5 - 4 - 2 * chart_rows
        if devices >= 3:
            return devices, chart_rows
    return height - 5, 0


def footer(state, width):
    if not (state.typing or state.filter):
        return KEYS if len(KEYS) <= width - 6 else SHORT_KEYS
    hint = "Enter keep  Esc clear" if state.typing else "Esc clears"
    typed = clean(state.filter) + ("▏" if state.typing else "")
    room = width - 4 - 2 - len("filter: ")
    while text_width(typed) > room:  # keep the end, where the typing happens
        typed = typed[1:]
    text = f"filter: {typed}"
    return f"{text}  {hint}" if text_width(f"{text}  {hint}") <= width - 6 else text


def help_frame(state, width, height):
    lines = []
    for text in HELP:
        indent = "  " if text.startswith("•") else " " * 17 if text[1:4] == "   " else ""
        lines += textwrap.wrap(text, width - 4, subsequent_indent=indent,
                               drop_whitespace=True) or [""]
    body = height - 2
    state.help_top = max(0, min(state.help_top, len(lines) - body))
    shown = lines[state.help_top:state.help_top + body]
    shown += [""] * (body - len(shown))
    note = "↑↓ scroll  ? close" if len(lines) > body else "? close"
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
    rows = state.rows()
    at = state.resolve(rows)
    visible, chart_rows = split(height)
    state.page = visible
    if at == 0:
        state.scroll = 0
    else:
        state.scroll = max(at - visible, min(state.scroll, at - 1))
    state.scroll = max(0, min(state.scroll, len(rows) - visible))
    c = columns(width, rng)

    mark = "range" if state.sort == "range" and not live else "now"
    titles = ["↓ now", "↑ now" + ("▾" if mark == "now" else ""),
              "" if live else f"↓ {rng}",
              "" if live else f"↑ {rng}" + ("▾" if mark == "range" else "")]
    unit = "rates in bit/s" if c["name"] > 15 else "bit/s"
    heading = table_row(c, "  ", unit, "", "", titles, "bold")

    net = state.samples[-1]["net"] if state.samples else None
    cells = [rate(net[0]), rate(net[1])] if net else ["…", "…"]
    history = state.history.get(rng)
    if live:
        cells += ["", ""]
    else:
        cells += [amount(n) for n in total(history["wan"])] if history else ["…", "…"]
    up = "online" if net and "live" not in state.errors else ""
    internet = table_row(c, "▶ " if at == 0 else "  ", "Internet", up, "", cells,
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
        cells += ["", ""] if live else (
            [amount(v) for v in row["total"]] if history else ["…", "…"])
        style = "sel" if n == at else "" if row["online"] else "dim"
        out.append(boxed(table_row(c, "▶ " if n == at else "  ", row["name"], row["point"],
                                   row["link"], cells, style), width))
    empty = "no device matches" if state.filter else "no devices"
    if not loaded:
        empty = state.errors.get(rng, "loading…")
    for n in range(len(shown), visible):
        out.append(boxed([("  " + empty if n == 0 else "", "dim")], width))

    if chart_rows:
        chosen = rows[at - 1]["name"] if at else "Internet"
        per = f"every {INTERVAL['live']} s" if live else f"per {PER[rng]}"
        note = f" {tabs} "
        # The name gives way before the period and the range tabs do.
        room = width - 4 - len(note) - len(per) - 5
        out.append(rule(width, "├", "┤", f"{cut(chosen, max(1, room))} · {per}", tabs))
        out += [boxed(line, width) for line in chart(state, chart_rows, width - 4)]
    out.append(rule(width, "└", "┘", footer(state, width)))
    return out


# Terminal

def worker(state, rng, fetch, errors, stop):
    failures = 0
    while not stop.is_set():
        started = time.monotonic()
        try:
            if rng == "live":
                state.add_live(fetch(), time.time())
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


def styles():
    out = {"": 0, "bold": curses.A_BOLD, "sel": curses.A_REVERSE, "dim": curses.A_DIM,
           "down": 0, "up": 0}
    if "NO_COLOR" not in os.environ:
        try:
            curses.use_default_colors()
            for n, (style, color) in enumerate((("down", curses.COLOR_CYAN),
                                                ("up", curses.COLOR_MAGENTA)), 1):
                curses.init_pair(n, color, -1)
                out[style] = curses.color_pair(n)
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
               "\x1b": "esc", "\x7f": "backspace", "\b": "backspace"}
    return special.get(key, key if isinstance(key, str) else "")


def interact(screen, state):
    attrs = styles()
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    if hasattr(curses, "set_escdelay"):
        curses.set_escdelay(25)
    screen.timeout(250)  # also how often new data and the clock appear
    while True:
        height, width = screen.getmaxyx()
        draw(screen, frame(state, width, height), attrs)
        try:
            key = screen.get_wch()
        except curses.error:
            continue  # no key within the timeout
        if state.press(key_name(key)):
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


def run(fetch_live, fetch_history, points, name, link, errors):
    """Show the display until q or Ctrl-C. Fetches happen on background threads."""
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    os.environ.setdefault("ESCDELAY", "25")
    avoid_repeat()
    state = State(points, name, link)
    stop = threading.Event()
    for rng in RANGES:
        fetch = fetch_live if rng == "live" else fetch_history
        threading.Thread(target=worker, args=(state, rng, fetch, errors, stop),
                         daemon=True).start()
    try:
        curses.wrapper(interact, state)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
