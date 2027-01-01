# wifi-reboot

Restart a Google/Nest Wifi mesh from the command line, or every night on a schedule. macOS only.

It uses the Google Home cloud API, which is unofficial and could change or stop working at any time.
As I was having fun, we went well beyond "reboot" and this really is a Google/Nest Wifi mesh monitoring tool.
Most functionality can be accessed from the wifi-top TUI.

## Install

Requires Python 3.10 or later.

```sh
./wifi-reboot setup
```

The first run creates `.venv` and installs the required packages, so it needs an internet connection. To rebuild it, delete `.venv` and run any command.

`setup` walks you through a one-time Google sign-in. Use an account that is an Admin of the home in Google Home. You will need to copy a cookie from the browser's developer tools; it works once and expires within minutes.

## Usage

| Command | What it does |
| --- | --- |
| `./wifi-reboot setup` | Sign in and choose the network |
| `./wifi-reboot check` | Test the sign-in, list the points and show router uptime; restarts nothing |
| `./wifi-reboot ping` | Ping each point and show latency, packet loss, uptime and hardware (about 10 seconds) |
| `./wifi-reboot speed` | Measure the speed of the internet connection and of the mesh (about 2 minutes); `--internet` or `--mesh` tests only that part, `--point "Living Room"` only that point |
| `./wifi-reboot top` | Show internet usage per device, full screen: live and over the last hour, day or month. Logs the same changes as `monitor` |
| `./wifi-reboot monitor` | List the devices online, then show and log changes until Ctrl-C; `--once` only lists, `--all` logs more |
| `./wifi-reboot reboot` | Restart the whole network now, without asking for confirmation; `--point "Living Room"` restarts only that point |
| `./wifi-reboot pause NAME` | Cut off a device's internet access until you unpause it |
| `./wifi-reboot unpause NAME` | Give a paused device its internet access back |
| `./wifi-reboot rename NAME NEW_NAME` | Rename a device, as in Google Home; `--reset` instead of a new name restores the automatic one |
| `./wifi-reboot install` | Restart every night at 03:00; use `--hour 4` for another hour (0–23) |
| `./wifi-reboot uninstall` | Remove the nightly job |

The commands for everyday use have short versions that take the same options: `./wifi-top`, `./wifi-ping`, `./wifi-monitor` and `./wifi-speed`. To run those from any folder, link them into one that is in your `PATH`, such as `~/bin`:

```sh
ln -s "$PWD"/wifi-{top,ping,monitor,speed} ~/bin/
```

`reboot` waits until the network or point has restarted and is back online. Restarting the main router's point takes the whole network offline too. To confirm that a single point restarted, the Mac must be on the same network. Commands exit with status 1 on failure.

Wherever a command takes the name of a point, part of it is enough, such as `--point liv` for the Living Room. If several points match, the command lists them and does nothing. A point's full name always selects that point, even if it is also part of another name.

## Pausing devices

`pause` and `unpause` take a device's name as `top` and `monitor` show it, such as `pause "Living Room TV"`, or its IP address. If several devices share the name, the command lists them and changes nothing; then use the name with the code, such as `pause "Watch (1A2B3C)"`. Otherwise it waits until Google shows the change, usually a second or so.

That code is the end of Google's own ID for the device, not of its MAC address. `top` and `monitor` add it to every device without a name, and to every device that shares its name with another, even if the other one is offline.

- A pause started here has no end time: it lasts until you unpause the device, here or in Google Home.
- Unpausing also ends a pause that was started in Google Home. Whether it can override a scheduled pause is untested.
- You can't pause the Mac you run this on, because it could then not unpause itself.

## Renaming devices

