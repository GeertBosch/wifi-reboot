#!/usr/bin/env python3
"""Restart a Google/Nest Wifi mesh through the (unofficial) Google Home cloud API.

  setup      one-time Google sign-in, saves a token
  check      sign in and list the network; does not restart anything
  ping       ping each point from this Mac; show latency, loss, uptime and
             hardware (~10s)
  speed      measure the speed of the internet connection and between the main
             router and each point, with Google's own tests (~2m);
             --internet or --mesh to run only that part, --point NAME to test
             only between the main router and that point
  top        show internet usage per device, live and over the last hour, day or
             month, full screen; q to quit. Logs the same changes as monitor
  monitor    list the devices online, then show and log joins, leaves, moves and
             renames until Ctrl-C; --once to only list, --all to also log offline entries
             appearing in and disappearing from Google's list
  reboot     restart the whole network now; --point NAME to restart one point
  pause      cut off a device's internet access until you unpause it: pause NAME
  unpause    give a paused device its internet access back: unpause NAME
  rename     rename a device, as in Google Home: rename NAME NEW_NAME;
             --reset instead of a new name to go back to the automatic one
  install    run every night at 03:00 (launchd); --hour to change
  uninstall  remove the nightly job

API details from github.com/joep1000/nest-rebooter and
github.com/djtimca/googlewifi-api (both MIT), and from the endpoint notes in
github.com/spkon/ha_google_wifi.
"""
import argparse
import curses
import fcntl
import getpass
import json
import os
import plistlib
import random
import queue
import re
import secrets
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import gpsoauth
import requests

import wifi_top

HERE = Path(__file__).resolve().parent
CONFIG = Path.home() / ".config/wifi-reboot/config.json"
LOG = Path.home() / "Library/Logs/wifi-reboot.log"
EVENT_LOG = Path.home() / "Library/Logs/wifi-monitor.log"
LABEL = "local.wifi-reboot"
PLIST = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
API = "https://googlehomefoyer-pa.googleapis.com/v2"
VENDOR_URL = "https://www.wireshark.org/download/automated/data/manuf"
VENDOR_FILE = Path.home() / "Library/Caches/wifi-reboot/manuf"
ROUTER_IP = "192.168.86.1"
INTERNET_IPS = ("1.1.1.1", "8.8.8.8")  # what top pings: Cloudflare and Google
PING_ROUNDS = 10
PINGS_PER_ROUND = 5
LIST_SECONDS = 60  # between fetches of the whole device list, by top and monitor
SUMMARY_MINUTES = 10
BUSY_MBPS = 20  # ping notes traffic above this
# macOS runs a missed job when the Mac next wakes. Never let that turn into a
# mid-morning restart: scheduled runs only act this long after the set hour.
WINDOW_MINUTES = 90


class Failure(Exception):
    pass


def stamped(msg):
    return f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"


def log(msg):
    print(stamped(msg), flush=True)


def load():
    try:
        return json.loads(CONFIG.read_text())
    except FileNotFoundError:
        raise Failure("Not set up yet. Run: ./wifi-reboot setup")


def save(cfg):
    CONFIG.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=2)
    tmp.replace(CONFIG)


def access_token(cfg):
    res = gpsoauth.perform_oauth(
        cfg["email"], cfg["master_token"], cfg["android_id"],
        service="oauth2:https://www.googleapis.com/auth/accesspoints",
        app="com.google.android.apps.chromecast.app",
        client_sig="24bb24c05e47e0aefa68a58a766179d9b613a600",
    )
    if "Auth" not in res:
        raise Failure(f"Google rejected the saved sign-in ({res.get('Error', 'unknown')}). "
                      "Run setup again.")
    return res["Auth"]


