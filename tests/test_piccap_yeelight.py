"""Offline tests: no TV and no bulbs needed (everything runs on 127.0.0.1)."""
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest

from piccap_yeelight import color, config, hyperion, yeelight
from piccap_yeelight.sync import ScreenSync, Settings
from piccap_yeelight.tv import TV, _strip_iac


# ---------------------------------------------------------------- flatbuffer builder (test only)
def build_request(ctype: int, rgb: bytes = b"", w: int = 0, h: int = 0) -> bytes:
    b = bytearray(4)

    def align():
        while len(b) % 4:
            b.append(0)

    def vtable(offsets, tsize):
        align()
        b.extend(struct.pack("<HH", 4 + 2 * len(offsets), tsize))
        for o in offsets:
            b.extend(struct.pack("<H", o))
        align()

    def table(offsets, tsize):
        vt_start = len(b) if len(b) % 4 == 0 else len(b) + (4 - len(b) % 4)
        vtable(offsets, tsize)
        pos = len(b)
        b.extend(b"\0" * tsize)
        struct.pack_into("<i", b, pos, pos - vt_start)
        return pos

    req = table([4, 8], 12)
    b[req + 4] = ctype
    struct.pack_into("<I", b, 0, req)
    if ctype != hyperion.CMD_IMAGE:
        sub = table([], 4)
        struct.pack_into("<I", b, req + 8, sub - (req + 8))
        return bytes(b)
    img = table([4, 8], 12)
    struct.pack_into("<I", b, req + 8, img - (req + 8))
    b[img + 4] = 1                                   # RawImage
    raw = table([4, 8, 12], 16)
    struct.pack_into("<I", b, img + 8, raw - (img + 8))
    struct.pack_into("<ii", b, raw + 8, w, h)
    align()
    vec = len(b)
    b.extend(struct.pack("<I", len(rgb)) + rgb)
    struct.pack_into("<I", b, raw + 4, vec - (raw + 4))
    return bytes(b)


def solid(w, h, rgb):
    return bytes(rgb) * (w * h)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class HyperionTests(unittest.TestCase):
    def test_parse_image_roundtrip(self):
        frame = solid(4, 2, (10, 20, 30))
        ctype, got = hyperion.parse_message(build_request(hyperion.CMD_IMAGE, frame, 4, 2))
        self.assertEqual(ctype, hyperion.CMD_IMAGE)
        self.assertEqual(got, (frame, 4, 2))

    def test_parse_register(self):
        self.assertEqual(hyperion.parse_message(build_request(hyperion.CMD_REGISTER)), (hyperion.CMD_REGISTER, None))

    def test_reply_register_is_valid_flatbuffer(self):
        b = hyperion.REPLY_REGISTER
        root = struct.unpack_from("<I", b, 0)[0]
        pos = hyperion._field(b, root, 2)            # Reply.registered
        self.assertEqual(struct.unpack_from("<i", b, pos)[0], 150)

    def test_server_replies_and_delivers_frames(self):
        port, stop, frames = free_port(), threading.Event(), []
        srv = hyperion.FlatbufferServer("127.0.0.1", port, lambda d, w, h: frames.append((w, h)), stop, log=lambda *_: None)
        t = threading.Thread(target=srv.serve, daemon=True)
        t.start()
        time.sleep(0.2)
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as c:
                def send(msg):
                    c.sendall(struct.pack(">I", len(msg)) + msg)
                    n = struct.unpack(">I", c.recv(4))[0]
                    return c.recv(n)
                self.assertEqual(send(build_request(hyperion.CMD_REGISTER)), hyperion.REPLY_REGISTER)
                for _ in range(3):
                    self.assertEqual(send(build_request(hyperion.CMD_IMAGE, solid(8, 4, (1, 2, 3)), 8, 4)),
                                     hyperion.REPLY_EMPTY)
            deadline = time.time() + 2
            while len(frames) < 3 and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(frames, [(8, 4)] * 3)
        finally:
            stop.set()
            t.join(3)

    def test_truncated_image_is_ignored(self):
        port, stop, frames = free_port(), threading.Event(), []
        srv = hyperion.FlatbufferServer("127.0.0.1", port, lambda *a: frames.append(a), stop, log=lambda *_: None)
        t = threading.Thread(target=srv.serve, daemon=True)
        t.start()
        time.sleep(0.2)
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as c:
                msg = build_request(hyperion.CMD_IMAGE, b"\x01\x02\x03", 8, 4)   # claims 8x4, has 1 pixel
                c.sendall(struct.pack(">I", len(msg)) + msg)
                n = struct.unpack(">I", c.recv(4))[0]
                self.assertEqual(c.recv(n), hyperion.REPLY_EMPTY)
            time.sleep(0.1)
            self.assertEqual(frames, [])
        finally:
            stop.set()
            t.join(3)


