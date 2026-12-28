"""Low-level driver for the Mirabox M18 (USB 5548:1000), no vendor app needed.

Protocol: github.com/bidoofgoo/streamdock-m18 PROTOCOL.md (+ mirajazz, MiraboxSpace SDK).
- 1024-byte output reports, no report id (prepend 0x00), commands prefixed "CRT\\0\\0".
- Keys take 64x64 JPEGs. Image ids swap top/bottom rows relative to input ids.
- Presses arrive as 512-byte "ACK..OK" reports: byte 9 = key id, byte 10 = 1 down / 0 up.
- The panel reverts to its stock screen without host traffic; CONNECT + LIG every ~8s keeps it.
NEVER send "APPNEW" (firmware-update mode) or write the boot logo.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Callable, Optional

import hid

log = logging.getLogger("m18.device")

VID, PID, USAGE_PAGE = 0x5548, 0x1000, 0xFFA0
OUT = 1024
PREFIX = b"CRT\x00\x00"
KEEPALIVE_S = 8.0
SLEEP_GAP_S = 5.0  # the I/O loop never pauses this long unless the PC slept
RESUME_SETTLE_S = 3.0

ROWS, COLS = 3, 5
AUX = {0x25: "left", 0x30: "middle", 0x31: "right"}


def pos_name(row: int, col: int) -> str:
    return f"r{row}c{col}"


def image_id(row: int, col: int) -> int:
    return {0: 0x0B, 1: 0x06, 2: 0x01}[row] + col


def input_to_button(code: int) -> Optional[str]:
    """Map an input code to 'r0c0'..'r2c4' or 'aux:left|middle|right'."""
    if 1 <= code <= 15:
        return pos_name((code - 1) // 5, (code - 1) % 5)
    if code in AUX:
        return "aux:" + AUX[code]
    return None


class M18Device:
    """Owns the HID handle on a background thread: connect/reconnect, keepalive, input events."""

    def __init__(self, on_button: Callable[[str, bool], None], on_connect: Callable[[], None],
                 on_disconnect: Callable[[], None] = lambda: None, brightness: int = 60):
        self.on_button = on_button
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self._brightness = brightness
        self._led_brightness: Optional[int] = None
        self._led_frame: Optional[bytes] = None
        self._dev: Optional[hid.device] = None
        self._wlock = threading.RLock()
        self._sent: dict[str, str] = {}  # pos -> hash of last jpeg sent
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.connected = False
        self.last_error = ""

    # ---------- lifecycle ----------
    def start(self):
        self._thread = threading.Thread(target=self._run, name="m18-device", daemon=True)
        self._thread.start()

    def stop(self, clear: bool = True):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        if self._dev is not None:
            try:
                if clear:
                    self._cmd(b"CLE\x00\x00\x00\xff")
                    self._cmd(b"STP")
            except Exception:
                pass
            self._close()

    def _open(self) -> bool:
        paths = [d["path"] for d in hid.enumerate(VID, PID) if d["usage_page"] == USAGE_PAGE]
        if not paths:
            self.last_error = "M18 not found (unplugged?)"
            return False
        dev = hid.device()
        try:
            dev.open_path(paths[0])
        except OSError as e:
            self.last_error = f"open failed (is the StreamDock app running?): {e}"
            return False
        self._dev = dev
        self._sent.clear()
        self._cmd(b"DIS")
        self._cmd(b"CONNECT")
        self._cmd(b"LIG\x00\x00" + bytes([self._brightness]))
        self._cmd(b"CLE\x00\x00\x00\xff")
        self._cmd(b"STP")
        if self._led_frame is not None:  # colour first, then brightness
            self._cmd(b"SETLB" + self._led_frame)
        if self._led_brightness is not None:
            time.sleep(0.05)
            self._cmd(b"LBLIG" + bytes([self._led_brightness]))
            if self._led_frame is not None:
                threading.Timer(0.25, self._resend_frame).start()
        self.connected = True
        self.last_error = ""
        log.info("M18 connected")
        return True

    def _close(self):
        with self._wlock:
            if self._dev is not None:
                try:
                    self._dev.close()
                except Exception:
                    pass
            self._dev = None
        if self.connected:
            self.connected = False
            log.info("M18 disconnected")
            try:
                self.on_disconnect()
            except Exception:
                log.exception("on_disconnect")

    def _run(self):
        last_ka = 0.0
        last_loop = time.time()
        while not self._stop.is_set():
            # The deck can reset to its stock screen during PC sleep while the HID handle stays
            # valid. Keepalives then succeed but don't bring it back, so do a full reconnect.
            gap, last_loop = time.time() - last_loop, time.time()
            if gap >= SLEEP_GAP_S:
                log.info("PC slept or stalled for %.0fs; reinitialising the M18", gap)
                self._close()
                self._stop.wait(RESUME_SETTLE_S)
                last_loop = time.time()
                continue
            if self._dev is None:
                # The handshake can fail partway (USB still settling after a dropout). That must
                # never escape: it would kill this thread and nothing would reconnect again.
                try:
                    opened = self._open()
                except Exception as e:
                    err = f"connect failed: {e}"
                    if err != self.last_error:  # retried every 2 s, so log it once
                        log.warning("%s; retrying", err)
                    self.last_error = err
                    self._close()
                    opened = False
                if not opened:
                    self._stop.wait(2.0)
                    continue
                try:
                    self.on_connect()
                except Exception:
                    log.exception("on_connect")
                last_ka = last_loop = time.time()  # drawing all keys may be slow; not a sleep
            try:
                if time.time() - last_ka >= KEEPALIVE_S:
                    self._cmd(b"CONNECT")
                    self._cmd(b"LIG\x00\x00" + bytes([self._brightness]))
                    if self._led_frame is not None:  # colour keepalive: frame only, never LBLIG
                        self._cmd(b"SETLB" + self._led_frame)
                    last_ka = time.time()
                r = self._dev.read(512, 100)
                if r and bytes(r[0:3]) == b"ACK" and bytes(r[5:7]) == b"OK":
                    btn = input_to_button(r[9])
                    if btn:
                        try:
                            self.on_button(btn, bool(r[10]))
                        except Exception:
                            log.exception("on_button %s", btn)
            except (OSError, ValueError, AttributeError) as e:
                self.last_error = f"I/O error: {e}"
                log.warning("device I/O error: %s", e)
                self._close()
                self._stop.wait(1.0)

    # ---------- commands ----------
    def _write(self, payload: bytes):
        with self._wlock:
            if self._dev is None:
                raise OSError("not connected")
            n = self._dev.write(b"\x00" + payload.ljust(OUT, b"\x00"))
            if n < 0:
                raise OSError("write failed")

    def _cmd(self, body: bytes):
        self._write(PREFIX + body)

    def set_brightness(self, pct: int):
        self._brightness = max(0, min(100, int(pct)))
        if self._dev is not None:
            try:
                self._cmd(b"LIG\x00\x00" + bytes([self._brightness]))
            except OSError:
                pass

    @property
    def brightness(self) -> int:
        return self._brightness

    # ---------- LED light strip (24 LEDs: 0-21 ring, 22-23 front) ----------
    # LBLIG renders asynchronously and wipes a SETLB frame sent right after it, so colour goes
    # first and brightness changes never re-send the colour immediately.
    LEDS = 24

    def set_leds(self, colors: list[tuple[int, int, int]] | tuple[int, int, int]):
        if isinstance(colors, tuple):
            colors = [colors] * self.LEDS
        frame = b"".join(bytes(max(0, min(255, int(v))) for v in c) for c in colors[:self.LEDS])
        frame = frame.ljust(self.LEDS * 3, b"\x00")
        if frame == self._led_frame and self._dev is not None:
            return
        self._led_frame = frame
        if self._dev is not None:
            try:
                self._cmd(b"SETLB" + frame)
            except OSError:
                pass

    def set_led_brightness(self, pct: int, force: bool = False):
        pct = max(0, min(100, int(pct)))
        if pct == self._led_brightness and not force:
            return
        self._led_brightness = pct
        if self._dev is not None:
            try:
                self._cmd(b"LBLIG" + bytes([pct]))
                if self._led_frame is not None:  # re-assert colour after the async render settles
                    threading.Timer(0.25, self._resend_frame).start()
            except OSError:
                pass

    def _resend_frame(self):
        if self._dev is not None and self._led_frame is not None:
            try:
                self._cmd(b"SETLB" + self._led_frame)
            except OSError:
                pass

    @property
    def led_brightness(self) -> int:
        return self._led_brightness

    def set_key_jpeg(self, pos: str, jpeg: bytes, force: bool = False):
        """pos = 'r{row}c{col}'. Skips the write if the same image is already shown."""
        h = hashlib.md5(jpeg).hexdigest()
        if not force and self._sent.get(pos) == h:
            return
        row, col = int(pos[1]), int(pos[3])
        with self._wlock:
            if self._dev is None:
                return
            try:
                self._cmd(b"BAT\x00\x00" + len(jpeg).to_bytes(2, "big") + bytes([image_id(row, col)]))
                for i in range(0, len(jpeg), OUT):
                    self._write(jpeg[i:i + OUT])
                self._cmd(b"STP")
                self._sent[pos] = h
            except OSError as e:
                log.warning("image write failed: %s", e)

    def invalidate(self):
        self._sent.clear()
