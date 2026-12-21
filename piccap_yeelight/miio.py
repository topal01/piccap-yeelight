"""Tiny Xiaomi miIO client (UDP 54321).

Some newer Yeelight bulbs (e.g. W1 GU10 Color) accept the Yeelight "LAN
control" TCP connection but ignore every command. They still answer miIO with
the device token from the Xiaomi cloud, so we talk miIO to switch them into
music mode. Requires the `cryptography` package.
"""
import hashlib
import json
import socket
import struct
import time
from typing import Any


class MiioError(Exception):
    pass


class MiioClient:
    PORT = 54321
    HELLO = bytes.fromhex("21310020" + "ff" * 28)

    def __init__(self, ip: str, token_hex: str, timeout: float = 2.0):
        if len(token_hex) != 32:
            raise MiioError("miIO token must be 32 hex characters")
        self.ip = ip
        self.token = bytes.fromhex(token_hex)
        self.key = hashlib.md5(self.token).digest()
        self.iv = hashlib.md5(self.key + self.token).digest()
        self.timeout = timeout
        self.device_id = 0
        self.stamp_offset = 0.0
        self.handshake_at = 0.0
        self.msg_id = int(time.time()) % 10000

    def _cipher(self):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        return Cipher(algorithms.AES(self.key), modes.CBC(self.iv))

    def encrypt(self, data: bytes) -> bytes:
        from cryptography.hazmat.primitives import padding
        p = padding.PKCS7(128).padder()
        enc = self._cipher().encryptor()
        return enc.update(p.update(data) + p.finalize()) + enc.finalize()

    def decrypt(self, data: bytes) -> bytes:
        from cryptography.hazmat.primitives import padding
        dec = self._cipher().decryptor()
        u = padding.PKCS7(128).unpadder()
        return u.update(dec.update(data) + dec.finalize()) + u.finalize()

    def _exchange(self, packet: bytes) -> bytes:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(self.timeout)
            s.sendto(packet, (self.ip, self.PORT))
            data, _ = s.recvfrom(4096)
            return data

    def handshake(self):
        try:
            data = self._exchange(self.HELLO)
        except OSError as e:
            raise MiioError(f"no answer from {self.ip}: {e}")
        if len(data) < 32 or data[:2] != b"\x21\x31":
            raise MiioError("invalid handshake reply")
        self.device_id, stamp = struct.unpack(">II", data[8:16])
        self.stamp_offset = stamp - time.time()
        self.handshake_at = time.time()

    def send(self, method: str, params: Any) -> Any:
        if not self.device_id or time.time() - self.handshake_at > 60:
            self.handshake()
        self.msg_id = (self.msg_id + 1) % 100000 or 1
        payload = json.dumps({"id": self.msg_id, "method": method, "params": params},
                             separators=(",", ":")).encode()
        enc = self.encrypt(payload)
        stamp = int(time.time() + self.stamp_offset) & 0xFFFFFFFF
        header = struct.pack(">HHIII", 0x2131, 32 + len(enc), 0, self.device_id, stamp)
        checksum = hashlib.md5(header + self.token + enc).digest()
        try:
            data = self._exchange(header + checksum + enc)
        except OSError as e:
            self.device_id = 0
            raise MiioError(f"no answer from {self.ip}: {e}")
        if len(data) <= 32:
            raise MiioError("empty reply")
        if hashlib.md5(data[:16] + self.token + data[32:]).digest() != data[16:32]:
            raise MiioError("bad checksum (wrong token?)")
        try:
            resp = json.loads(self.decrypt(data[32:]).rstrip(b"\x00").decode("utf-8", "ignore"))
        except Exception:
            raise MiioError("cannot decode reply (wrong token?)")
        if "error" in resp:
            raise MiioError(f"device error: {resp['error']}")
        return resp.get("result")
