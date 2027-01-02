# Multi-WAN Dashboard

A live, read-only dashboard for a small office or home network that bonds several internet lines through a **Tenda W30E** multi-WAN router. It shows, on one dark page, how full each line is, whether the DSL and 4G links are healthy, and which device is using the bandwidth.

![Multi-WAN Dashboard showing sample data: download and upload totals, per-line DSL and 4G health, a one-hour history chart and the top users](docs/dashboard.png)

*Full-page screenshot in demo mode (`python collector.py --demo`): the data is made up. The header shows the router model and firmware the dashboard reads.*

## What it shows

- **Download and upload totals** against the combined capacity of your lines, refreshed every 2 seconds, with a sparkline for each.
- **Per-line health (ISP speed card)**
  - DSL lines: live sync rate, maximum attainable rate, noise margin (SNR), uptime and resyncs, read from each DSL modem once a minute. A download bar and a thinner upload bar show how full the line is.
  - 4G line: live rate, signal strength (RSRP, RSRQ, SINR) and data used this session and this month, read from the 4G router.
  - Each line name links to that router's admin page and opens it in a new tab.
- **History chart**: one line per internet line for the last hour, switchable between download and upload.
- **Top users** and **All devices**: every client with IP, group, connection type (wired, 2.4 GHz, 5 GHz), speed, data and sessions. Filter by group (All, Office, Guest, VIP, Network), show or hide offline devices, and press `/` to search.
- **Device names and types**: give any device a name and a type icon (phone, tablet, laptop, desktop, TV, camera, printer, network). Names are saved on the dashboard PC, never written to the router.
- **New and you marks**: a gold "new" mark on devices you have not confirmed yet, and a "you" mark on the device you are browsing from.
- **Problems flagged on the row they belong to**: a line that is offline or full, a device hogging upload, weak 4G signal, DSL resyncs or low noise margin, and traffic that bypasses the gateway.

## What you need

| Part | What it is | Used for |
|---|---|---|
| Gateway | **Tenda W30E V2.0** (multi-WAN router, firmware V16.01.0.1) | Line status, clients and speeds |
| DSL modems (optional) | Huawei EchoLife, tested on the DN8245V-56 | DSL sync, SNR, uptime |
| 4G router (optional) | Huawei LTE router with the Flybox/B-series web API | 4G signal and usage |
| Computer | Windows, Linux or an Android phone running Python 3.9 or newer | Runs the dashboard |

