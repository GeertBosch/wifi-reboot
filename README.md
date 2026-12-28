# wifi-reboot

Restart a Google/Nest Wifi mesh from the command line, or every night on a schedule. macOS only.

It uses the Google Home cloud API, which is unofficial and could change or stop working at any time.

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
| `./wifi-reboot test` | Measure the speed from the main router to each point (about a minute) |
| `./wifi-reboot monitor` | List the devices online, then log changes until Ctrl-C; `--once` only lists, `--all` logs more |
| `./wifi-reboot reboot` | Restart the whole network now, without asking for confirmation |
| `./wifi-reboot install` | Restart every night at 03:00; use `--hour 4` for another hour (0–23) |
| `./wifi-reboot uninstall` | Remove the nightly job |

`reboot` waits until the network has restarted and is back online. Commands exit with status 1 on failure.

## Monitoring devices

`monitor` only reads. It checks every 10 seconds (`--interval` to change) and logs a summary every 10 minutes: devices online, how often offline entries reappear in Google's list, and router uptime. To keep a log and stop the Mac from idle sleeping:

```sh
caffeinate -i ./wifi-reboot monitor | tee -a ~/Library/Logs/wifi-monitor.log
```

| Event | Meaning |
| --- | --- |
| `JOINED`, `LEFT`, `MOVED` | A device came online, went offline or switched to another point |
| `APPEARED`, `DISAPPEARED` | An offline entry was added to or dropped from Google's list; no device joined or left. Only shown with `--all` |

"Last active" is when Google last saw the device online. For many old entries Google has no record. The log then uses the monitor's own: when it last saw the device online, or `never online in 2.0 h of monitoring`. For `APPEARED` and `DISAPPEARED`, the part in brackets is what the monitor itself has observed since it started. Expect many of these lines if Google's list is full of old entries.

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

**Keep `config.json` private.** It holds a long-lived Google token in plain text, readable only by your user. `uninstall` does not delete it.

## Troubleshooting

- **"Google rejected the saved sign-in"**: run `setup` again.
- **"This account sees no Wifi network"**: check that the account is an Admin of the home in Google Home.
- **Router uptime "not readable"**: the script expects the main router at `192.168.86.1`, the Google Wifi default. Restarts still work without it; the script then watches for the internet connection to drop instead.
- **`test` reports aborted tests**: points refuse new tests after many in a row. Wait a while and try again.

## Credits

API details come from [nest-rebooter](https://github.com/joep1000/nest-rebooter) and [googlewifi-api](https://github.com/djtimca/googlewifi-api), both MIT licensed.