def api(method, path, token, body=None):
    r = requests.request(method, API + path, timeout=30,
                         headers={"Authorization": f"Bearer {token}"},
                         json=(body or {}) if method in ("POST", "PUT") else None)
    if r.status_code != 200:
        raise Failure(f"Google API: {method} returned HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def point_name(ap):
    other = ap.get("accessPointSettings", {}).get("accessPointOtherSettings", {})
    name = other.get("roomData", {}).get("name") or other.get("apName") or "unnamed"
    return name.strip()


def networks(token):
    out = []
    for g in api("GET", "/groups?prettyPrint=false", token).get("groups", []):
        points = []
        for ap in g.get("accessPoints", []):
            points.append(point_name(ap))
        out.append({"id": g["id"], "points": points})
    return out


def saved_group(cfg, token):
    """Google's record of the network chosen in setup."""
    for g in api("GET", "/groups?prettyPrint=false", token).get("groups", []):
        if g["id"] == cfg["group_id"]:
            return g
    raise Failure("The saved network is gone. Run setup again.")


def is_main_router(ap):
    return bool(ap.get("accessPointProperties", {}).get("isGroupRoot"))


def fetch_status(ip, timeout):
    """A point's local status page. Raises Failure if unreadable."""
    url = f"http://{ip}/api/v1/status"
    try:
        if any(f and f.isatty() for f in (sys.stdin, sys.stdout, sys.stderr)):
            # Not curl, because Terminal shows every command that runs in its title bar.
            with requests.Session() as session:
                session.trust_env = False  # no proxy for local addresses
                page = session.get(url, timeout=timeout, allow_redirects=False).json()
        else:
            # curl, because macOS blocks Python from local devices in background jobs.
            res = subprocess.run(["/usr/bin/curl", "-sS", "-m", str(timeout), url],
                                 capture_output=True, text=True)
            if res.returncode:
                raise Failure(res.stderr.strip() or f"curl failed ({res.returncode})")
            page = json.loads(res.stdout)
    except requests.Timeout:
        raise Failure(f"no answer within {timeout} seconds")
    except ValueError:  # before RequestException, as the JSON error of requests is both
        raise Failure("unexpected response")
    except requests.RequestException as e:  # its own text is long and has the URL
        raise Failure(f"can't connect ({type(e).__name__})")
    if not isinstance(page, dict):
        raise Failure("unexpected response")
    return page


def status_page(ip):
    """A point's local status page, or {} if unreadable."""
    try:
        return fetch_status(ip, 4)
    except Failure:
        return {}


def point_status(ip):
    """The "system" part of a point's local status page, or {} if unreadable."""
    system = status_page(ip).get("system")
    return system if isinstance(system, dict) else {}


def has_wired(page, is_router):
    """Is something plugged into a point, by its status page? None if it doesn't say."""
    try:
        # The main router's other port is for the internet; other points use both for devices.
        return bool(page["system"]["lan0Link"]
                    or not is_router and page["wan"]["ethernetLink"])
    except (KeyError, TypeError):
        return None


def check_points(aps):
    """{point id: (uptime in seconds, is something plugged into it?)} for those that answer."""
    ips = {ap["id"]: ap.get("accessPointProperties", {}).get("ipAddress") for ap in aps}
    aps = [ap for ap in aps if ips[ap["id"]]]
    with ThreadPoolExecutor(max(1, len(aps))) as pool:
        pages = pool.map(lambda ap: status_page(ips[ap["id"]]), aps)
        return {ap["id"]: (page["system"].get("uptime"), has_wired(page, is_main_router(ap)))
                for ap, page in zip(aps, pages) if isinstance(page.get("system"), dict)}


def router_uptime():
    """Seconds since the main router booted, or None if it can't be read."""
    return point_status(ROUTER_IP).get("uptime")


def online():
    try:
        requests.head("https://www.google.com/generate_204", timeout=5)
        return True
    except requests.RequestException:
        return False


def wait_for(check, seconds, every=5):
    end = time.monotonic() + seconds
    while True:
        if check():
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(every)


def cmd_setup(_):
    print("""
1. In a private browser window open  https://accounts.google.com/EmbeddedSetup
2. Sign in with a Google account that is an Admin of your home in Google Home.
   Click "I agree". The page may then hang; that is expected.
3. Open the developer tools (Chrome: Cmd-Option-I), Application > Cookies >
   accounts.google.com, and copy the value of "oauth_token" (oauth2_4/...).
   It works once and expires within minutes.
""")
    email = input("Google account email: ").strip()
    cookie = getpass.getpass("oauth_token (hidden while you paste): ").strip().strip("\"'")
    cfg = {"email": email, "android_id": secrets.token_hex(8)}
    res = gpsoauth.exchange_token(email, cookie, cfg["android_id"])
    if "Token" not in res:
        raise Failure(f"Google refused the token ({res.get('Error', 'unknown')}). "
                      "Repeat the steps for a fresh one.")
    cfg["master_token"] = res["Token"]
    found = networks(access_token(cfg))
    if not found:
        raise Failure("Signed in, but this account sees no Wifi network. "
                      "Is it an Admin of the home in Google Home?")
    pick = 0
    if len(found) > 1:
        for i, n in enumerate(found, 1):
            print(f"  {i}. {', '.join(n['points'])}")
        pick = int(input("Which network? ")) - 1
        if not 0 <= pick < len(found):
            raise Failure("No such network.")
    cfg["group_id"] = found[pick]["id"]
    save(cfg)
    print(f"Saved. Network with {len(found[pick]['points'])} points: "
          f"{', '.join(found[pick]['points'])}")


def cmd_check(_):
    cfg = load()
    for n in networks(access_token(cfg)):
        if n["id"] == cfg["group_id"]:
            print(f"Sign-in works. Points: {', '.join(n['points'])}")
            break
    else:
        raise Failure("Sign-in works, but the saved network is gone. Run setup again.")
    up = router_uptime()
    print("Router uptime: " + (f"{up / 3600:.1f}h" if up is not None else "not readable"))


def ping_times(ip):
    """Round-trip times in ms of the pings that were answered."""
    out = subprocess.run(["/sbin/ping", "-c", str(PINGS_PER_ROUND), "-i", "0.01", "-t", "1", ip],
                         capture_output=True, text=True).stdout
    # Keyed by sequence number, so a duplicate reply doesn't count twice.
    return list(dict(re.findall(r"icmp_seq=(\d+) .*?time=([\d.]+)", out)).values())


def read_status(ip, statuses, errors):
    """Keep trying to read a point's status page; busy points can stall."""
    end = time.monotonic() + 30
    while time.monotonic() < end:
        try:
            statuses[ip] = fetch_status(ip, 3)["system"]
            return
        except Failure as e:
            errors[ip] = str(e)
        except KeyError:
            errors[ip] = "unexpected response"
        time.sleep(0.5)


def interface_to(ip):
    """The network interface this Mac uses to reach an address, such as en0."""
    out = subprocess.run(["/sbin/route", "-n", "get", ip], capture_output=True, text=True).stdout
    found = re.search(r"interface: (\S+)", out)
    return found[1] if found else None


def on_local_network(ip):
    """Does this Mac reach an address directly, rather than through a router or VPN?"""
    out = subprocess.run(["/sbin/route", "-n", "get", ip], capture_output=True, text=True).stdout
    return bool(re.search(r"interface: (?!utun|ppp|ipsec)", out)
                and not re.search(r"destination: default|flags: <.*\bGATEWAY\b", out))


def ping_internet(router):
    """(ms to the main router, ms to the internet) by one ping; None for no reply.

    Just None if this Mac doesn't reach the internet through that router, such as when it
    is elsewhere or uses a VPN. The fastest of two servers counts, as one can have trouble.
    """
    out = subprocess.run(["/sbin/route", "-n", "get", INTERNET_IPS[0]],
                         capture_output=True, text=True).stdout
    gateway = re.search(r"gateway: (\S+)", out)
    if not gateway or gateway[1] != router:
        return None
    pings = [subprocess.Popen(["/sbin/ping", "-c", "1", "-t", "2", ip], text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
             for ip in (router, *INTERNET_IPS)]
    found = [re.search(r"time=([\d.]+)", ping.communicate()[0]) for ping in pings]
    times = [float(t[1]) if t else None for t in found]
    return times[0], min((t for t in times[1:] if t is not None), default=None)


def check_same_network(ips):
    """Fail right away if this Mac is elsewhere, where the points can't answer."""
    if any(map(on_local_network, ips)):
        return
    # Some routers and VPNs do pass pings on, so give the points a second to answer.
    pings = [subprocess.Popen(["/sbin/ping", "-c", "1", "-t", "1", ip],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
             for ip in ips]
    if 0 in [ping.wait() for ping in pings]:
        return
    interface = interface_to(ips[0])
    mine = subprocess.run(["/usr/sbin/ipconfig", "getifaddr", interface or ""],
                          capture_output=True, text=True).stdout.strip()
    raise Failure("Not on the same network as the points.\n"
                  + (f"This Mac is at {mine}, the main router at {ips[0]}." if mine
                     else f"The main router is at {ips[0]}."))


def interface_bytes(interface):
    """Bytes this Mac has received and sent on an interface."""
    out = subprocess.run(["/usr/sbin/netstat", "-ibn", "-I", interface],
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split()
        if len(parts) > 9 and parts[2].startswith("<Link"):
            # Count from the end: the address column can be empty.
            return int(parts[-5]), int(parts[-2])
    return 0, 0


def wifi_scans(interface, start, end):
    """Did this Mac scan for Wi-Fi networks in this period, and who asked for it?"""
    since = datetime.fromtimestamp(start - 10)  # the request can precede the pings
    try:
        out = subprocess.run(
            ["/usr/bin/log", "show", "--start", f"{since:%Y-%m-%d %H:%M:%S}", "--style", "ndjson",
             "--predicate", 'process == "airportd" AND (eventMessage CONTAINS "BEGIN REQ [SCAN]"'
                            ' OR eventMessage CONTAINS "Apple80211Scan:")'],
            capture_output=True, text=True, timeout=10).stdout
    except subprocess.TimeoutExpired:
        return False, set()
    scanned, apps = False, set()
    for line in out.splitlines():
        try:
            event = json.loads(line)
            message = event["eventMessage"]
            when = datetime.strptime(event["timestamp"], "%Y-%m-%d %H:%M:%S.%f%z").timestamp()
        except (ValueError, KeyError):
            continue
        if when - 5 > end:
            break
        if scan := re.search(r"ifname\['(\w+)'\], total time \[([\d.]+)\]", message):
            took = float(scan[2])  # logged when done; near zero if nothing was scanned
            if scan[1] == interface and took > 0.1 and when > start and when - took < end:
                scanned = True
        elif when < end and (app := re.search(r"proc=(.+?) bundleID=", message)):
            settings = "com.apple.wifi-settings-extension" in message
            apps.add("System Settings" if settings else app[1])
    return scanned, apps


def watch_traffic(group_id, token, samples, done):
    """Collect Google's traffic figures, which it updates about every 5 seconds."""
    while not done.is_set():
        try:
            samples.append(api("GET", f"/groups/{group_id}/realtimeMetrics?prettyPrint=false",
                               token))
        except (Failure, requests.RequestException, ValueError):
            pass  # only used for a note
        done.wait(2)


def mbps(traffic):
    """(down, up) in Mbps from a Google traffic record."""
    return tuple(int(traffic.get(k, 0)) / 1e6 for k in ("receiveSpeedBps", "transmitSpeedBps"))


def traffic_notes(samples):
    """Describe the busiest moment; empty if the network was never busy."""
    busiest = max(samples, key=lambda s: sum(mbps(s.get("groupTraffic", {}))), default={})
    down, up = mbps(busiest.get("groupTraffic", {}))
    if down + up < BUSY_MBPS:
        return []
    # Google's figures lag, so this can be from a few seconds before the pings.
    notes = [f"internet traffic reached {down:.0f} Mbps down, {up:.0f} Mbps up "
             "during or just before the pings."]
    top = max(busiest.get("stationMetrics", []), key=lambda m: sum(mbps(m.get("traffic", {}))),
              default=None)
    if top and (speed := sum(mbps(top.get("traffic", {})))) >= 1:
        notes.append(f"the busiest device was {station_name(top.get('station', {}))}, "
                     f"at {speed:.0f} Mbps.")
    return notes


def cmd_ping(_):
    cfg = load()
    token = access_token(cfg)
    group = saved_group(cfg, token)
    # Main router first.
    aps = sorted(group.get("accessPoints", []), key=lambda a: not is_main_router(a))
    if not aps:
        raise Failure("Google lists no points for this network.")
    ips = [ap.get("accessPointProperties", {}).get("ipAddress") for ap in aps]
    check_same_network([ip for ip in ips if ip] or [ROUTER_IP])

    sent = PING_ROUNDS * PINGS_PER_ROUND
    print(f"Pinging {len(aps)} points from this Mac, {sent} times each", end="", flush=True)
    # Read the status pages meanwhile, each in its own thread, so one that stalls
    # affects no other. Daemon threads, so nothing waits for a dead point.
    statuses, errors = {}, {}
    readers = {ip: threading.Thread(target=read_status, args=(ip, statuses, errors), daemon=True)
               for ip in ips if ip}
    for reader in readers.values():
        reader.start()

    interface = interface_to(next((ip for ip in ips if ip), ROUTER_IP))
    samples, done = [], threading.Event()
    threading.Thread(target=watch_traffic, args=(cfg["group_id"], token, samples, done),
                     daemon=True).start()
    before = interface_bytes(interface) if interface else (0, 0)
    start = time.time()

    times = [[] for _ in aps]
    # Many short rounds in random order, so other traffic affects all points alike.
    # One point at a time: pinging them all at once adds 3-5 ms to the medians.
    # Only points that have yet to reply are pinged in the background after the
    # first round, because waiting for those takes a second each time.
    with ThreadPoolExecutor(PING_ROUNDS * len(aps)) as pool:
        for n in range(PING_ROUNDS):
            for ip, ms in random.sample(list(zip(ips, times)), len(ips)):
                if ip:
                    job = pool.submit(lambda ip, ms: ms.extend(map(float, ping_times(ip))), ip, ms)
                    if n == 0 or ms:
                        job.result()
            print(".", end="", flush=True)
    stop = time.time()
    after = interface_bytes(interface) if interface else (0, 0)
    end = time.monotonic() + 6
    for ip, ms in zip(ips, times):
        if ms:
            readers[ip].join(max(0, end - time.monotonic()))
    done.set()
    print(".", flush=True)

    row = "{:<20} {:<15} {:<9} {:>8} {:>6} {:>9} {:>9} {:>9}"
    print(row.format("POINT", "IP", "HARDWARE", "UPTIME", "LOSS", "MEDIAN", "P90", "MAX"))
    for ap, ip, ms in zip(aps, ips, times):
        status = statuses.get(ip, {})
        up = status.get("uptime")
        # Board codename, such as GALE (Google Wifi) or MISTRAL (Nest Wifi router).
        hardware = (status.get("hardwareId") or "?").split()[0]
        if ms:
            p90 = statistics.quantiles(ms, n=10, method="inclusive")[-1] if len(ms) > 1 else ms[0]
            delays = [f"{v:.1f} ms" for v in (statistics.median(ms), p90, max(ms))]
        else:
            delays = ["-"] * 3
        print(row.format(point_name(ap)[:20], ip or "?", hardware,
                         f"{up / 3600:.1f}h" if up is not None else "?",
                         f"{100 * (sent - len(ms)) / sent:.0f}%" if ip else "-", *delays))
    for ap, ip, ms in zip(aps, ips, times):
        if ms and ip not in statuses:
            print(f"No status page from {point_name(ap)}: {errors.get(ip, 'no answer yet')}")
    notes = traffic_notes(samples)
    down, up = ((a - b) * 8 / 1e6 / (stop - start) for a, b in zip(after, before))
    if down + up >= BUSY_MBPS:
        notes.append(f"this Mac itself averaged {down:.0f} Mbps down, {up:.0f} Mbps up.")
    if notes:
        notes.append("times may be higher than usual because of this traffic.")
    scanned, apps = wifi_scans(interface, start, stop)
    if scanned:
        notes.append("this Mac scanned for Wi-Fi networks during the pings, "
                     "P90 and MAX may be affected.")
        if "System Settings" in apps:
            notes.append("the scan was caused by the System Settings Wi-Fi pane "
                         "-- close it and try again.")
        elif apps:
            notes.append(f"the scan was caused by {', '.join(sorted(apps))}.")
    for note in notes:
        print(f"Note: {note}")
    silent = [point_name(ap) for ap, ms in zip(aps, times) if not ms]
    if silent:
        raise Failure(f"No ping replies from: {', '.join(silent)}")


def run_operation(path, call, what, seconds, *body):
    """Start an operation and wait until Google reports it done."""
    # Sent exactly once: a retry could start a second test alongside the first.
    res = call("POST", path, *body)
    op = res.get("operation") or res
    end = time.monotonic() + seconds
    while (state := op.get("operationState")) != "DONE":
        if state in ("ERROR", "FAILED", "CANCELLED"):
            raise Failure(f"{what} failed ({state})")
        if time.monotonic() > end:
            raise Failure(f"{what} did not finish within {seconds} seconds")
        time.sleep(1)
        op = {**op, **call("GET", f"/operations/{op['operationId']}?prettyPrint=false")}


def new_result(latest, before):
    """Wait for a stored result other than the one from an earlier test."""
    end = time.monotonic() + 15
    while (after := latest()) in (before, None):
        if time.monotonic() > end:
            raise Failure("the test finished, but Google stored no new result")
        time.sleep(1)
    # Google stores a negative speed when a test is aborted.
    if min(after[1:]) <= 0:
        raise Failure(f"the test was aborted (code {min(after[1:])})")
    return [bps / 1e6 for bps in after[1:]]


def internet_speed(group_id, call):
    """Measure the main router's internet connection: [down, up] in Mbps."""
    def latest():
        # Google answers HTTP 500 when asked for more than one result here.
        res = call("GET", f"/groups/{group_id}/speedTestResults?maxResultCount=1")
        return max(((r["timestamp"], int(r.get("receiveWanSpeedBps", 0)),
                     int(r.get("transmitWanSpeedBps", 0)))
                    for r in res.get("speedTestResults", [])), default=None)

    before = latest()
    run_operation(f"/groups/{group_id}/wanSpeedTest?prettyPrint=false", call, "the test", 120)
    return new_result(latest, before)


def mesh_speed(group_id, ap_id, root_id, call):
    """Measure the speed between the main router and a point: [Mbps]."""
    def latest():
        res = call("GET", f"/groups/{group_id}/meshSpeedTestResults?maxResultCount=50")
        return max(((r["timestamp"], int(r.get("receiveSpeedBps", 0)))
                    for r in res.get("speedTestResults", []) if r["clientApId"] == ap_id),
                   default=None)

    before = latest()
    # Put the main router in speed test mode first, for every test. Without a
    # server to talk to, the point gives up and Google stores a negative speed.
    run_operation(f"/accesspoints/{root_id}/localSpeedTest?prettyPrint=false", call,
                  "preparing the main router", 20)
    run_operation(f"/accesspoints/{ap_id}/meshSpeedTest?serverApId={root_id}&prettyPrint=false",
                  call, "the test", 60)
    return new_result(latest, before)


def device_speed(i, source):
    """Measure the speed from the point a device is on to that device: [Mbps]."""
    station = source.stations().get(i)
    if not station or not station.get("connected"):
        raise Failure("the device is offline")
    point = wifi_top.point_id(station)
    if not point:  # Google would report the test done, but store no result
        raise Failure("wired devices can't be tested")

    def latest():
        return max(((r["timestamp"], int(r.get("throughputBps", 0)))
                    for r in source.device_speeds().get("stationResults", [])
                    if r.get("stationId") == i), default=None)

    before = latest()
    run_operation(f"/accesspoints/{point}/wifiblasterSpeedTest?prettyPrint=false", source.call,
                  "the test", 30, {"stationIds": [i]})
    return new_result(latest, before)


def cmd_speed(args):
    cfg = load()
    source = UsageSource(cfg, access_token(cfg))
    group_id = cfg["group_id"]
    aps = saved_group(cfg, source.token).get("accessPoints", [])
    chosen = None
    if args.point is not None:
        chosen = find_point(aps, args.point)
        if is_main_router(chosen):
            raise Failure(f"{point_name(chosen)} is the main router. "
                          "To test its internet connection, use --internet.")
    failed = []

    def report(name, measure):
        print(f"  {name[:20]:<20} ", end="", flush=True)
        try:
            print(measure(), flush=True)
        except (Failure, requests.RequestException) as e:
            failed.append(name)
            print(f"FAILED: {e}", flush=True)

    # One test at a time: simultaneous tests would compete with each other.
    if not args.mesh and not chosen:
        print("Speed between the main router and the internet:", flush=True)
        report("Internet", lambda: "{:6.0f} Mbps down, {:.0f} Mbps up".format(
            *internet_speed(group_id, source.call)))
    if not args.internet:
        roots = [ap for ap in aps if is_main_router(ap)]
        if len(roots) != 1:
            raise Failure("Could not tell which point is the main router.")
        root = roots[0]
        points = [chosen] if chosen else [ap for ap in aps if ap is not root]
        if points:
            print(f"Speed between the main router ({point_name(root)}) and "
                  f"{'one' if chosen else 'each'} point:", flush=True)
        elif args.mesh:
            raise Failure("This network has only a main router, so there is no mesh to test.")
        for ap in points:
            report(point_name(ap), lambda: "{:6.0f} Mbps".format(
                *mesh_speed(group_id, ap["id"], root["id"], source.call)))
    if failed:
        raise Failure(f"Could not test: {', '.join(failed)}")


def mac_addresses(ips):
    """{IP: MAC} for devices on the local network; Google hides MACs."""
    # A ping makes this Mac look up the MAC, even if the device ignores the ping.
    pings = [subprocess.Popen(["/sbin/ping", "-c", "2", "-t", "2", ip],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
             for ip in ips]
    for ping in pings:
        ping.wait()
    out = subprocess.run(["/usr/sbin/arp", "-an"], capture_output=True, text=True).stdout
    macs = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) > 3 and ":" in parts[3]:
            macs[parts[1].strip("()")] = ":".join(b.zfill(2) for b in parts[3].split(":"))
    return macs


def parse_vendors(text):
    """{prefix as hex digits: vendor}; most are 6 digits long, some 7 or 9."""
    out = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if line.startswith("#") or len(parts) < 2:
            continue
        prefix, _, bits = parts[0].partition("/")
        out[prefix.replace(":", "").lower()[:int(bits or 24) // 4]] = parts[-1]
    return out


def load_vendors():
    """The public vendor list, downloaded once. Lookups stay on this Mac."""
    try:
        return parse_vendors(VENDOR_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    try:
        r = requests.get(VENDOR_URL, timeout=30)
        r.raise_for_status()
        text = r.content.decode("utf-8")
        vendors = parse_vendors(text)
        if len(vendors) < 10000:
            raise ValueError("unexpected content")
        VENDOR_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = VENDOR_FILE.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(VENDOR_FILE)
        return vendors
    except (requests.RequestException, OSError, ValueError) as e:
        print(f"Could not get the vendor list, so vendors are not shown: {e}", file=sys.stderr)
        return {}


def vendor(mac, vendors):
    if not mac:
        return ""
    # This bit marks an address made up by the device, as Apple devices do.
    if int(mac[:2], 16) & 2:
        return "(private address)"
    digits = mac.replace(":", "")
    return next((vendors[digits[:n]] for n in (9, 7, 6) if digits[:n] in vendors), "")


seen_names = {}  # device id -> own name, of every device seen since the start
shared_names = set()  # the names in there that several devices have


def own_name(s):
    """What a device is called, or "" for nothing; several can have the same name."""
    name = s.get("friendlyName", "")
    return s.get("dhcpHostname", "").strip("*") if name in ("", "Unnamed device") else name


def same_name(name):
    """The form of a name to compare: "watch " is the same as "Watch"."""
    return name.strip().casefold()


def remember_names(found):
    """Learn from {id: device} which names are shared; returns the same devices.

    Names are never forgotten, as Google's list drops and re-adds offline devices.
    """
    global shared_names
    seen_names.update({i: same_name(own_name(s)) for i, s in found.items()})
    counts = Counter(list(seen_names.values()))  # a copy, as other threads can add names
    shared_names = {name for name, count in counts.items() if count > 1}
    return found


def station_code(i):
    """The end of a device's id, which tells namesakes apart."""
    return i[-6:]


def station_name(s):
    """A device's name, with the end of its id if it has none or shares it."""
    name = own_name(s)
    if not name or same_name(name) in shared_names:
        name = f"{name.strip() or 'unnamed'} ({station_code(s['id'])})"
    return name


def station_event(event, i, text):
    """A message about the device with this id."""
    return f"{event:<11}  {station_code(i)}  {text}"


def station_link(s):
    if s.get("connectionType") == "WIRED":
        return "wired"
    return {"BAND_2400_MHZ": "2.4 GHz", "BAND_5000_MHZ": "5 GHz",
            "BAND_6000_MHZ": "6 GHz"}.get(s.get("wirelessBand"), "?")


def duration(seconds):
    seconds = max(0, int(seconds))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds / size:.1f}{unit}"
    return f"{seconds}s"


class ListHistory:
    """When entries entered and left Google's list while this program was running."""

    def __init__(self, found):
        self.start = time.monotonic()
        self.listed = dict.fromkeys(found)  # id: time it appeared, None = from the start
        self.gone = {}  # id: time it disappeared
        self.returns = {}  # id: number of times it came back
        self.online = {}  # id: clock time it was last seen online
        self.names = {}  # id: (Google's name, own name, name as shown) when last listed
        self.note_online(found)
        self.renames(found)

    def renames(self, new):
        """Messages for devices with another name than when they were last listed.

        Offline ones count too. A name that only comes from the device's hostname doesn't,
        as Google can leave that out.
        """
        out = []
        for i, s in new.items():
            name = s.get("friendlyName", ""), own_name(s), station_name(s)
            before = self.names.get(i, name)
            if name[0] != before[0] and name[1] != before[1]:
                automatic = name[0] == s.get("automaticFriendlyName")
                out.append(station_event("RENAMED", i, f"{before[2]} -> {name[2]}"
                                         + ("  (automatic name)" if automatic else "")))
            self.names[i] = name
        return sorted(out)

    def note_online(self, found):
        self.online.update((i, time.time()) for i, s in found.items() if s.get("connected"))

    def activity(self, i, s):
        """Last activity of an offline device, according to Google or to this program."""
        times = [t for t in (wifi_top.last_seen(s), self.online.get(i)) if t]
        if times:
            return f"last active {duration(time.time() - max(times))} ago"
        return f"never online in {duration(time.monotonic() - self.start)} of monitoring"

    def update(self, old, new):
        """Record the difference and return messages about offline entries."""
        now, out = time.monotonic(), []
        for i in new.keys() - old.keys():
            self.listed[i] = now
            if i in self.gone:
                self.returns[i] = self.returns.get(i, 0) + 1
                note = f"back after {duration(now - self.gone[i])}, return #{self.returns[i]}"
            else:
                note = "first time since monitoring began"
            if not new[i].get("connected"):  # otherwise it is reported as JOINED
                out.append(station_event("APPEARED", i, f"{station_name(new[i])}  "
                                         f"{self.activity(i, new[i])}  ({note})"))
        for i in old.keys() - new.keys():
            self.gone[i] = now
            since = self.listed[i]
            note = (f"listed for {duration(now - since)}" if since is not None
                    else f"listed for at least {duration(now - self.start)}")
            if not old[i].get("connected"):  # otherwise it is reported as LEFT
                out.append(station_event("DISAPPEARED", i, f"{station_name(old[i])}  "
                                         f"{self.activity(i, old[i])}  ({note})"))
        return sorted(out)


def print_stations(found, points, vendors):
    online = [s for s in found.values() if s.get("connected")]
    macs = mac_addresses([s["ipAddress"] for s in online if s.get("ipAddress")])
    row = "{:<28} {:<15} {:<8} {:<16} {:<17} {}"
    print(row.format("DEVICE", "IP", "LINK", "POINT", "MAC", "VENDOR"))
    for s in sorted(online, key=lambda s: (wifi_top.point_label(s, points),
                                           station_name(s).lower())):
        mac = macs.get(s.get("ipAddress"), "")
        print(row.format(station_name(s)[:28], s.get("ipAddress", "?"), station_link(s),
                         wifi_top.point_label(s, points)[:16], mac,
                         vendor(mac, vendors)).rstrip())
    print(f"{len(online)} online, {len(found) - len(online)} offline entries remembered by Google",
          flush=True)


def station_changes(old, new, offline, history, points, vendors):
    """Messages for devices that joined, left or moved between two online lists.

    offline has the last records of devices while offline, for when they were last active.
    """
    out = []
    joined, left, moved = wifi_top.compare(old, new, points)
    macs = mac_addresses([new[i]["ipAddress"] for i in joined if new[i].get("ipAddress")]
                         ) if joined else {}
    for i in joined:
        s = new[i]
        mac = macs.get(s.get("ipAddress"), "")
        maker = vendor(mac, vendors)
        known = i in offline or i in history.online
        earlier = history.activity(i, offline.get(i, {})) if known else "was not in Google's list"
        out.append(station_event("JOINED", i, f"{station_name(s)}  {s.get('ipAddress', '?')}  "
                                 f"{station_link(s)}  {wifi_top.point_label(s, points)}  "
                                 + (f"{mac}  " if mac else "") + (f"{maker}  " if maker else "")
                                 + f"({earlier})"))
    for i in left:
        out.append(station_event("LEFT", i, station_name(old[i])))
    for i in moved:
        a, b = (wifi_top.point_label(s, points) for s in (old[i], new[i]))
        out.append(station_event("MOVED", i, f"{station_name(new[i])}  {a} -> {b}"))
    return sorted(out)


class EventLog:
    """The file with the events that top and monitor see.

    If several of them run at the same time, only one writes, so that nothing is in there
    twice. When that one ends, the next event goes to another.
    """

    def __init__(self, path, warn):
        self.path, self.warn = path, warn  # warn is called once, if writing fails
        self.file = None  # open and locked while this is the one that writes
        self.failed = False
        self.attempt(self.acquire)  # to warn right away if it's not possible

    def attempt(self, action):
        try:
            action()
        except OSError as e:
            if not self.failed:
                self.warn(f"Can't write {self.path}, so changes are not logged there: {e}")
            self.failed = True

    def acquire(self):
        """Try to become the one that writes: did that work?"""
        if self.file:
            try:
                if os.path.samestat(os.fstat(self.file.fileno()), os.stat(self.path)):
                    return True
            except FileNotFoundError:
                pass
            self.close()  # the file was deleted or replaced
        self.path.parent.mkdir(parents=True, exist_ok=True)
        file = open(self.path, "a", encoding="utf-8", errors="replace")
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            file.close()
            return False
        except OSError:
            file.close()
            raise
        self.file = file
        return True

    def write(self, line):
        def append():
            if self.acquire():
                self.file.write(line + "\n")
                self.file.flush()

        self.attempt(append)

    def close(self):
        if self.file:
            file, self.file = self.file, None
            file.close()


class Watcher:
    """Follows the devices for top and monitor, and reports what changes.

    Google's live figures tell which devices are online and where, but leave out the
    offline ones. Those come from the whole list, which is larger and fetched less often.
    fetch_list returns that list, found is the first one, and emit gets each message.
    """

    def __init__(self, fetch_list, found, points, vendors, emit, offline_entries=False):
        self.fetch_list, self.found, self.points, self.vendors = fetch_list, found, points, vendors
        self.emit, self.offline_entries = emit, offline_entries
        self.online = wifi_top.online_stations({}, found, station_link)
        self.offline = {i: s for i, s in found.items() if not s.get("connected")}
        self.history = ListHistory(found)
        self.returned, self.since, self.listed = 0, time.monotonic(), time.monotonic()
        self.failing = set()  # what can't be read at the moment

    def check(self, fetch_live):
        """Process one response with live figures, and the whole list if it is time for that."""
        if not self.attempt("online devices", lambda: self.update_online(
                wifi_top.parse_live(fetch_live(), 0)[1])):
            return
        if time.monotonic() - self.listed >= LIST_SECONDS:
            self.listed = time.monotonic()
            self.attempt("device list", lambda: self.update_list(self.fetch_list()))
        self.summarize()

    def attempt(self, what, update):
        """Emit the messages that update returns, or that it failed: did it work?"""
        try:
            messages = update()
        except Exception as e:  # top can't show a traceback, and the next time may work
            if what not in self.failing:
                known = isinstance(e, (Failure, requests.RequestException))
                self.emit(f"Can't read the {what}, will keep trying: "
                          + (str(e) if known else f"internal error: {type(e).__name__}: {e}"))
            self.failing.add(what)
            return False
        if what in self.failing:
            self.emit(f"Can read the {what} again.")
            self.failing.remove(what)
        for msg in messages:
            self.emit(msg)
        return True

    def update_online(self, stations):
        """Messages for devices that were renamed, joined, left or moved."""
        now = wifi_top.online_stations(self.online, stations, station_link)
        # Renames first, as the other messages can have the new name.
        messages = self.history.renames(stations)
        messages += station_changes(self.online, now, self.offline, self.history, self.points,
                                    self.vendors)
        self.history.note_online(now)
        self.online = now
        return messages

    def update_list(self, new):
        """Messages for offline devices that were renamed, and for entries if asked for."""
        # Only the live figures count for online devices, as this list can be newer or older.
        messages = self.history.renames({i: s for i, s in new.items() if i not in self.online})
        entries = self.history.update(self.found, new)  # always, to keep the history right
        offline = {i: s for i, s in new.items() if not s.get("connected")}
        # Offline entries that pop up in the list without any device joining
        self.returned += len(offline.keys() - self.found.keys())
        self.offline.update(offline)
        self.found = new
        return messages + (entries if self.offline_entries else [])

    def summarize(self):
        minutes = (time.monotonic() - self.since) / 60
        if minutes < SUMMARY_MINUTES:
            return
        up = router_uptime()
        self.emit(f"SUMMARY {len(self.online)} online, {len(self.found)} listed, "
                  f"{self.returned / minutes:.1f} offline entries reappearing per minute, router up "
                  + (f"{up / 3600:.1f}h" if up is not None else "unknown"))
        self.returned, self.since = 0, time.monotonic()


class UsageSource:
    """Google's usage figures, for threads that run longer than a sign-in lasts."""

    # Range: (seconds per record, seconds to ask for). Google offers no other record
    # sizes. Minute records arrive over 10 minutes late, so ask for more than an hour;
    # the display keeps the newest hour.
    HISTORY = {"1h": (60, 5400), "24h": (3600, 86400), "30d": (86400, 30 * 86400)}

    def __init__(self, cfg, token):
        self.cfg, self.token = cfg, token
        self.lock = threading.Lock()

    def get(self, path):
        return self.call("GET", f"/groups/{self.cfg['group_id']}/{path}")

    def call(self, method, path, *body):
        """One API request. Only a refused sign-in, which does nothing, is tried again."""
        token = self.token
        try:
            try:
                return api(method, path, token, *body)
            except Failure as e:
                if "HTTP 401" not in str(e):
                    raise
            with self.lock:  # the sign-in expired; only one thread needs to renew it
                if self.token == token:
                    self.token = access_token(self.cfg)
            return api(method, path, self.token, *body)
        except requests.RequestException as e:  # its own text is long and has the URL
            raise Failure(f"can't reach Google ({type(e).__name__})")

    def stations(self):
        found = self.get("stations?prettyPrint=false").get("stations", [])
        return remember_names({s["id"]: s for s in found})

    def live(self):
        response = self.get("realtimeMetrics?prettyPrint=false")
        try:  # a new device can have the name of another
            remember_names(wifi_top.parse_live(response, 0)[1])
        except (ValueError, TypeError, AttributeError):
            pass  # top reports a response it can't read
        return response

    def speeds(self):
        """The stored results of mesh speed tests; doesn't run any."""
        return self.get("meshSpeedTestResults?maxResultCount=50&prettyPrint=false")

    def device_speeds(self):
        """The stored results of device speed tests; doesn't run any."""
        # Unlike the other results, Google refuses maxResultCount here.
        return self.get("wifiblasterSpeedTestResults?prettyPrint=false")

    def speed_test(self):
        """The stored result of the last internet speed test; doesn't run one."""
        # Google answers HTTP 500 when asked for more than one result here.
        return self.get("speedTestResults?maxResultCount=1&prettyPrint=false")

    def status(self):
        """Google's view of the internet connection and the points: are they online?"""
        return self.get("status?prettyPrint=false")

    def history(self, rng):
        size, span = self.HISTORY[rng]
        end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        start = end - timedelta(seconds=span)
        return self.get(f"historicalUsage?dateRange.startTimestamp={start:%Y-%m-%dT%H:%M:%SZ}"
                        f"&dateRange.endTimestamp={end:%Y-%m-%dT%H:%M:%SZ}"
                        f"&granularity={size}&prettyPrint=false")


def cmd_top(_):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Failure("top needs a terminal")
    cfg = load()
    token = access_token(cfg)
    group = saved_group(cfg, token)
    aps = group["accessPoints"]
    network = group.get("groupSettings", {}).get("wlanSettings", {}).get("privateSsid", "")
    by_id = {ap["id"]: ap for ap in aps}
    points = {i: point_name(ap) for i, ap in by_id.items()}
    router = next((ap["id"] for ap in aps if is_main_router(ap)), None)
    router_ip = (by_id[router].get("accessPointProperties", {}).get("ipAddress")
                 if router else None) or ROUTER_IP
    source = UsageSource(cfg, token)
    vendors = load_vendors()  # before the display starts, because it can print
    found = source.stations()  # has the names of offline devices too, to tell namesakes apart
    problems = []  # shown at the end, as the display would hide them
    events = EventLog(EVENT_LOG, problems.append)
    watcher = Watcher(source.stations, found, points, vendors,
                      lambda msg: events.write(stamped(msg)))
    responses = queue.SimpleQueue()  # the display and the watcher share the live figures

    def live():
        try:
            response = source.live()
        except Exception as e:
            responses.put(e)
            raise
        responses.put(response)
        return response

    def next_live():
        response = responses.get()
        if isinstance(response, Exception):
            raise response
        return response

    def watch():  # on its own thread, as looking up MAC addresses takes seconds
        while True:
            watcher.check(next_live)

    def lookup(ips):
        return {ip: (mac, vendor(mac, vendors)) for ip, mac in mac_addresses(ips).items()}

    def measure(target):
        group_id = cfg["group_id"]
        if target is None:
            return internet_speed(group_id, source.call)
        if target in by_id:
            return mesh_speed(group_id, target, router, source.call)
        return device_speed(target, source)

    threading.Thread(target=watch, daemon=True).start()
    try:
        wifi_top.run(live, source.history, points, station_name, station_link, (Failure,),
                     router, lookup, source.speeds,
                     lambda point: restart_point(by_id[point], source.call),
                     lambda i, pause: pause_station(i, pause, source), is_this_mac,
                     lambda: check_points(aps), source.speed_test, measure,
                     source.device_speeds, network,
                     lambda i, name: rename_station(i, name, source),
                     lambda: ping_internet(router_ip), source.status)
    except curses.error as e:
        raise Failure(f"this terminal can't show top ({e})")
    finally:
        for problem in problems:
            print(problem, file=sys.stderr)


def cmd_monitor(args):
    cfg = load()
    token = access_token(cfg)
    group = saved_group(cfg, token)
    points = {ap["id"]: point_name(ap) for ap in group["accessPoints"]}
    source = UsageSource(cfg, token)
    found = source.stations()
    vendors = load_vendors()
    print_stations(found, points, vendors)
    if args.once:
        return
    print(f"\nWatching every {args.interval}s; summary every {SUMMARY_MINUTES}m. "
          f"Also logged to {EVENT_LOG}. Ctrl-C to stop.", flush=True)
    events = EventLog(EVENT_LOG, lambda problem: print(problem, file=sys.stderr))

    def emit(msg):
        line = stamped(msg)
        print(line, flush=True)
        events.write(line)

    try:
        watcher = Watcher(source.stations, found, points, vendors, emit, args.all)
        while True:
            time.sleep(args.interval)
            watcher.check(source.live)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        events.close()


def positive(text):
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def in_window(now, hour):
    return 0 <= (now.hour * 60 + now.minute - hour * 60) % 1440 < WINDOW_MINUTES


def find_point(aps, name):
    """The point with exactly this name, or else the only one whose name contains it."""
    wanted = name.strip().casefold()
    found = [ap for ap in aps if point_name(ap).casefold() == wanted]
    if wanted and not found:
        found = [ap for ap in aps if wanted in point_name(ap).casefold()]
    if len(found) == 1:
        return found[0]
    if found:
        names = ", ".join(sorted(map(point_name, found)))
        raise Failure(f"Several points match {name!r}: {names}")
    names = ", ".join(sorted(map(point_name, aps)))
    raise Failure(f"No point matches {name!r}. The points are: {names}")


def restart_point(ap, call):
    """Restart one point and wait until it is back: a message about the result."""
    name, ip = point_name(ap), ap.get("accessPointProperties", {}).get("ipAddress")

    def uptime():
        return point_status(ip).get("uptime") if ip else None

    before = uptime()
    # Sent exactly once: retrying after a timeout could restart the point twice.
    sent = time.monotonic()
    res = call("POST", f"/accesspoints/{ap['id']}/reboot?prettyPrint=false")
    state = res.get("operation", {}).get("operationState")
    if state in ("ERROR", "FAILED", "CANCELLED"):
        raise Failure(f"Google did not restart {name} ({state})")
    if before is None:
        return (f"Google accepted the restart of {name}. This Mac can't read the point's "
                "uptime, so can't confirm it.")

    def restarted():
        up = uptime()
        return up is not None and up < time.monotonic() - sent + 5 and up < before

    if not wait_for(restarted, 480):
        raise Failure(f"no sign within 8 minutes that {name} restarted")
    if is_main_router(ap) and not wait_for(online, 180):
        raise Failure(f"{name} restarted, but the internet is not back")
    return f"{name} restarted and is back after {time.monotonic() - sent:.0f}s."


def cmd_reboot(args):
    if args.point is not None:
        cfg = load()
        source = UsageSource(cfg, access_token(cfg))
        ap = find_point(saved_group(cfg, source.token).get("accessPoints", []), args.point)
        log(f"Restarting {point_name(ap)}."
            + (" It is the main router, so the whole network goes offline."
               if is_main_router(ap) else ""))
        log(restart_point(ap, source.call))
        return
    if args.scheduled_hour is not None and not in_window(datetime.now(), args.scheduled_hour):
        log("Skipped: the Mac was asleep at the scheduled time.")
        return
    cfg = load()
    if not wait_for(online, 120):  # WiFi needs a moment after the Mac wakes
        raise Failure("No internet connection, so the restart could not be requested.")
    token = access_token(cfg)
    before = router_uptime()
    log("Requesting restart. Router uptime before: "
        + (f"{before / 3600:.1f}h" if before is not None else "unknown"))
    # Sent exactly once: retrying after a timeout could restart the network twice.
    sent = time.monotonic()
    res = api("POST", f"/groups/{cfg['group_id']}/reboot?prettyPrint=false", token)
    log(f"Google accepted it: {res.get('operation', {}).get('operationState', res)}")
    if before is not None:
        def restarted():
            up = router_uptime()
            return up is not None and up < time.monotonic() - sent + 5 and up < before
    else:
        # macOS can block background jobs from reaching local devices. Then the
        # connection dropping is the sign that the restart happened.
        def restarted():
            return not online()

    if not wait_for(restarted, 480, every=5 if before is not None else 2):
        raise Failure("No sign of a restart within 8 minutes.")
    if not wait_for(online, 180):
        raise Failure("The network went down, but the internet is not back.")
    log(f"Confirmed: restarted and online after {time.monotonic() - sent:.0f}s.")


def find_station(found, name):
    """The device with a name, as top and monitor show it, or an IP address."""
    wanted = same_name(name)
    named = [s for s in found.values()
             if wanted and wanted in (same_name(station_name(s)), same_name(own_name(s)))]
    matches = [s for s in found.values() if wanted and s.get("ipAddress") == wanted] or named
    if len(matches) == 1:
        return matches[0]
    if matches:
        places = ", ".join(sorted(f"{station_name(s)} {s.get('ipAddress') or 'offline'}"
                                  for s in matches))
        raise Failure(f"Several devices are called {name!r}: {places}. "
                      "Use the name with the code, or an IP address.")
    near = sorted({station_name(s) for s in found.values()
                   if wanted and wanted in station_name(s).casefold()})
    raise Failure(f"No device is called {name!r}. "
                  + (f"Similar names: {', '.join(near)}" if near
                     else "To list the online devices, run: wifi-reboot monitor --once"))


def is_this_mac(station):
    out = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True).stdout
    mine = set(re.findall(r"^\s+inet (\S+)", out, re.M))
    return not mine.isdisjoint([station.get("ipAddress"), *(station.get("ipAddresses") or [])])


def pause_station(i, pause, source):
    """Pause or unpause a device and wait until Google shows it: a message about the result."""
    station = source.stations().get(i)
    if not station:
        raise Failure("this device is no longer in Google's list")
    name, online = station_name(station), station.get("connected")
    if pause and is_this_mac(station):
        raise Failure(wifi_top.NOT_SELF)  # it might then be unable to unpause itself
    now = wifi_top.paused(station, time.time())
    if online and bool(now) == pause:
        return f"{name} is already {now}." if pause else f"{name} is not paused."
    res = source.call("PUT", f"/groups/{source.cfg['group_id']}/stationBlocking?prettyPrint=false",
                      {"blocked": pause, "stationId": i})
    word = "paused" if pause else "unpaused"
    state = res.get("operation", {}).get("operationState")
    if state in ("ERROR", "FAILED", "CANCELLED"):
        raise Failure(f"{name} is not {word}: Google reports {state}")
    if not online:  # Google then only says that it is offline
        return f"Google accepted it, but can't confirm that {name} is {word} while it is offline."

    def changed():
        try:
            new = source.stations().get(i, {})
        except Failure:  # the change itself was accepted, so just look again
            return False
        return bool(new.get("connected")) and bool(wifi_top.paused(new, 0)) == pause

    if not wait_for(changed, 30, every=1):
        raise Failure(f"Google accepted it, but doesn't show {name} as {word} after 30 seconds."
                      + ("" if pause else " A schedule in Google Home may still pause it."))
    return f"{name} is {word}."


def cmd_pause(args, pause=True):
    cfg = load()
    source = UsageSource(cfg, access_token(cfg))
    print(pause_station(find_station(source.stations(), args.name)["id"], pause, source))


def cmd_unpause(args):
    cmd_pause(args, pause=False)


def rename_station(i, name, source):
    """Rename a device, or restore its automatic name if name is empty, and wait until
    Google shows it: (a message about the result, the name Google has now)."""
    station = source.stations().get(i)
    if not station:
        raise Failure("this device is no longer in Google's list")
    old, before = station_name(station), station.get("friendlyName", "")
    name = " ".join(name.split())
    wanted = name or station.get("automaticFriendlyName", "")
    if before == wanted:
        return f"{old} already has {'that' if name else 'its automatic'} name.", before
    path = f"/groups/{source.cfg['group_id']}/stations/{i}/stationName?prettyPrint=false"
    if name:
        source.call("PUT", path, {"name": name})
    else:
        source.call("DELETE", path)
    new = station

    def changed():
        nonlocal new
        try:
            new = source.stations().get(i, station)
        except Failure:  # the change itself was accepted, so just look again
            return False
        # Not only the wanted name: Google might store it in another form.
        return new.get("friendlyName", "") != before

    if not wait_for(changed, 30, every=1):
        raise Failure(f"Google accepted it, but still shows {old} after 30 seconds.")
    return f"{old} is now called {station_name(new)}.", new.get("friendlyName", "")


def cmd_rename(args):
    if not args.reset and not args.new_name.strip():
        raise Failure("The new name is empty. To restore the automatic name, use --reset.")
    cfg = load()
    source = UsageSource(cfg, access_token(cfg))
    i = find_station(source.stations(), args.name)["id"]
    print(rename_station(i, "" if args.reset else args.new_name, source)[0])


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def cmd_install(args):
    load()
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL,
        # caffeinate keeps the Mac awake until the job is finished
        "ProgramArguments": ["/usr/bin/caffeinate", "-i", str(HERE / "wifi-reboot"),
                             "reboot", "--scheduled-hour", str(args.hour)],
        "StartCalendarInterval": {"Hour": args.hour, "Minute": 0},
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }))
    domain = f"gui/{os.getuid()}"
    launchctl("bootout", f"{domain}/{LABEL}")
    res = launchctl("bootstrap", domain, str(PLIST))
    if res.returncode:
        raise Failure(f"launchctl: {res.stderr.strip()}")
    print(f"Installed: every night at {args.hour:02d}:00. Log: {LOG}")


def cmd_uninstall(_):
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    PLIST.unlink(missing_ok=True)
    print("Nightly job removed.")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("setup", "check", "ping", "speed", "top", "monitor", "reboot", "pause",
                 "unpause", "rename", "install", "uninstall"):
        sub.add_parser(name)
    for name in ("pause", "unpause", "rename"):
        sub.choices[name].add_argument("name", metavar="NAME",
                                       help="the device's name or IP address")
    sub.choices["rename"].add_argument("new_name", metavar="NEW_NAME", nargs="?",
                                       help="what to call it from now on")
    sub.choices["rename"].add_argument("--reset", action="store_true",
                                       help="restore the automatic name instead")
    sub.choices["reboot"].add_argument("--scheduled-hour", type=int, help=argparse.SUPPRESS)
    sub.choices["reboot"].add_argument("--point", metavar="NAME",
                                       help="only restart this point, such as 'Living Room' "
                                            "or just 'liv'")
    sub.choices["install"].add_argument("--hour", type=int, default=3, choices=range(24))
    part = sub.choices["speed"].add_mutually_exclusive_group()
    part.add_argument("--internet", action="store_true",
                      help="only test the internet connection")
    part.add_argument("--mesh", action="store_true",
                      help="only test between the main router and each point")
    part.add_argument("--point", metavar="NAME",
                      help="only test between the main router and this point, "
                           "such as 'Living Room' or just 'liv'")
    sub.choices["monitor"].add_argument("--once", action="store_true",
                                        help="list the devices and exit")
    sub.choices["monitor"].add_argument("--all", action="store_true",
                                        help="also log offline entries appearing in and "
                                             "disappearing from Google's list")
    sub.choices["monitor"].add_argument("--interval", type=positive,
                                        default=wifi_top.INTERVAL["live"],
                                        help="seconds between checks (default %(default)s)")
    args = p.parse_args()
    if args.cmd == "rename" and args.reset == (args.new_name is not None):
        sub.choices["rename"].error("give either a new name or --reset")
    try:
        globals()[f"cmd_{args.cmd}"](args)
    except (Failure, requests.RequestException) as e:
        log(f"FAILED: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