class ColorTests(unittest.TestCase):
    def test_solid_colour_full_saturation(self):
        rgb, luma = color.screen_color(solid(16, 8, (100, 0, 0)), 16, 8)
        self.assertEqual(rgb, (255, 0, 0))
        self.assertEqual(luma, 29)

    def test_black_bars_do_not_grey_the_colour(self):
        w, h = 16, 8
        data = bytearray(solid(w, h, (0, 0, 0)))
        for y in range(2, 6):
            for x in range(w):
                data[(y * w + x) * 3:(y * w + x) * 3 + 3] = bytes((0, 0, 200))
        rgb, _ = color.screen_color(bytes(data), w, h)
        self.assertEqual(rgb, (0, 0, 255))

    def test_zones_follow_their_half(self):
        w, h = 16, 4
        data = bytearray()
        for _ in range(h):
            data += bytes((255, 0, 0)) * 8 + bytes((0, 255, 0)) * 8
        self.assertEqual(color.screen_color(bytes(data), w, h, 0.0, 0.5)[0], (255, 0, 0))
        self.assertEqual(color.screen_color(bytes(data), w, h, 0.5, 1.0)[0], (0, 255, 0))

    def test_black_frame(self):
        self.assertEqual(color.screen_color(solid(8, 8, (0, 0, 0)), 8, 8), ((0, 0, 0), 0))
        self.assertEqual(color.luma_to_brightness(0), 1)
        self.assertEqual(color.luma_to_brightness(255), 100)


class ConfigTests(unittest.TestCase):
    def _load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(text)
        try:
            return config.load(f.name)
        finally:
            os.unlink(f.name)

    def test_example_config_loads(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        s, bulbs, tv = config.load(os.path.join(here, "config.example.toml"))
        self.assertEqual(s.piccap_port, 19400)
        self.assertEqual([b.name for b in bulbs], ["left", "right"])
        self.assertEqual(bulbs[0].zone, (0.0, 0.4))
        self.assertIsInstance(bulbs[1].transport, yeelight.MiioTransport)
        self.assertTrue(tv.enabled)

    def test_errors(self):
        with self.assertRaises(config.ConfigError):
            self._load('[[bulb]]\nip = "1.2.3.4"\n')                       # no server.host
        with self.assertRaises(config.ConfigError):
            self._load('[server]\nhost = "1.1.1.1"\n')                     # no bulbs
        with self.assertRaises(config.ConfigError):
            self._load('[server]\nhost = "1.1.1.1"\n[[bulb]]\nip = "2.2.2.2"\ntransport = "miio"\ntoken = "x"\n')
        with self.assertRaises(config.ConfigError):
            self._load('[server]\nhost = "1.1.1.1"\n[[bulb]]\nip = "2.2.2.2"\nzone = [0.6, 0.2]\n')
        with self.assertRaises(config.ConfigError):
            self._load('[server]\nhost = "1.1.1.1"\n[[bulb]]\nip = "2.2.2.2"\n[[bulb]]\nip = "2.2.2.2"\n')

    def test_tv_none_by_default(self):
        _, _, tv = self._load('[server]\nhost = "1.1.1.1"\n[[bulb]]\nip = "2.2.2.2"\n')
        self.assertFalse(tv.enabled)
        self.assertTrue(tv.is_on())
        self.assertEqual(tv.foreground_app(), "")


class YeelightTests(unittest.TestCase):
    def test_parse_discovery(self):
        text = ("HTTP/1.1 200 OK\r\nLocation: yeelight://192.168.1.31:55443\r\nid: 0x1\r\nmodel: colorc\r\n"
                "fw_ver: 16\r\nsupport: get_prop set_music set_rgb\r\nname: \r\n")
        d = yeelight.parse_discovery(text)
        self.assertEqual(d["ip"], "192.168.1.31")
        self.assertEqual(d["model"], "colorc")
        self.assertIn("set_music", d["support"])

    def test_lan_transport_roundtrip(self):
        port = free_port()
        srv = socket.socket()
        srv.bind(("127.0.0.1", port))
        srv.listen(1)
        got = []

        def bulb():
            c, _ = srv.accept()
            req = json.loads(c.recv(4096))
            got.append(req)
            c.sendall(b'{"method":"props","params":{"power":"on"}}\r\n')       # notification first
            c.sendall(json.dumps({"id": req["id"], "result": ["on", "50"]}).encode() + b"\r\n")
            c.close()
        threading.Thread(target=bulb, daemon=True).start()
        t = yeelight.LanTransport("127.0.0.1")
        t.PORT = port
        self.assertEqual(t.call("get_prop", ["power", "bright"]), ["on", "50"])
        self.assertEqual(got[0]["method"], "get_prop")
        srv.close()

    def test_restore_tolerates_short_state(self):
        calls = []

        class T:
            def call(self, m, p):
                calls.append(m)
                return ["on"]
        b = yeelight.Bulb("x", "1.1.1.1", T())
        b.save()
        b.restore(log=lambda *_: None)
        self.assertEqual(calls, ["get_prop", "set_music"])

    def test_send_skips_duplicates_and_drops_dead_socket(self):
        a, c = socket.socketpair()
        b = yeelight.Bulb("x", "1.1.1.1", None)
        b.conn = a
        b.send((255, 0, 0), 50)
        b.send((255, 0, 0), 50)
        b.send((0, 255, 0), 40)
        c.settimeout(1)
        lines = c.recv(4096).decode().strip().split("\r\n")
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["method"], "set_scene")
        self.assertEqual(json.loads(lines[1])["params"], [1, 1, "120,1,65280,40"])
        c.close()
        a.close()
        b.send((0, 0, 255), 30)                  # closed socket -> connection dropped, no exception
        self.assertIsNone(b.conn)


