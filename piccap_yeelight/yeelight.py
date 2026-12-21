"""Yeelight bulbs: command transports, music mode and discovery.

Fast colour updates use Yeelight "music mode": we ask the bulb (set_music) to
open a TCP connection back to us, then stream one JSON command per line on it.
Music mode has no rate limit, unlike normal commands (~1/s per bulb).

The set_music command itself can be sent over either transport:
* "lan":  Yeelight LAN control, TCP 55443 (enable "LAN Control" in the app)
* "miio": Xiaomi miIO, UDP 54321 with the device token (for bulbs that ignore LAN control)
"""
import json
import socket
import threading
import time
from typing import Dict, List, Optional, Tuple

RGB = Tuple[int, int, int]


class BulbError(Exception):
    pass


class LanTransport:
    PORT = 55443

    def __init__(self, ip: str, timeout: float = 2.0):
        self.ip, self.timeout, self._id = ip, timeout, 0

    def call(self, method: str, params):
        self._id = self._id % 10000 + 1
        msg = json.dumps({"id": self._id, "method": method, "params": params}) + "\r\n"
        try:
            with socket.create_connection((self.ip, self.PORT), timeout=self.timeout) as s:
                s.sendall(msg.encode())
                buf = b""
                deadline = time.time() + self.timeout
                while time.time() < deadline:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    for line in buf.split(b"\r\n"):
                        if not line.strip():
                            continue
                        try:
                            resp = json.loads(line)
                        except ValueError:
                            continue
                        if resp.get("id") == self._id:
                            if "error" in resp:
                                raise BulbError(f"{self.ip}: {resp['error']}")
                            return resp.get("result")
        except OSError as e:
            raise BulbError(f"{self.ip}: {e}")
        raise BulbError(f"{self.ip}: no reply (is LAN Control enabled? if so try transport = \"miio\")")


class MiioTransport:
    def __init__(self, ip: str, token: str):
        from .miio import MiioClient
        self.client = MiioClient(ip, token)

    def call(self, method: str, params):
        from .miio import MiioError
        try:
            return self.client.send(method, params)
        except MiioError:
            self.client.handshake()
            try:
                return self.client.send(method, params)
            except MiioError as e:
                raise BulbError(f"{self.client.ip}: {e}")


class Bulb:
    def __init__(self, name: str, ip: str, transport, level: float = 1.0, zone: Tuple[float, float] = (0.0, 1.0)):
        self.name, self.ip, self.transport = name, ip, transport
        self.level, self.zone = level, zone
        self.conn: Optional[socket.socket] = None
        self.saved: Optional[List[str]] = None
        self.last: Optional[Tuple[RGB, int]] = None

    def call(self, method: str, params):
        return self.transport.call(method, params)

    def save(self):
        self.saved = self.call("get_prop", ["power", "bright", "color_mode", "ct", "rgb"])

    def start_music(self, host: str, port: int):
        self.call("set_music", [1, host, port])

    def restore(self, log=print):
        try:
            self.call("set_music", [0])
        except BulbError:
            pass
        s = self.saved
        if not s or len(s) < 5:
            return
        power, bright, mode, ct, rgb = s[:5]
        try:
            if mode == "2" and ct:
                self.call("set_ct_abx", [int(ct), "smooth", 500])
            elif rgb:
                self.call("set_rgb", [int(rgb), "smooth", 500])
            if bright:
                self.call("set_bright", [int(bright), "smooth", 500])
            if power == "off":
                self.call("set_power", ["off", "smooth", 500])
        except (BulbError, ValueError) as e:
            log(f"{self.name}: could not restore previous state: {e}")

    def send(self, rgb: RGB, bright: int, ms: int = 120, min_bright: int = 1):
        """Stream a colour over the music-mode connection (no-op if not connected)."""
        if self.conn is None or self.last == (rgb, bright):
            return
        val = max(1, (rgb[0] << 16) | (rgb[1] << 8) | rgb[2])
        br = max(min_bright, min(100, bright))
        if ms and self.last:
            cmd = {"id": 1, "method": "start_cf", "params": [1, 1, f"{ms},1,{val},{br}"]}
        else:
            cmd = {"id": 1, "method": "set_scene", "params": ["color", val, br]}
        try:
            self.conn.sendall((json.dumps(cmd) + "\r\n").encode())
            self.last = (rgb, bright)
        except OSError:
            self.close()

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
        self.conn = None


class MusicServer:
    """Accepts the music-mode connections the bulbs open back to us."""

    def __init__(self, host: str, port: int, bulbs: List[Bulb], stop: threading.Event, log=print):
        self.host, self.port, self.stop, self.log = host, port, stop, log
        self.by_ip: Dict[str, Bulb] = {b.ip: b for b in bulbs}

    def serve(self):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(8)
        srv.settimeout(1.0)
        try:
            while not self.stop.is_set():
                try:
                    conn, addr = srv.accept()
                except socket.timeout:
                    continue
                bulb = self.by_ip.get(addr[0])
                if bulb is None:
                    conn.close()
                    continue
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                bulb.close()
                bulb.conn, bulb.last = conn, None
                self.log(f"{bulb.name}: music mode connected")
        finally:
            srv.close()


def parse_discovery(text: str) -> Dict[str, str]:
    """Parse one Yeelight SSDP-like discovery answer into a dict."""
    out = {}
    for line in text.split("\r\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip().lower()] = v.strip()
    loc = out.get("location", "")
    if loc.startswith("yeelight://"):
        out["ip"] = loc[len("yeelight://"):].split(":")[0]
    return out


def discover(timeout: float = 3.0) -> List[Dict[str, str]]:
    """Find Yeelight bulbs on the LAN (multicast 239.255.255.250:1982)."""
    msg = 'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1982\r\nMAN: "ssdp:discover"\r\nST: wifi_bulb\r\n'
    found: Dict[str, Dict[str, str]] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.settimeout(0.5)
        s.sendto(msg.encode(), ("239.255.255.250", 1982))
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            info = parse_discovery(data.decode("utf-8", "ignore"))
            info.setdefault("ip", addr[0])
            found[info.get("id") or info["ip"]] = info
    return list(found.values())
