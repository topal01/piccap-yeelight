"""Minimal Hyperion flatbuffer server, enough for PicCap / hyperion-webos.

Messages are length-prefixed (4-byte big-endian) flatbuffers. We only need two
commands from the client:

* Register (type 4): we answer with a Reply table carrying a positive
  registration id, otherwise the client keeps retrying.
* Image (type 2): raw RGB24 frame. We MUST answer every Image with an empty
  Reply; hyperion-webos blocks waiting for it and drops to ~2 fps otherwise.

Hand-parsed so the project needs no flatbuffers dependency.
"""
import socket
import struct
import threading
from typing import Callable, Optional, Tuple

CMD_IMAGE = 2
CMD_REGISTER = 4

# Reply{ registered: 150 } and an empty Reply{}, pre-encoded.
REPLY_REGISTER = struct.pack("<I", 16) + struct.pack("<HHHHH", 10, 8, 0, 0, 4) + b"\0\0" + struct.pack("<ii", 12, 150)
REPLY_EMPTY = struct.pack("<I", 8) + struct.pack("<HH", 4, 4) + struct.pack("<i", 4)

Frame = Tuple[bytes, int, int]   # rgb bytes, width, height


def _u16(b, p): return struct.unpack_from("<H", b, p)[0]
def _i32(b, p): return struct.unpack_from("<i", b, p)[0]
def _u32(b, p): return struct.unpack_from("<I", b, p)[0]


def _field(b, table, idx):
    vtable = table - _i32(b, table)
    off = 4 + 2 * idx
    if off >= _u16(b, vtable):
        return None
    fo = _u16(b, vtable + off)
    return table + fo if fo else None


def _ref(b, p): return p + _u32(b, p)


def parse_message(b: bytes) -> Tuple[int, Optional[Frame]]:
    """Return (command type, frame or None). Frame is only set for RGB images."""
    root = _u32(b, 0)
    tp, cp = _field(b, root, 0), _field(b, root, 1)
    ctype = b[tp] if tp else 0
    if ctype != CMD_IMAGE or not cp:
        return ctype, None
    img = _ref(b, cp)
    dt, dp = _field(b, img, 0), _field(b, img, 1)
    if not dt or b[dt] != 1 or not dp:          # 1 = RawImage
        return ctype, None
    raw = _ref(b, dp)
    vp, wp, hp = _field(b, raw, 0), _field(b, raw, 1), _field(b, raw, 2)
    if not (vp and wp and hp):
        return ctype, None
    vec = _ref(b, vp)
    n = _u32(b, vec)
    return ctype, (bytes(b[vec + 4: vec + 4 + n]), _i32(b, wp), _i32(b, hp))


def _frame(payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + payload


class FlatbufferServer:
    """Accepts one PicCap connection at a time and calls on_frame(rgb, w, h)."""

    def __init__(self, host: str, port: int, on_frame: Callable[[bytes, int, int], None],
                 stop: threading.Event, log=print):
        self.host, self.port, self.on_frame, self.stop, self.log = host, port, on_frame, stop, log

    def serve(self):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self.port))
        srv.listen(1)
        srv.settimeout(1.0)
        try:
            while not self.stop.is_set():
                try:
                    conn, addr = srv.accept()
                except socket.timeout:
                    continue
                self.log(f"PicCap connected from {addr[0]}")
                try:
                    self._handle(conn)
                finally:
                    conn.close()
                self.log("PicCap disconnected")
        finally:
            srv.close()

    def _handle(self, conn: socket.socket):
        conn.settimeout(2.0)
        buf = b""
        while not self.stop.is_set():
            try:
                data = conn.recv(1 << 20)
            except socket.timeout:
                continue
            except OSError:
                return
            if not data:
                return
            buf += data
            while len(buf) >= 4:
                n = struct.unpack(">I", buf[:4])[0]
                if len(buf) < 4 + n:
                    break
                msg, buf = buf[4:4 + n], buf[4 + n:]
                try:
                    ctype, frame = parse_message(msg)
                except (struct.error, IndexError):
                    continue
                try:
                    if ctype == CMD_REGISTER:
                        conn.sendall(_frame(REPLY_REGISTER))
                        continue
                    if ctype == CMD_IMAGE:
                        conn.sendall(_frame(REPLY_EMPTY))
                except OSError:
                    return
                if frame:
                    rgb, w, h = frame
                    if w > 0 and h > 0 and len(rgb) >= w * h * 3:
                        self.on_frame(rgb, w, h)