There is nothing to install: the dashboard uses the Python standard library only. It was developed and tested on Windows 11, where passwords are saved encrypted with Windows DPAPI. On Linux and Android it runs the same way, with passwords kept in an owner-only file or in environment variables: see [Run it on a phone or a server](#run-it-on-a-phone-or-a-server). The Linux path is tested only in simulation so far, not on real hardware.

If you have different hardware, the gateway part (the `W30E` class in `collector.py`) is the piece to replace.

## Quick start

```powershell
git clone https://github.com/sita-egypt/multiwan-dashboard.git
cd multiwan-dashboard
python collector.py --demo      # sample data on http://127.0.0.1:8089, no routers needed
python collector.py             # the real thing on http://127.0.0.1:8088
```

On the first real start the dashboard asks for the gateway admin password, then for each DSL modem's password. Each is saved encrypted with Windows DPAPI in `%LOCALAPPDATA%\MultiWAN-Dashboard\`, so only the same Windows user on the same PC can read it. Nothing secret is ever written to the project folder.

For everyday use, double-click `dashboard.pyw` (no console window) or use the command below.

### The `wandash` command

`wandash.cmd` starts the dashboard from any folder (or opens it if it is already running):

```
wandash            start (or open) the dashboard
wandash stop       stop it
wandash console    run it in this window and show the log
```

Put a tiny shim on your `PATH`, for example `%USERPROFILE%\.local\bin\wandash.cmd`:

```bat
@call "C:\path\to\multiwan-dashboard\wandash.cmd" %*
```

## Run it on a phone or a server

A dashboard that runs on its own device is on all day, whatever your PC does. Any Linux box, Raspberry Pi or Android phone with Python 3 works, for example a phone running [Homedroid](https://github.com/sudiptacmd/homedroid) (deploy from a Git URL, start command `python3 collector.py`, port 8088) or Termux.

```sh
git clone https://github.com/sita-egypt/multiwan-dashboard.git
cd multiwan-dashboard
./wandash.sh            # run in this terminal: asks for the router passwords once and saves them
./wandash.sh start      # then run it in the background (log: ~/.config/multiwan-dashboard/dashboard.log)
./wandash.sh stop
```

- **Passwords.** There is no encryption to lean on, so a typed password is saved in `~/.config/multiwan-dashboard/` as a file only its owner can read (mode 0600). Anyone with access to that account or the phone's storage can read it. To store nothing, set `W30E_PASSWORD`, `DSL1_PASSWORD` and `DSL2_PASSWORD` in the service's environment instead.
- **First run needs a terminal.** A background service cannot ask for a password. Run `./wandash.sh` once in a terminal (Homedroid has a web terminal and SSH), or set the variables above. Without either, the dashboard logs how to fix it and exits.
- **Controls.** Nobody sits at a phone, so nobody is "local". List the PCs that may stop, resume and rename devices in `DASH_ADMIN` (for example `192.168.1.251`) or the `admin` key of `config.json`. Everyone else in `allow` gets the read-only view.
- **One dashboard per gateway.** The W30E allows one admin login at a time, so stop the copy on your PC before the phone's copy starts, or the two will keep logging each other out.
- **Keep it alive.** Phones stop background apps. Set the app that hosts it to unrestricted battery use, and give the phone a fixed address (a reservation on the gateway) so the link never changes.
- **Open from any device** at `http://<the phone's address>:8088`. Only the gateway's /24 may open it unless you set `allow`, and the page has no login.

## Configuration

Everything has a default, so a config file is optional. To set your own line names, measured speeds and addresses, copy `config.example.json` to `%LOCALAPPDATA%\MultiWAN-Dashboard\config.json` (or point `DASH_CONFIG` at another file) and edit it.

| Key | Default | Meaning |
|---|---|---|
| `gateway` | `192.168.1.1` | The W30E's address. Its /24 is treated as the LAN. |
| `lines` | WAN 1, WAN 2 (VDSL), 4G | Per line `1`, `2`, `3`: `name`, `kind`, `down` and `up` (Mbps), and `dsl` (the DSL modem's address, if you want its sync data). |
| `lte` | `192.168.8.1` | 4G router address(es), each `{"host", "name"}`. List two when you swap routers in and out: the one that answers is used and shown under its own name. |
| `vip_range` | none | Last octets of a no-limit group, for example `[240, 250]`. |
| `office_up_limit_mbps` | `0` | The per-device upload cap you set on the gateway (shown for reference). `0` means none. |
| `guest_prefix` | `192.168.168.` | Addresses that count as the guest network (the W30E default). |
| `allow` | gateway's /24 | Who may open the page. |
| `admin` | none | Addresses or networks that may stop, resume and rename besides the machine running the dashboard, for example `["192.168.1.251"]`. |
| `infra` | none | Known network gear by MAC address, shown as the **Network** group and never marked new. |

> **Let Claude do it.** The [multiwan-dashboard-skill](https://github.com/sita-egypt/multiwan-dashboard-skill) repo has a Claude Code skill that asks about your internet lines, measures each one, writes this `config.json` and tunes the W30E to match. See [Setup assistant](#setup-assistant-claude-skill).

**Set `down` and `up` to the real speed of each line.** The bars and the "line is full" warning are measured against those numbers. Test each line on its own (for example by pinning one PC to it in the gateway's Multi-WAN policy) and use the result, not the plan on the invoice.

### Options

| Command | What it does |
|---|---|
| `python collector.py --check` | One reading, printed as JSON, then exits |
| `python collector.py --demo` | Sample data on port 8089, no routers needed |
| `python collector.py --forget-password dsl1` | Forgets a saved password (`w30e`, `dsl1`, `dsl2` or `all`) |
| `python dsl_router.py 192.168.0.1` | Tests a DSL modem login and prints its figures |
| `python make_icon.py` | Rebuilds `dashboard.ico` |

| Environment variable | Default | Meaning |
|---|---|---|
| `W30E_HOST` | `192.168.1.1` | Gateway address (overrides `config.json`) |
| `W30E_PASSWORD` | none | Gateway password, instead of the prompt or saved file |
| `DSL1_PASSWORD`, `DSL2_PASSWORD` | none | The DSL modems' passwords, the same way |
| `DASH_ADMIN` | none | Comma-separated addresses that may stop, resume and rename (overrides `admin`) |
| `DASH_PINS` | none | Devices you pinned to one line in the gateway's Multi-WAN Policy, as `address=line` pairs, e.g. `192.168.1.251=1,AA:BB:CC:DD:EE:FF=2` (adds to `pins`) |
| `DASH_HOME` | `%LOCALAPPDATA%\MultiWAN-Dashboard` or `~/.config/multiwan-dashboard` | Folder for settings, labels, log and saved passwords |
| `LTE_HOST` | `192.168.8.1` | 4G router address(es), comma separated |
| `DASH_PORT` | `8088` | Web port |
| `DASH_POLL_S` | `2` | Seconds between readings |
| `DASH_BIND` | `0.0.0.0` | Use `127.0.0.1` to keep the page on this PC only |
| `DASH_ALLOW` | gateway's /24 | Network allowed to view the page |
| `DASH_RENEW_S` | `1140` | Seconds before the dashboard renews its gateway login |
| `DASH_CONFIG` | app folder | Path to a `config.json` |
| `DASH_CONFIG_JSON` | none | The whole config as one line of JSON, instead of a file (for hosts such as Homedroid deployments where you only fill in environment variables) |

## Line colours on "Top users now"

The gateway reports how fast each device is going, and how busy each line is, but not which line a device's traffic used, and it spreads each device over all lines. So the card shows two things:

- A strip and legend with the **current split across your lines** (for the download or upload ranking you have selected).
- A **line colour only for devices you pinned** to one line in the gateway's Multi-WAN Policy. Tell the dashboard about them and their bar and a small tag take that line's colour. Every other device has a neutral bar, meaning "spread over lines". Two ways to tell it:

- **On the page (easiest, and the only way on a host where you can't edit the files, such as a Homedroid deployment).** In **All devices**, click a device's pencil and choose **Pinned to …**. It is saved with the device's name, so it survives restarts and redeploys. Only the machine running the dashboard and the addresses in `admin` can change it.
- **In the settings:** `pins` in the config, or `DASH_PINS`. A pin chosen on the page wins over these.

The list is yours to keep in step with the policy: the dashboard cannot read the policy, so it does not notice if you change a pin on the gateway.

## How it works

- **Read-only.** Only calls whose names start with `get` (plus the login) are ever sent to the gateway. DSL modems are read through their status page and logged out of again. The 4G router is read with its anonymous token API.
- **One admin login at a time.** The W30E allows a single admin session and ends it 20 minutes after login, so the dashboard logs in again just before that. If you open the gateway's own admin page, the dashboard pauses and shows **Resume**.
- **Stays local.** History is kept in memory for one hour. Names and types you set are saved to `%LOCALAPPDATA%\MultiWAN-Dashboard\device-labels.json`. The log is `dashboard.log` in the same folder.
- **Other PCs can look but not touch.** Any PC in the allowed network can open `http://<dashboard PC's IP>:8088` for a read-only view. Only the machine running it (and any address in `DASH_ADMIN`) can stop it, resume it or rename devices. The page has no login, so do not expose the port beyond a network you trust.

## Setup assistant (Claude skill)

[multiwan-dashboard-skill](https://github.com/sita-egypt/multiwan-dashboard-skill) is a [Claude Code](https://claude.com/claude-code) skill built for this dashboard. Install it, then ask Claude in plain words, for example "set up my W30E and the dashboard, I have two VDSL lines and one 4G router". It will:

- ask what lines and modems you really have,
- measure each line on its own,
- write `config.json` (names, measured capacities, modem addresses, VIP range, network gear),
- propose and, with your approval, apply matching W30E settings: line speeds, load balancing, link detection, DHCP, address reservations and limits.

You type all passwords yourself, and nothing on the router changes without your yes.

## Troubleshooting

| You see | What it means |
|---|---|
| **Paused** banner | Someone opened the gateway's admin page. Close it and click **Resume** on the dashboard PC. |
| **Password changed** on a line | A DSL modem rejected the saved password. Click **Stop**, start the dashboard again and enter the new one. |
| **Not read** or **No password** on a line | The modem is unreachable or has no saved password. Check the `dsl` address in `config.json`. |
| A device is marked **new** again and again | Phones with a private (randomized) Wi-Fi address get a new MAC address from time to time. Turn off the private address for your network on those phones. |

## Files

| File | Purpose |
|---|---|
| `collector.py` | Polls the routers and serves the page and `/api/state` |
| `index.html` | The dashboard page |
| `dsl_router.py` | Reads DSL status from Huawei DSL modems |
| `secret_store.py` | Password storage: DPAPI on Windows, an owner-only file or environment variables elsewhere |
| `dashboard.pyw` | Launcher without a console window (Windows) |
| `start-dashboard.cmd`, `wandash.cmd` | Launchers with a console, and the global command (Windows) |
| `wandash.sh` | The same command for Linux and Android |
| `config.example.json` | Template for `config.json` |
| `make_icon.py`, `dashboard.ico` | App icon |
| `docs/dashboard.png` | Screenshot used above |

## License

MIT. See [LICENSE](LICENSE).