`rename` changes what a device is called here and in Google Home, such as `rename "Watch (1A2B3C)" "Anna's watch"`. The first name works as it does for [`pause`](#pausing-devices), and the device may be offline. The command waits until Google shows the new name, usually a second or so.

`rename NAME --reset` goes back to the name Google gives the device by itself. Nothing changes on the device: a phone keeps the name in its own settings.

## Pinging the points

`ping` pings every point from this Mac, so the Mac must be on the same network; if it isn't, the command says so and stops. The times include the Mac's own Wi-Fi connection; use a wired Mac to see the mesh alone. Compare the points with each other: a point with packet loss or a much higher median than the rest probably has a poor connection. `P90` is the time that 90% of the replies beat.

Uptime and hardware come from each point's own status page, `http://<ip>/api/v1/status`. `HARDWARE` is Google's codename for the device: `GALE` is the original Google Wifi, `MISTRAL` the Nest Wifi router. Both columns show `?` if the page can't be read; if the point does answer pings, the reason is printed below the table. The command fails if any point answers no pings at all.

Notes below the table warn about things that can make the times look worse than they are:

- **Wi-Fi scans by this Mac**: while it looks for networks, pings wait for 100 ms or more, which raises `P90` and `MAX` for every point. System Settings does this every 14 seconds while its Wi-Fi pane is open.
- **High traffic**: more than 20 Mbps over the internet connection, as reported by Google with a delay of a few seconds, or to and from this Mac. Traffic between other devices in the home is not detected.

## Measuring speed

`speed` runs Google's own tests, one at a time: first between the main router and the internet, then between the main router and each point. The router and points do the measuring, so this Mac's connection doesn't affect the results, and the Mac can be anywhere with internet access.

- `--internet` tests only the internet connection. It briefly uses the full connection, which can transfer a gigabyte or more on a fast line; keep that in mind if you have a data cap.
- `--mesh` tests only the points, about 15 seconds each.
- `--point "Living Room"` tests only between the main router and that point.

Other traffic lowers the results, so run it more than once before drawing conclusions. If one test fails, the others still run, and the command exits with status 1.

Before each mesh test, `speed` puts the main router in speed test mode (`localSpeedTest` in Google's API). Without that step, points abort the test.

## Watching usage

`top` shows the name of the Wi-Fi network in the top border, if there is room. It lists the internet connection and the devices, heaviest current use first, with histograms of download and upload for the selected row and details about it. It changes nothing, unless you rename a device with `n`, pause one with `p` or restart a point with `r`; `t` runs speed tests. Rates are in bits per second, totals in bytes. The rate shown with the busiest minute, hour or day is the average over that period, so short peaks were higher; it is left out where there is no room.

In a window of at least 90 columns, the list also shows a rating for each device, such as `Great 100` or `Weak 9`. This is Google's own rating, with a number up to 100; `top` shows 100 for the few old devices to which Google gives more. For devices on a point other than the main router it is a rough guide: Google seems to cap it at a value that is the same for all points, whatever their actual speed. Wired devices have no rating and show `wired`.

The rating of the internet connection is not Google's. It is the lowest of two: how the connection works now, and its speed in the last internet speed test, however old. For the first, every 5 seconds, `top` sends one ping to the main router and to two public servers, 1.1.1.1 (Cloudflare) and 8.8.8.8 (Google), and rates the last 2 minutes. That is about 24 rounds. A reply from either server counts.

| Rating | Score | Extra delay | Pings lost | Download | Upload |
| --- | --- | --- | --- | --- | --- |
| `Great` | 70 to 100 | at most 30 ms | at most 1 | at least 300 Mbps | at least 30 Mbps |
| `OK` | 30 to 69 | at most 100 ms | at most 2 | at least 30 Mbps | at least 3 Mbps |
| `Weak` | 1 to 29 | more | more | less | less |

The number is a score from 1 to 100, such as `Great 100`. Each column gives a score, and the lowest counts. An extra delay of up to 10 ms, no loss, and at least 500 Mbps down and 50 up score 100; 500 ms, or half the pings lost, scores 1. Without a speed test, or if it was aborted, only the pings count. The extra delay is how much longer pings to the servers take than pings to the router, so slow Wi-Fi doesn't lower the rating. Both times are medians, so short spikes don't count.

Instead of `online`, the connection shows `down` in red if the router answered three pings in a row while the servers didn't, and Google couldn't be reached either.

There is no rating if the pings can't tell:

- **The Mac is elsewhere or uses a VPN**: its pings don't go through the main router. `top` then shows only whether the connection is `online` or `down` according to Google, and does the same for the points if it can't reach them. To measure the connection from there, run a speed test with `t`.
- **The Mac has a poor connection to the router**: more than a quarter of the pings to the router get no reply, or they take 50 ms or more.
- **Something blocks pings**: no server ever replies, but Google can be reached.

A device whose internet access is paused, here or in Google Home, shows `paused` instead of its download rate. Select it to see until when, if the pause has an end.

A device that is offline but has usage in the range shows for how long instead of its point, such as `offline 3h`.

While the Mac is on the same network, `top` asks every point for its status page each 5 seconds, and colors the name of a point that needs attention:

- **Red**: the point is down. It hasn't answered for about 15 seconds, while other points do.
- **Yellow**: the point started less than 30 minutes ago, so Google's list of the devices on it [may be wrong](#google-data). It isn't yellow for a device whose speed was tested there since the point started, with `t` or in Google Home: only the point that a device is really on can test it.

For a minute after a change, `top` also colors:

- **The name of a device that joined**: green.
- **The name of a device that left, and `offline` as its point**: dark red. The device stays in the list for that minute, even if it has no usage in the range.
- **The point of a device that moved to it**: green, unless that point is down.
- **A point that turned `unknown`**: dark red, such as for a device that switched from Wi-Fi to a cable.

Only changes that `top` sees itself count, so nothing is colored when it starts, or after a gap of a minute or more in the data, such as when the Mac was asleep. The selected row has no colors.

While it runs, `top` also [logs changes](#monitoring-devices), just as `monitor` does.

The details of a device also show how long its point has been up, such as `Master Bedroom · 5m uptime`. A measured speed is yellow if the point has restarted since that test.

| Key | What it does |
| --- | --- |
| `↑` `↓` or a mouse click | Select a device or the internet connection |
| `Space` `^F` `PgDn` | Go a page down |
| `Backspace` `^B` `PgUp` | Go a page up |
| `Home` `End` | Go to the top or the bottom |
| `←` `→` | Change the range: live, 1h, 24h or 30d |
| `s` `S` | Sort by the next or previous column: name, point, rating, current rate or the range's total |
| `/` | Filter by device name, point or IP address; the first match is selected as you type. `Enter` keeps the filter, `Esc` clears it |
| `n` | Rename the selected device: edit the name, then `Enter` to rename or `Esc` to cancel; an empty name restores the automatic one |
| `p` | Pause the selected device, or unpause it, after you confirm with `y` |
| `r` | Restart the point the selected device is on, after you confirm with `y` |
| `t` | Test the speed from its point to the selected device, and between the main router and that point; with Internet selected, test the internet connection and every point |
| `?` | Help; any key that doesn't scroll closes it |
| `q` | Quit |

As `top` uses the mouse, selecting text takes an extra key in most terminals: hold `Fn` in Terminal, `Option` in iTerm2, or `Shift` in most others.

In a window of at least 76 columns and 16 lines, the details are next to the histograms:

- **For a device**: `device` is Google's rating of its connection, with the band, Wi-Fi generation and number of receive streams, such as `2 Rx`; if they don't fit, those are on a separate `link` line. `to device` is the measured speed from its point to the device itself, if it was tested on that point. `to router` is the measured speed between its point and the main router; devices on the main router itself have no such line. IP and MAC address, vendor, type and hostname follow as far as there is room. What Google doesn't report is left out.
- **For the internet connection**: `internet` is how long pings take and how many were lost in the last 2 minutes, or why there is no rating. `while busy` means that the pings rate below `Great` while traffic used at least half the speed of the last speed test, or 20 Mbps if there is none. `speed` is the download and upload speed in the last internet speed test, with how long ago that was if there is room; a speed that rates below `Great` is yellow or red. Below that, every point, with its measured speed to the main router, how long ago that was tested, how long the point has been up (`up`), and its number of devices online. In a narrow window, the age of the test is left out first, then `up`. `up` shows `down` for a point that doesn't answer. If the Mac is not on the same network, it only shows `down` for a point that Google says is offline. `+wired` means that something is plugged into the point, according to its own status page. Wired devices are not in the number, and a switch or a cable to another point counts as well.

The speeds to the main router come from the last `./wifi-reboot speed --mesh` or `--point`, and the speed of the internet connection from the last test Google has stored, such as by `./wifi-reboot speed --internet`. If that test was aborted, it shows `test failed`. `top` shows new results within about a minute.

With Internet selected, `t` runs the same tests as `./wifi-reboot speed`, one at a time, while `top` keeps working. The border below the details shows which test is running, and each result appears as soon as it is in. The [notes about `speed`](#measuring-speed) apply here too: the internet test can transfer a gigabyte or more. With a device selected, `t` tests the two hops to that device: from its point to the device, about 5 seconds, and then between the main router and that point, about 15 seconds. For a device on the main router there is only the first. If the first test fails, the second is skipped, as the device is then probably on [another point](#google-data). Wired devices can't be tested. Quitting `top` skips the tests that have not started yet.

The device test is the one in Google Home, and `top` shows results from there too. The point sends the device about a second of traffic at full speed, tens of megabytes on a fast connection, over Wi-Fi only: it doesn't use the internet connection. It measures only the download direction, and nothing has to run on the device. Being so short, it varies: one Mac got from 470 to 670 Mbps in a few minutes. Test a few times, and look for large differences, such as a device that gets 1 Mbps.

Google does not reveal MAC addresses, so `top` pings the online devices to learn them, as [`monitor`](#monitoring-devices) does. The Mac must be on the same network. If many devices show `not found`, macOS may be [blocking your terminal](#troubleshooting).

Where the histograms are too narrow for one bar per column, they fit two, with coarser heights. A window of at least 114 columns avoids that.

Sorting by rating puts the strongest connection first. Sorting by rate or total adds download and upload. Columns that aren't on screen, because the window is narrow or the range is live, are skipped.

#### Google data

What Google's figures do and don't show:

- **Internet traffic only**: the history leaves out transfers between devices at home.
- **Wired devices are on an unknown point**: Google reports the main router for all of them, even those wired to another point. `top` and `monitor` therefore show their point as `unknown`, `r` doesn't work on them, and the number of devices per point leaves them out.
- **The point can be out of date**: after a point restarts, its devices move to others, but Google may keep listing them on the old point. Normal hand-offs show up within seconds, but after three restarts the old entries stayed for about 2, 9 and more than 14 minutes. They may only clear when a device joins that point again. `top` then shows the wrong point, `r` would restart the wrong one, and `t` fails for the device because "Google stored no new result". For this Mac, `ping` gives a hint: the point it is really on usually has the lowest median. Turning the device's Wi-Fi off and on may help.
- **No usage per point**: Google doesn't report it, so `top` only shows which point each device is on.
- **The last hour is late**: it ends about 10 minutes ago. Google also spreads usage over blocks of about 5 minutes, so short bursts look lower and wider.
- **Ranges may disagree**: Google counts 24h and 30d separately, so the newest day in 30d can differ from the 24h total. If a device is listed twice, its usage can be split differently too.
- **Live rates may not add up**: the devices together can show less than the internet connection, especially for upload.
- **Live starts empty**: it holds what `top` has seen since you started it.

## Monitoring devices

`monitor` only reads. It checks which devices are online, and on which point, every 5 seconds (`--interval` to change), from the same live data as `top`. Once a minute it also gets Google's whole list, which has the offline devices. It logs a summary every 10 minutes: devices online, how often offline entries reappear in Google's list (as seen once a minute), and router uptime.

Everything it shows after the list of devices also goes to `~/Library/Logs/wifi-monitor.log`. `top` adds the same lines to that file while it runs. If several of them run at the same time, only one writes, so that events aren't logged twice; when it ends, another takes over. The lines that `--all` adds are only in the file if that `monitor` is the one writing. The file keeps growing; you can delete it at any time.

To also stop the Mac from idle sleeping:

```sh
caffeinate -i ./wifi-reboot monitor
```

After the event comes the end of the device's id, such as `1A2B3C`. It stays the same when the device is renamed, and tells devices with the same name apart.

| Event | Meaning |
| --- | --- |
| `JOINED`, `LEFT`, `MOVED` | A device came online, went offline or switched to another point |
| `RENAMED` | A device got another name, here or in Google Home, even if it is offline. `(automatic name)` means that it now has the name Google gives it by itself |
| `APPEARED`, `DISAPPEARED` | An offline entry was added to or dropped from Google's list; no device joined or left. Only shown with `--all` |

"Last active" is when Google or the program itself last saw the device online, whichever is later. For many old entries Google has no record; if the program hasn't seen the device online either, the log says `never online in 2.0h of monitoring`. For `APPEARED` and `DISAPPEARED`, the part in brackets is what the program itself has observed since it started. Expect many of these lines if Google's list is full of old entries.

Google does not reveal MAC addresses, so `monitor` pings the online devices to learn them. This needs the Mac to be on the same network. The vendor is the maker of the network hardware, which is often not the brand on the device. `(private address)` means the device made up its address, as Apple devices do, so the vendor can't be known.

Vendors come from Wireshark's public list, downloaded on first use to `~/Library/Caches/wifi-reboot/manuf`. Your addresses are never sent anywhere. Delete the file to get a newer list.

## Nightly restarts

`install` creates a launchd job for your user. If the Mac is asleep at the set time, macOS runs the job when it next wakes. The restart is skipped if that is 90 minutes or more after the set hour, so it won't interrupt your morning.

The job points at this folder, so run `install` again if you move it.

## Files

| Path | Contents |
| --- | --- |
| `~/.config/wifi-reboot/config.json` | Account email, Google token and network ID |
| `~/Library/LaunchAgents/local.wifi-reboot.plist` | The nightly job |
| `~/Library/Logs/wifi-reboot.log` | Output from nightly runs |
| `~/Library/Logs/wifi-monitor.log` | Changes seen by `top` and `monitor` |

**Keep `config.json` private.** It holds a long-lived Google token in plain text, readable only by your user. `uninstall` does not delete it.

## Troubleshooting

- **"Google rejected the saved sign-in"**: run `setup` again.
- **"This account sees no Wifi network"**: check that the account is an Admin of the home in Google Home.
- **Router uptime "not readable"**: the script expects the main router at `192.168.86.1`, the Google Wifi default. Restarts still work without it; the script then watches for the internet connection to drop instead.
- **MAC addresses are missing for many online devices**: macOS may be keeping your terminal app, such as iTerm2, from reaching local devices. Apple's Terminal doesn't need permission. Allow the app in System Settings → Privacy & Security → Local Network, then quit and reopen it. Without permission, only devices that the Mac already knows from other traffic have a MAC address. A single missing one is usually a device that is asleep, such as a watch.
- **`ping` says the Mac is not on the same network**: connect to the main network, not the guest network, and turn off any VPN.
- **`ping` reports no replies**: check that the point has power.
- **`speed` reports an aborted test**: for a point, check that it is online with `ping`, then try again.

## Development

```sh
.venv/bin/python -m unittest discover -s tests
```

## Credits

API details come from [nest-rebooter](https://github.com/joep1000/nest-rebooter) and [googlewifi-api](https://github.com/djtimca/googlewifi-api), both MIT licensed. The steps for the mesh speed test and the request to rename a device come from the [endpoint notes](https://github.com/spkon/ha_google_wifi/blob/HEAD/docs/API_ENDPOINTS.md) of ha_google_wifi, and the usage history request from its source.
