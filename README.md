# piccap-yeelight

[![tests](https://github.com/topal01/piccap-yeelight/actions/workflows/tests.yml/badge.svg)](https://github.com/topal01/piccap-yeelight/actions/workflows/tests.yml)

Ambient light ("Ambilight") for **rooted LG webOS TVs** using **Yeelight** bulbs.
[PicCap](https://github.com/TBSniller/piccap) captures the TV picture on the TV itself and
streams small frames to this program, which turns them into colours and streams them to
your bulbs in Yeelight *music mode* (no rate limit, ~10 updates/s).

- Pure Python 3.11+, no dependencies (optional `cryptography` for miIO bulbs)
- Works with every app PicCap can capture: live TV, HDMI, YouTube, Jellyfin, Plex…
- Per-bulb screen zones (left / center / right / custom) and brightness levels
- DRM apps (Netflix…) capture black, so the bulbs switch to a fixed warm "cinema light"
- Starts/stops PicCap itself, stops when the TV turns off and restores every bulb's
  previous colour/brightness/power state
- Supports bulbs that ignore Yeelight LAN Control (e.g. **W1 GU10 Color**) through miIO
- Light on resources: ~4% of one CPU core on an 8th-gen laptop CPU

```
 LG TV (PicCap) ──160x90 RGB frames, Hyperion flatbuffer :19400──▶ piccap-yeelight
                                                                       │
 Yeelight bulbs ◀──── music mode, one JSON command per line :55440 ────┘
                 (bulbs connect back to us after set_music via LAN or miIO)
```

## Requirements

- An LG webOS TV that is **rooted** with the [Homebrew Channel](https://github.com/webosbrew/webos-homebrew-channel)
  and has **PicCap** installed and elevated (see the PicCap README).
- Yeelight colour bulbs that support music mode (`discover` shows `support: True`).
- A computer on the same LAN that is always on (Raspberry Pi, home server, NAS…).

Tested with an LG 2022 TV (webOS 22) and Yeelight W1 GU10 Color bulbs.

## Setup

```sh
git clone https://github.com/topal01/piccap-yeelight
cd piccap-yeelight
pip install .            # or: pip install ".[miio]" for miIO bulbs
piccap-yeelight discover # list bulbs on the LAN
cp config.example.toml config.toml   # edit it
piccap-yeelight test     # each bulb blinks blue once, then returns to its old state
piccap-yeelight run
```

You can also run it without installing: `python3 -m piccap_yeelight run -c config.toml`.

### PicCap settings

In the PicCap app on the TV:

| Setting | Value |
|---|---|
| Address | LAN IP of the computer running piccap-yeelight (`[server] host`) |
| Port | `19400` (`[server] piccap_port`) |
| Resolution | 160x90 is plenty |
| FPS | 15 |
| NV12 | off (RGB frames) |
| Autostart | off if `[tv] access` is set (piccap-yeelight starts it), otherwise on |

### Bulb transports

- `transport = "lan"`: turn on **LAN Control** for each bulb in the Yeelight app. Works for most bulbs.
- `transport = "miio"`: some newer bulbs accept the LAN Control connection but silently ignore
  every command. They still speak Xiaomi miIO. Get each bulb's 32-character token with
  [Xiaomi-cloud-tokens-extractor](https://github.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor)
  (pick the server region your Mi Home account uses), then `pip install cryptography`.
  Re-pairing a bulb changes its token.

Give the bulbs fixed IP addresses (DHCP reservations): the music-mode connection is matched by IP.

### TV control (optional)

With a root shell on the TV the sync can start and stop PicCap, follow the foreground app and
stop when the TV is switched off:

- `access = "ssh"` (recommended): enable the SSH server in Homebrew Channel settings and add your key.
- `access = "telnet"`: for root methods that open an unauthenticated telnet on port 23.
- `access = "none"`: no TV access; enable PicCap autostart and stop the sync yourself.

### Run as a service

```ini
# ~/.config/systemd/user/piccap-yeelight.service
[Unit]
Description=TV ambient light

[Service]
WorkingDirectory=%h/piccap-yeelight
ExecStart=/usr/bin/python3 -m piccap_yeelight run -c config.toml
Nice=5
```

`systemctl --user start piccap-yeelight` when you want ambient light. The program exits by itself
when the TV turns off, so it pairs well with a button in Home Assistant or a phone shortcut.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| PicCap connects but only ~2 fps | The server must answer every Image with an empty Reply. piccap-yeelight does; other receivers may not. |
| Frames are black / 0x0 in one app | DRM-protected app. Add a part of its app id to `drm_apps` to get the cinema light. |
| `test` says no reply on LAN | LAN Control off, or the bulb ignores it → use `transport = "miio"`. |
| `bad checksum (wrong token?)` | Wrong miIO token or the bulb was re-paired. |
| Colours lag or stutter | Lower `smoothing` flickers less, higher reacts faster; keep `update_hz` ≤ 15. |

## How it works

- `hyperion.py`: a tiny hand-written Hyperion flatbuffer server (no flatbuffers library).
- `color.py`: dominant colour of a screen region. Dark pixels and black bars are ignored and
  saturated pixels weigh more, so the light does not drift to grey. Brightness follows the
  picture luma separately.
- `yeelight.py`: LAN Control transport, music mode server, discovery.
- `miio.py`: minimal Xiaomi miIO client (AES-CBC with the device token).
- `sync.py`: the loop: smoothing, zones, cinema light, restore on exit.

Tests run offline with fake bulbs and a fake PicCap: `python3 -m unittest discover -s tests`.

## License

MIT
