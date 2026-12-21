"""Load config.toml into Settings, bulbs and the TV helper."""
import tomllib
from typing import List, Tuple

from .sync import Settings
from .tv import TV
from .yeelight import Bulb, LanTransport, MiioTransport


class ConfigError(Exception):
    pass


def _zone(value) -> Tuple[float, float]:
    if value in (None, "all"):
        return (0.0, 1.0)
    named = {"left": (0.0, 0.4), "center": (0.3, 0.7), "right": (0.6, 1.0)}
    if isinstance(value, str):
        if value not in named:
            raise ConfigError(f"unknown zone {value!r} (use all/left/center/right or [x0, x1])")
        return named[value]
    try:
        x0, x1 = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError):
        raise ConfigError(f"bad zone {value!r}")
    if not 0.0 <= x0 < x1 <= 1.0:
        raise ConfigError(f"zone must satisfy 0 <= x0 < x1 <= 1, got {value!r}")
    return (x0, x1)


def build_bulbs(items) -> List[Bulb]:
    if not items:
        raise ConfigError("add at least one [[bulb]]")
    bulbs = []
    for i, it in enumerate(items):
        name = str(it.get("name") or f"bulb{i + 1}")
        ip = it.get("ip")
        if not ip:
            raise ConfigError(f"{name}: ip is required")
        kind = it.get("transport", "lan")
        if kind == "lan":
            transport = LanTransport(ip)
        elif kind == "miio":
            token = it.get("token", "")
            if len(token) != 32:
                raise ConfigError(f"{name}: miio transport needs a 32-character token")
            transport = MiioTransport(ip, token)
        else:
            raise ConfigError(f"{name}: transport must be lan or miio")
        level = float(it.get("level", 1.0))
        if not 0.0 < level <= 1.0:
            raise ConfigError(f"{name}: level must be in (0, 1]")
        bulbs.append(Bulb(name, ip, transport, level=level, zone=_zone(it.get("zone"))))
    if len({b.ip for b in bulbs}) != len(bulbs):
        raise ConfigError("two bulbs share the same ip")
    return bulbs


def load(path: str):
    try:
        with open(path, "rb") as f:
            cfg = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"{path} not found (copy config.example.toml)")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}")
    srv = cfg.get("server", {})
    if not srv.get("host"):
        raise ConfigError("[server] host is required: this computer's LAN IP")
    tvc = cfg.get("tv", {})
    cin = cfg.get("cinema", {})
    s = Settings(
        host=srv["host"],
        piccap_port=int(srv.get("piccap_port", 19400)),
        music_port=int(srv.get("music_port", 55440)),
        update_hz=float(srv.get("update_hz", 10)),
        smoothing=float(srv.get("smoothing", 0.35)),
        fade_ms=int(srv.get("fade_ms", 120)),
        drm_apps=list(tvc.get("drm_apps", ["netflix"])),
        cinema_rgb=tuple(cin.get("rgb", (255, 140, 50))),
        cinema_brightness=int(cin.get("brightness", 25)),
    )
    if not 0.0 < s.smoothing <= 1.0:
        raise ConfigError("smoothing must be in (0, 1]")
    if not 1 <= s.update_hz <= 30:
        raise ConfigError("update_hz must be between 1 and 30")
    tv = TV(host=tvc.get("host", ""), access=tvc.get("access", "none"),
            ssh_user=tvc.get("ssh_user", "root"), ssh_key=tvc.get("ssh_key", ""))
    return s, build_bulbs(cfg.get("bulb")), tv
