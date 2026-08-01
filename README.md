# TV Focus

A [Decky](https://github.com/SteamDeckHomebrew/decky-loader) plugin that pulls an
LG webOS TV to the Steam Deck's HDMI input — when you dock, when the Deck wakes
from sleep, or when you hold a rear grip chord.

Because the Deck cannot do it over HDMI-CEC. Not "does not by default" — *cannot*.

## Why CEC doesn't work

This gets misdiagnosed as a SteamOS setting or a TV setting. It is neither. It is
a missing physical wire:

- The Deck outputs **DisplayPort** over USB-C alt mode. The kernel connector is
  `card0-DP-1` — never HDMI.
- The dock converts DP to HDMI. **DisplayPort has no CEC channel**, and the dock's
  converter does not synthesize one, so HDMI pin 13 is never driven.

Confirmed on hardware: `cec-ctl -A` lists zero adapters and `/dev/cec*` does not
exist. The TV corroborates it — every other input reports a SIMPLINK device
(soundbar, console, streaming box), while the Deck's input reports a live signal
and no CEC device at all.

The only hardware fix is an inline CEC injector such as Pulse-Eight or RainShadow
(drivers for both already ship in the Neptune kernel). This plugin takes the other
route: drive the TV over the network with the webOS SSAP protocol.

## Triggers

| Trigger | Behaviour |
|---|---|
| Dock connected | Watches the external DP connector for a disconnected→connected edge |
| Wake from sleep | Fires on resume if the Deck is docked |
| Rear grip chord | Hold **L4 + R4** for 1000 ms (pair and duration configurable) |
| Panel button | Quick Access Menu → TV Focus → "Switch TV to …" |

Each can be toggled off individually.

## Setup

1. Install the plugin (see below).
2. Open **Quick Access → TV Focus → Scan for TVs**.
3. Pick your TV from the list and accept the pairing prompt on screen.
4. Choose which input the Deck is plugged into.

Nothing about your network is hardcoded — the TV is discovered, not configured.

### Discovery

Two independent methods, merged:

- **SSDP M-SEARCH** — fast, and yields the real model name from the UPnP device
  description. Lost on networks that block multicast.
- **Port sweep** of the SSAP port (3001) across the local subnet — slower but
  reliable.

A host only counts as a TV if the SSAP port is open, so an SSDP responder still
has to prove it speaks the protocol. Networks larger than a /24 are clamped;
sweeping a /16 would mean 65k connections for no practical gain. A full scan takes
about five seconds. The MAC address is read from the neighbour table afterwards,
which is what makes wake-on-LAN possible — if it comes back empty the plugin still
works but cannot wake the TV. (Waking also needs Quick Start+ enabled on the TV,
or the panel ignores the magic packet while off.)

## Install

Requires [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader).

```sh
git clone https://github.com/visti/decky_network_focus_tv
cd decky_network_focus_tv
npm install
npm run build
```

Then copy the plugin to the Deck. The plugins directory is root-owned:

```sh
sudo cp -r decky_network_focus_tv "/home/deck/homebrew/plugins/TV Focus"
sudo systemctl restart plugin_loader
```

The deployed directory needs `dist/`, `main.py`, `discover.py`, `lgtv_cli.py`,
`py_modules/`, `plugin.json` and `package.json`.

## How it works

```
Decky plugin (main.py)          <- Decky's sandboxed Python, minimal imports
  ├── subprocess: python3 lgtv_cli.py   <- system Python + vendored py_modules
  │                 └── webOS SSAP over the LAN -> LG TV
  └── subprocess: python3 discover.py   <- SSDP + port sweep
```

Self-contained: `bscpylgtv`, `websockets` and `sqlitedict` are vendored into
`py_modules/` (~1.1 MB, pure Python). No venv, no pacman, nothing written outside
the plugin directory — the immutable SteamOS rootfs is never touched, so an OS
update cannot break the install.

### Detecting wake from sleep

No Steam API subscription is used. `CLOCK_BOOTTIME` counts time spent suspended
and `CLOCK_MONOTONIC` does not, so their difference *is* the suspend total:

```python
def _suspend_seconds():
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)
```

Watching that value change is an exact resume detector. It needs no Steam API, is
immune to NTP stepping the wall clock, and cannot be missed the way an event
subscription can. Measured drift while merely running is 0.000000 s, so the 3 s
threshold has enormous margin.

After a resume the plugin waits 5 s before talking to the TV, because Wi-Fi has to
re-associate first, and the dock branch is suppressed for that tick so waking
while docked fires exactly once.

## Notes for plugin developers

Three things cost real time to discover. They apply to any Decky plugin, not just
this one.

### The Steam button cannot be bound

Steam consumes the guide button below the plugin layer. `GAMEPAD_BUTTON_GUIDE`
(34) exists in Steam's enum and
`SteamClient.Input.RegisterForControllerInputMessages` is a live function, but a
guide press delivers **no input message at all**. Probing the live Steam UI during
a tap and a hold recorded only:

```
btn=0 (A), btn=1 (B), btn=20..23 (left stick)
```

The rear grips do deliver: `L4=32  R4=33  L5=44  R5=45`. Hence the chord.

### Decky's sandbox has a trimmed stdlib

Plugins run inside a frozen PyInstaller sandbox, not the system Python.
`import xml.etree.ElementTree` fails outright with `ModuleNotFoundError`, and other
modules are a gamble. `main.py` therefore imports only `ast`, `asyncio`, `json`,
`os`, `socket`, `time`; anything heavier lives in a subprocess under the system
Python.

### Decky poisons subprocess library paths

Decky Loader is a PyInstaller binary and exports `LD_LIBRARY_PATH=/tmp/_MEIxxxxxx`
into every plugin process. Children inherit it, load Decky's older bundled
`libcrypto`, and anything importing `ssl` dies with:

```
ImportError: /tmp/_MEIxxxxxx/libcrypto.so.3: version `OPENSSL_3.3.0' not found
```

The symptom is maddening because the identical command works fine from an SSH
shell. `Plugin._clean_env()` strips `LD_LIBRARY_PATH` / `LD_PRELOAD` and `_PYI_*`
before spawning. There is no `LD_LIBRARY_PATH_ORIG` to restore, so it has to be
dropped outright.

Note this also applies in-process, and cannot be fixed from `os.environ` — the
dynamic linker captures the path at process start. That is why the vendored
modules are never imported by `main.py`.

## Limitations

- **LG webOS only.** SSAP is LG-specific. Other brands would need a different
  protocol entirely.
- Waking the TV requires Quick Start+; switching an already-on TV does not.
- `SteamClient.Input.RegisterForControllerInputMessages` is an undocumented
  internal API. The plugin feature-detects it and degrades to the panel button if
  a Steam update renames it.

## Status

Working and in daily use, but not submitted to the Decky plugin store. The store's
submission template requires attesting that generative AI was not used to write a
majority of the code, which is not true of this codebase — it was written with
heavy AI assistance and is pending a rewrite before any submission.

## Licenses

This plugin is BSD-3-Clause; see [LICENSE](LICENSE).

Vendored dependencies and their license texts are in
[`py_modules/LICENSES/`](py_modules/LICENSES):

| Package | License |
|---|---|
| [bscpylgtv](https://github.com/chros73/bscpylgtv) | MIT |
| [websockets](https://github.com/python-websockets/websockets) | BSD-3-Clause |
| [sqlitedict](https://github.com/piskvorky/sqlitedict) | Apache-2.0 |

The optional `websockets/speedups` C extension is omitted so the bundle stays pure
Python; `websockets` falls back to its own implementation automatically.
