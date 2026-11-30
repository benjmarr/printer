"""Minimal hotplug-safe USB printer access via Linux usbfs (no libusb).

The device is looked up in sysfs by VID:PID on every call, so it does not matter
how often the printer is switched off and on, or which /dev/bus/usb node it
gets. Each session opens the node, detaches the kernel usblp driver if bound,
claims the printer interface, and releases everything on close.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import glob
import os
import struct
import time

SYSFS = "/sys/bus/usb/devices"
DEVFS = "/dev/bus/usb"


def _ioc(direction: int, kind: str, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord(kind) << 8) | nr


class _Bulk(ctypes.Structure):
    _fields_ = [("ep", ctypes.c_uint), ("len", ctypes.c_uint),
                ("timeout", ctypes.c_uint), ("data", ctypes.c_void_p)]


class _DisconnectClaim(ctypes.Structure):
    _fields_ = [("interface", ctypes.c_uint), ("flags", ctypes.c_uint),
                ("driver", ctypes.c_char * 256)]


USBDEVFS_BULK = _ioc(3, "U", 2, ctypes.sizeof(_Bulk))
USBDEVFS_CLAIMINTERFACE = _ioc(2, "U", 15, 4)
USBDEVFS_RELEASEINTERFACE = _ioc(2, "U", 16, 4)
USBDEVFS_DISCONNECT_CLAIM = _ioc(2, "U", 27, ctypes.sizeof(_DisconnectClaim))

_GONE = {errno.ENODEV, errno.ENOENT, errno.ESHUTDOWN, errno.EPIPE, errno.EPROTO, errno.EIO, errno.ENXIO}


class PrinterError(Exception):
    pass


class PrinterGone(PrinterError):
    pass


def _read(path: str) -> str:
    with open(path) as f:
        return f.read().strip()


def find_device(vid: str, pid: str) -> dict | None:
    """Return info about the first matching USB device, or None."""
    vid, pid = vid.lower(), pid.lower()
    for d in glob.glob(os.path.join(SYSFS, "*")):
        name = os.path.basename(d)
        if ":" in name:
            continue
        try:
            if _read(d + "/idVendor").lower() != vid or _read(d + "/idProduct").lower() != pid:
                continue
            bus, dev = int(_read(d + "/busnum")), int(_read(d + "/devnum"))
        except (OSError, ValueError):
            continue
        iface, ep_out, ep_in = 0, 0x02, 0x81
        for idir in sorted(glob.glob(d + ":*")):
            try:
                if int(_read(idir + "/bInterfaceClass"), 16) != 7:
                    continue
                iface = int(_read(idir + "/bInterfaceNumber"), 16)
                for ep in glob.glob(idir + "/ep_*"):
                    if _read(ep + "/type") != "Bulk":
                        continue
                    addr = int(_read(ep + "/bEndpointAddress"), 16)
                    if _read(ep + "/direction") == "out":
                        ep_out = addr
                    else:
                        ep_in = addr
                break
            except (OSError, ValueError):
                continue
        return {"sysname": name, "bus": bus, "dev": dev, "iface": iface,
                "ep_out": ep_out, "ep_in": ep_in,
                "node": os.path.join(DEVFS, f"{bus:03d}", f"{dev:03d}")}
    return None


class UsbSession:
    def __init__(self, info: dict):
        self.info = info
        self.fd = -1
        try:
            self.fd = os.open(info["node"], os.O_RDWR)
        except FileNotFoundError as e:
            raise PrinterGone("printer disconnected") from e
        except OSError as e:
            raise PrinterError(f"cannot open {info['node']}: {e.strerror}") from e
        try:
            dc = _DisconnectClaim(info["iface"], 0, b"")
            fcntl.ioctl(self.fd, USBDEVFS_DISCONNECT_CLAIM, dc)
        except OSError as e:
            if e.errno in (errno.ENOTTY, errno.EINVAL):  # very old kernel
                fcntl.ioctl(self.fd, USBDEVFS_CLAIMINTERFACE, struct.pack("I", info["iface"]))
            else:
                self.close()
                raise self._err(e, "claim") from e

    @staticmethod
    def _err(e: OSError, what: str) -> PrinterError:
        if e.errno == errno.ETIMEDOUT:
            return PrinterError(f"{what}: printer did not respond (timeout)")
        if e.errno in _GONE:
            return PrinterGone(f"{what}: printer disconnected")
        if e.errno == errno.EBUSY:
            return PrinterError(f"{what}: device busy")
        return PrinterError(f"{what}: {e.strerror or e}")

    def _xfer(self, ep: int, buf, length: int, timeout_ms: int) -> int:
        b = _Bulk(ep, length, timeout_ms, ctypes.addressof(buf))
        return fcntl.ioctl(self.fd, USBDEVFS_BULK, b)

    def write(self, data: bytes, timeout_ms: int = 5000, chunk: int = 4096, deadline: float | None = None):
        mv = memoryview(data)
        off = 0
        while off < len(mv):
            if deadline and time.monotonic() > deadline:
                raise PrinterError("write: job timed out")
            part = bytes(mv[off:off + chunk])
            buf = ctypes.create_string_buffer(part, len(part))
            try:
                n = self._xfer(self.info["ep_out"], buf, len(part), timeout_ms)
            except OSError as e:
                raise self._err(e, "write") from e
            off += n if n > 0 else len(part)

    def read(self, size: int = 64, timeout_ms: int = 300) -> bytes:
        buf = ctypes.create_string_buffer(size)
        try:
            n = self._xfer(self.info["ep_in"], buf, size, timeout_ms)
        except OSError as e:
            if e.errno == errno.ETIMEDOUT:
                return b""
            raise self._err(e, "read") from e
        return buf.raw[:n]

    def query_status(self) -> int | None:
        """TSPL <ESC>!? : one status byte, or None if the printer does not answer."""
        for _ in range(4):  # drain stale input
            if not self.read(64, 30):
                break
        self.write(b"\x1b!?", 1000)
        resp = self.read(64, 600)
        return resp[0] if resp else None

    def close(self):
        if self.fd >= 0:
            try:
                fcntl.ioctl(self.fd, USBDEVFS_RELEASEINTERFACE, struct.pack("I", self.info["iface"]))
            except OSError:
                pass
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
