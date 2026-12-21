"""Optional control of a rooted LG webOS TV (Homebrew Channel).

Used to start/stop PicCap together with the sync, to notice when the TV is
turned off, and to read the foreground app (DRM apps send black frames, so we
show a fixed "cinema light" for them instead).

Access is a root shell over SSH (recommended; Homebrew Channel -> Settings ->
SSH server, key based) or the unauthenticated telnet that some root methods
enable. With access = "none" all of this is skipped and PicCap must be started
by hand or with its autostart option.
"""
import json
import os
import re
import shlex
import socket
import subprocess
import time
from typing import Optional

PICCAP = "luna://org.webosbrew.piccap.service"
_URI = re.compile(r"luna://[A-Za-z0-9._/-]+")


class TV:
    def __init__(self, host: str = "", access: str = "none", ssh_user: str = "root", ssh_key: str = ""):
        if access not in ("none", "ssh", "telnet"):
            raise ValueError("tv.access must be none, ssh or telnet")
        self.host, self.access, self.ssh_user = host, access, ssh_user
        self.ssh_key = os.path.expanduser(ssh_key) if ssh_key else ""

    @property
    def enabled(self) -> bool:
        return self.access != "none" and bool(self.host)

    # ------------------------------------------------------------------ shell
    def shell(self, cmd: str, timeout: float = 5.0) -> str:
        if not self.enabled:
            return ""
        if self.access == "ssh":
            args = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(max(1, timeout))}"]
            if self.ssh_key:
                args += ["-i", self.ssh_key]
            args += [f"{self.ssh_user}@{self.host}", cmd]
            try:
                r = subprocess.run(args, capture_output=True, text=True, timeout=timeout + 2)
            except (OSError, subprocess.TimeoutExpired):
                return ""
            return r.stdout
        return _telnet(self.host, cmd, timeout)

    def luna(self, uri: str, params: Optional[dict] = None, timeout: float = 5.0) -> str:
        if not _URI.fullmatch(uri):
            raise ValueError(f"bad luna uri: {uri}")
        payload = shlex.quote(json.dumps(params or {}))
        return self.shell(f"luna-send -n 1 {uri} {payload}", timeout=timeout)

    # ------------------------------------------------------------------ helpers
    def is_on(self) -> bool:
        if not self.enabled:
            return True
        port = 22 if self.access == "ssh" else 23
        try:
            with socket.create_connection((self.host, port), timeout=1.5):
                return True
        except OSError:
            return False

    def foreground_app(self) -> str:
        out = self.luna("luna://com.webos.applicationManager/getForegroundAppInfo")
        m = re.search(r'"appId"\s*:\s*"([^"]*)"', out or "")
        return m.group(1) if m else ""

    def piccap_start(self) -> str:
        return self.luna(f"{PICCAP}/start")

    def piccap_stop(self) -> str:
        return self.luna(f"{PICCAP}/stop")


def _telnet(host: str, cmd: str, timeout: float) -> str:
    """Run one command on a busybox telnetd root shell (prompt ends with '# ')."""
    if any(ord(c) < 32 for c in cmd):
        raise ValueError("control characters in command")
    marker = "__PCY_END__"

    def read_until(sock, token: bytes, deadline: float) -> bytes:
        buf = b""
        while token not in buf and time.time() < deadline:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += _strip_iac(sock, chunk)
        return buf

    try:
        with socket.create_connection((host, 23), timeout=timeout) as s:
            s.settimeout(0.5)
            deadline = time.time() + timeout
            read_until(s, b"# ", deadline)
            # quotes split the marker so the echoed command line does not match it
            s.sendall(f"{cmd}; echo __PCY_\"\"END__\n".encode())
            out = read_until(s, (marker + "\r\n").encode(), deadline).decode("utf-8", "ignore")
    except OSError:
        return ""
    lines = [ln for ln in out.splitlines()
             if marker not in ln and '__PCY_""END__' not in ln and not ln.rstrip().endswith("#")]
    return "\n".join(lines).strip()


def _strip_iac(sock, data: bytes) -> bytes:
    """Refuse every telnet option the server proposes and drop IAC sequences."""
    out, i = bytearray(), 0
    while i < len(data):
        if data[i] == 255 and i + 2 < len(data) and data[i + 1] in (251, 252, 253, 254):
            verb, opt = data[i + 1], data[i + 2]
            reply = 254 if verb in (251, 252) else 252      # WILL/WONT -> DONT, DO/DONT -> WONT
            try:
                sock.sendall(bytes([255, reply, opt]))
            except OSError:
                pass
            i += 3
        elif data[i] == 255 and i + 1 < len(data):
            i += 2
        else:
            out.append(data[i])
            i += 1
    return bytes(out)