class MiioTests(unittest.TestCase):
    def test_encrypt_roundtrip(self):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest("cryptography not installed")
        from piccap_yeelight.miio import MiioClient, MiioError
        m = MiioClient("127.0.0.1", "00112233445566778899aabbccddeeff")
        self.assertEqual(m.decrypt(m.encrypt(b'{"id":1}')), b'{"id":1}')
        with self.assertRaises(MiioError):
            MiioClient("127.0.0.1", "short")


class TVTests(unittest.TestCase):
    def test_luna_rejects_bad_uri(self):
        with self.assertRaises(ValueError):
            TV("1.1.1.1", "ssh").luna("luna://x; rm -rf /")

    def test_strip_iac(self):
        a, c = socket.socketpair()
        out = _strip_iac(a, bytes([255, 251, 1]) + b"root@tv:~# " + bytes([255, 253, 3]))
        self.assertEqual(out, b"root@tv:~# ")
        c.settimeout(1)
        self.assertEqual(c.recv(16), bytes([255, 254, 1, 255, 252, 3]))
        a.close()
        c.close()

    def test_bad_access(self):
        with self.assertRaises(ValueError):
            TV("1.1.1.1", "http")


class FakeBulbTransport:
    """Pretends to be a bulb: on set_music it connects back to the music server."""

    def __init__(self):
        self.lines, self.calls, self.sock = [], [], None

    def call(self, method, params):
        self.calls.append((method, params))
        if method == "get_prop":
            return ["off", "40", "2", "4000", "0"]
        if method == "set_music" and params[0] == 1:
            self.sock = socket.create_connection((params[1], params[2]), timeout=2)
            threading.Thread(target=self._read, daemon=True).start()
        return ["ok"]

    def _read(self):
        buf = b""
        while True:
            try:
                d = self.sock.recv(4096)
            except OSError:
                return
            if not d:
                return
            buf += d
            *done, buf = buf.split(b"\r\n")
            self.lines += [json.loads(x) for x in done if x]


class SyncEndToEndTests(unittest.TestCase):
    def test_frames_drive_bulb_and_state_is_restored(self):
        fake = FakeBulbTransport()
        bulb = yeelight.Bulb("b", "127.0.0.1", fake)
        s = Settings(host="127.0.0.1", piccap_port=free_port(), music_port=free_port(), update_hz=20, smoothing=1.0)
        sync = ScreenSync(s, [bulb], log=lambda *_: None)
        t = threading.Thread(target=sync.run, daemon=True)
        t.start()
        try:
            deadline = time.time() + 3
            while bulb.conn is None and time.time() < deadline:
                time.sleep(0.02)
            self.assertIsNotNone(bulb.conn, "music mode never connected")
            with socket.create_connection(("127.0.0.1", s.piccap_port), timeout=3) as c:
                msg = build_request(hyperion.CMD_IMAGE, solid(16, 8, (0, 0, 200)), 16, 8)
                for _ in range(5):
                    c.sendall(struct.pack(">I", len(msg)) + msg)
                    n = struct.unpack(">I", c.recv(4))[0]
                    c.recv(n)
                    time.sleep(0.05)
                deadline = time.time() + 2
                while not fake.lines and time.time() < deadline:
                    time.sleep(0.02)
        finally:
            sync.stop.set()
            t.join(5)
        self.assertTrue(fake.lines, "no colour reached the bulb")
        self.assertEqual(fake.lines[0]["method"], "set_scene")
        self.assertEqual(fake.lines[0]["params"][1], 0x0000FF)
        methods = [m for m, _ in fake.calls]
        self.assertEqual(methods[0], "get_prop")
        self.assertIn(("set_music", [0]), fake.calls)
        self.assertIn(("set_ct_abx", [4000, "smooth", 500]), fake.calls)
        self.assertEqual(fake.calls[-1], ("set_power", ["off", "smooth", 500]))   # was off before -> off again


if __name__ == "__main__":
    unittest.main()
