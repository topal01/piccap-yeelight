"""Command line: run | discover | test."""
import argparse
import signal
import sys
import time

from . import __version__
from .config import ConfigError, load
from .sync import ScreenSync
from .yeelight import BulbError, discover


def _log(msg: str):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def cmd_run(args):
    settings, bulbs, tv = load(args.config)
    sync = ScreenSync(settings, bulbs, tv, log=_log)
    signal.signal(signal.SIGTERM, lambda *_: sync.stop.set())
    signal.signal(signal.SIGINT, lambda *_: sync.stop.set())
    sync.run()


def cmd_discover(args):
    bulbs = discover(args.timeout)
    if not bulbs:
        print("No bulbs answered. Enable LAN Control in the Yeelight app, or use the miio transport.")
        return
    for b in bulbs:
        print(f"{b.get('ip'):<16} model={b.get('model', '?'):<10} fw={b.get('fw_ver', '?'):<4} "
              f"name={b.get('name') or '-'}  support: {'set_music' in b.get('support', '')}")


def cmd_test(args):
    """Blink each configured bulb once so you can check names, transports and tokens."""
    _, bulbs, _ = load(args.config)
    ok = True
    for b in bulbs:
        try:
            b.save()
            print(f"{b.name}: reachable, state {b.saved}")
            b.call("set_rgb", [0x0040FF, "smooth", 300])
            time.sleep(1.5)
            b.restore(print)
        except BulbError as e:
            ok = False
            print(f"{b.name}: FAILED - {e}")
    sys.exit(0 if ok else 1)


def main(argv=None):
    p = argparse.ArgumentParser(prog="piccap-yeelight",
                                description="Ambient light for LG webOS TVs: PicCap screen capture -> Yeelight bulbs")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="start syncing")
    r.add_argument("-c", "--config", default="config.toml")
    r.set_defaults(fn=cmd_run)
    d = sub.add_parser("discover", help="list Yeelight bulbs on the LAN")
    d.add_argument("-t", "--timeout", type=float, default=3.0)
    d.set_defaults(fn=cmd_discover)
    t = sub.add_parser("test", help="blink every configured bulb once")
    t.add_argument("-c", "--config", default="config.toml")
    t.set_defaults(fn=cmd_test)
    args = p.parse_args(argv)
    try:
        args.fn(args)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
