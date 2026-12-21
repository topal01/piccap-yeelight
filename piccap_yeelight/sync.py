"""The main loop: PicCap frames in, bulb colours out."""
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .color import luma_to_brightness, screen_color
from .hyperion import FlatbufferServer
from .tv import TV
from .yeelight import Bulb, BulbError, MusicServer

Zone = Tuple[float, float]


@dataclass
class Settings:
    host: str
    piccap_port: int = 19400
    music_port: int = 55440
    update_hz: float = 10.0
    smoothing: float = 0.35
    fade_ms: int = 120
    dark_luma: int = 12
    min_brightness: int = 1
    frame_timeout: float = 2.0
    app_poll: float = 5.0
    drm_apps: List[str] = field(default_factory=lambda: ["netflix"])
    cinema_rgb: Tuple[int, int, int] = (255, 140, 50)
    cinema_brightness: int = 25


class ScreenSync:
    def __init__(self, settings: Settings, bulbs: List[Bulb], tv: Optional[TV] = None, log=print):
        self.s, self.bulbs, self.tv, self.log = settings, bulbs, tv or TV(), log
        self.stop = threading.Event()
        self._lock = threading.Lock()
        self._zones: List[Zone] = sorted({b.zone for b in bulbs})
        self._targets: Dict[Zone, Tuple[Tuple[int, int, int], int]] = {}
        self._frame_ts = 0.0
        self.frames = 0
        self.cinema = False

    # ---------------------------------------------------------------- inputs
    def on_frame(self, rgb: bytes, w: int, h: int):
        targets = {z: screen_color(rgb, w, h, z[0], z[1]) for z in self._zones}
        with self._lock:
            self._targets = targets
            self._frame_ts = time.time()
            self.frames += 1

    def _poll_tv(self):
        while not self.stop.wait(self.s.app_poll):
            if not self.tv.is_on():
                self.log("TV is off; stopping.")
                self.stop.set()
                return
            app = self.tv.foreground_app().lower()
            cinema = bool(app) and any(k.lower() in app for k in self.s.drm_apps)
            if cinema != self.cinema:
                self.log(f"cinema light ({app})" if cinema else "screen sync")
            self.cinema = cinema

    def _start_music(self):
        for b in self.bulbs:
            if b.conn is None:
                try:
                    b.start_music(self.s.host, self.s.music_port)
                except BulbError as e:
                    self.log(f"{b.name}: cannot start music mode: {e}")

    # ---------------------------------------------------------------- run
    def run(self):
        for b in self.bulbs:
            try:
                b.save()
            except BulbError as e:
                self.log(f"{b.name}: cannot read state ({e}); it will not be restored")
        workers = [
            FlatbufferServer(self.s.host, self.s.piccap_port, self.on_frame, self.stop, self.log).serve,
            MusicServer(self.s.host, self.s.music_port, self.bulbs, self.stop, self.log).serve,
        ]
        if self.tv.enabled:
            workers.append(self._poll_tv)
        threads = [threading.Thread(target=w, daemon=True) for w in workers]
        for t in threads:
            t.start()
        time.sleep(0.3)
        self._start_music()
        if self.tv.enabled:
            self.tv.piccap_start()
        self.log("running; Ctrl+C to stop")
        cur: Dict[str, List[float]] = {}
        last_retry = last_log = time.time()
        try:
            while not self.stop.is_set():
                time.sleep(1.0 / self.s.update_hz)
                if time.time() - last_retry > 10 and any(b.conn is None for b in self.bulbs):
                    last_retry = time.time()
                    self._start_music()
                if self.cinema:
                    for b in self.bulbs:
                        b.send(self.s.cinema_rgb, int(self.s.cinema_brightness * b.level), ms=800,
                               min_bright=self.s.min_brightness)
                    cur.clear()
                    continue
                with self._lock:
                    targets = self._targets
                    fresh = time.time() - self._frame_ts < self.s.frame_timeout
                if not targets or not fresh:
                    continue
                for b in self.bulbs:
                    (r, g, bl), luma = targets[b.zone]
                    v = [r, g, bl, luma]
                    prev = cur.get(b.name)
                    cur[b.name] = v if prev is None else [p + self.s.smoothing * (n - p) for p, n in zip(prev, v)]
                    c = cur[b.name]
                    bright = luma_to_brightness(c[3], self.s.dark_luma, self.s.min_brightness)
                    b.send((int(c[0]), int(c[1]), int(c[2])), int(bright * b.level), ms=self.s.fade_ms,
                           min_bright=self.s.min_brightness)
                if time.time() - last_log > 30:
                    last_log = time.time()
                    self.log(f"{self.frames} frames received")
        finally:
            self.stop.set()
            if self.tv.enabled:
                self.tv.piccap_stop()
            for b in self.bulbs:
                b.close()
                b.restore(self.log)
            self.log("stopped; bulbs restored")
