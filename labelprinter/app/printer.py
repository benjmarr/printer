"""Printer monitor + job worker. Never assumes the printer is present."""
from __future__ import annotations

import logging
import threading
import time

from . import render
from .usbprinter import PrinterError, PrinterGone, UsbSession, find_device

log = logging.getLogger("labelprinter.printer")

POLL_S = 2.0
STATUS_BITS = {  # TSPL <ESC>!? status byte
    0x01: "head open", 0x02: "paper jam", 0x04: "out of paper", 0x08: "out of ribbon",
    0x10: "paused", 0x20: "printing", 0x40: "cover open", 0x80: "printer error",
}
BLOCKING = 0x01 | 0x02 | 0x04 | 0x40  # don't start a job in these states
IGNORED = 0x08  # direct thermal: no ribbon


def decode(b: int | None) -> list[str]:
    if b is None:
        return []
    return [name for bit, name in STATUS_BITS.items() if b & bit and not bit & IGNORED]


class PrinterService:
    def __init__(self, db):
        self.db = db
        self.usb_lock = threading.Lock()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.online = False
        self.status_byte: int | None = None
        self.device: dict | None = None
        self.busy = False
        self.current_job: int | None = None
        self.progress: tuple[int, int] | None = None
        self.last_error: str | None = None
        self.changed_at = time.time()

    # ---------------------------------------------------------------- helpers
    def settings(self) -> dict:
        return render.clean_settings(self.db.get_settings())

    def snapshot(self) -> dict:
        flags = decode(self.status_byte)
        return {
            "online": self.online,
            "flags": flags,
            "status_known": self.status_byte is not None,
            "blocked": bool(self.online and self.status_byte is not None and self.status_byte & BLOCKING),
            "busy": self.busy,
            "current_job": self.current_job,
            "progress": list(self.progress) if self.progress else None,
            "queued": self.db.count_queued(),
            "last_error": self.last_error,
            "device": (f"USB bus {self.device['bus']} device {self.device['dev']}" if self.device else None),
            "since": self.changed_at,
        }

    def start(self):
        threading.Thread(target=self._monitor, name="printer-monitor", daemon=True).start()
        threading.Thread(target=self._worker, name="printer-worker", daemon=True).start()

    def _set_online(self, online: bool, info: dict | None):
        if online != self.online:
            self.changed_at = time.time()
            log.info("printer %s", "ONLINE" if online else "OFFLINE")
            if online:
                self.wake.set()
            else:
                self.status_byte = None
        self.online, self.device = online, info

    # ---------------------------------------------------------------- monitor
    def _monitor(self):
        while not self.stop.is_set():
            try:
                s = self.settings()
                info = find_device(s["usb_vid"], s["usb_pid"])
                self._set_online(info is not None, info)
                if info and not self.busy and self.usb_lock.acquire(blocking=False):
                    try:
                        with UsbSession(info) as u:
                            prev = self.status_byte
                            self.status_byte = u.query_status()
                            if prev is not None and prev & BLOCKING and not (self.status_byte or 0) & BLOCKING:
                                self.wake.set()
                    except PrinterGone:
                        self._set_online(False, None)
                    except PrinterError as e:
                        log.debug("status query failed: %s", e)
                        self.status_byte = None
                    finally:
                        self.usb_lock.release()
            except Exception:  # never let the monitor die
                log.exception("monitor error")
            self.stop.wait(POLL_S)

    # ---------------------------------------------------------------- worker
    def _worker(self):
        while not self.stop.is_set():
            self.wake.wait(POLL_S)
            self.wake.clear()
            try:
                while self.online and not self.stop.is_set():
                    if self.status_byte is not None and self.status_byte & BLOCKING:
                        break
                    job = self.db.next_queued()
                    if not job:
                        break
                    self._run_job(job)
            except Exception:
                log.exception("worker error")

    def _label_bytes(self, job: dict, s: dict) -> bytes:
        if job["kind"] == "test":
            return render.build_tspl(render.test_image(s), s)
        # Rendered per label: each one gets its own {rand} code, never reused.
        code = render.rand_code(self.db.next_rand()) if render.uses_rand(job["design"]) else None
        return render.build_tspl(render.render_for_print(job["design"], s, code=code), s)

    def _run_job(self, job: dict):
        s = self.settings()
        jid, copies, start = job["id"], job["copies"], job.get("printed") or 0
        self.db.set_status(jid, "printing")
        self.current_job, self.busy = jid, True
        self.progress = (start, copies)
        try:
            self._print_copies(job, s)
            resumed = start > 0 or bool(job.get("resync"))
            self.db.set_status(jid, "done", "Resumed after an interruption mid-job" if resumed else None)
            self.last_error = None
            log.info("job %s printed (%s copies)", jid, copies)
        except PrinterGone as e:
            # Switched off / unplugged mid-job: keep the job, resume when the printer is back.
            done = self.progress[0] if self.progress else start
            msg = (f"Interrupted after {done} of {copies} label{'s' if copies != 1 else ''} ({e}). "
                   f"The remaining {copies - done} will print when the printer is back on.")
            self.db.requeue_interrupted(jid, done, msg)
            self.last_error = f"Job #{jid}: {msg}"
            log.warning("job %s interrupted at %s/%s: %s", jid, done, copies, e)
            self._set_online(False, None)
        except PrinterError as e:
            done = self.progress[0] if self.progress else start
            msg = f"{e} ({done} of {copies} printed)"
            self.last_error = f"Job #{jid} failed: {msg}"
            self.db.set_status(jid, "failed", msg)
            log.warning("job %s failed: %s", jid, msg)
        except Exception as e:
            self.db.set_status(jid, "failed", f"internal error: {e}")
            log.exception("job %s crashed", jid)
        finally:
            self.current_job, self.busy, self.progress = None, False, None

    def _print_copies(self, job: dict, s: dict):
        """Print one label at a time and confirm each before sending the next, so an
        interruption always knows exactly how many labels came out."""
        if not self.usb_lock.acquire(timeout=5):
            raise PrinterError("printer busy")
        try:
            info = find_device(s["usb_vid"], s["usb_pid"])
            if not info:
                raise PrinterGone("printer is off")
            with UsbSession(info) as u:
                if job.get("resync"):
                    # After a power cut mid-label the printer has lost the paper position.
                    # FORMFEED only feeds one label length from wherever it is, so re-run gap
                    # detection, which stops at the start of the next label.
                    log.info("job %s: gap re-detect before resuming", job["id"])
                    u.write(render.calibrate_tspl(s), timeout_ms=5000)
                    self._wait_label(u, timeout_s=30)
                    time.sleep(1.0)
                    self.db.clear_resync(job["id"])
                start, copies = job.get("printed") or 0, job["copies"]
                for k in range(start, copies):
                    u.write(self._label_bytes(job, s), timeout_ms=5000)
                    self._wait_label(u)
                    self.progress = (k + 1, copies)
                    self.db.set_printed(job["id"], k + 1)
        finally:
            self.usb_lock.release()

    def _wait_label(self, u: UsbSession, timeout_s: float = 15):
        """Block until the printer has finished the label it was just sent.

        Observed on this printer: status reads 0 (not started), then 0x20 (printing) or no
        answer while busy, then 0 again when the label is out."""
        t0 = time.monotonic()
        seen_busy, silent = False, 0
        while time.monotonic() - t0 < timeout_s:
            st = u.query_status()  # raises PrinterGone if the printer vanishes
            if st is None:
                # Silence happens while the printer is still receiving data; it is NOT proof
                # that the label has started, so only an explicit 0x20 counts as "printing".
                silent += 1
                if silent >= 8:  # never answers: assume done
                    return
                continue
            silent = 0
            self.status_byte = st
            if st & BLOCKING:
                raise PrinterError("printer reports: " + ", ".join(decode(st)))
            if st & 0x20:
                seen_busy = True
            elif seen_busy or time.monotonic() - t0 > 3:
                return
            time.sleep(0.1)
        raise PrinterError("timed out waiting for the printer to finish a label")

    def _send(self, data: bytes, timeout_s: float):
        s = self.settings()
        if not self.usb_lock.acquire(timeout=5):
            raise PrinterError("printer busy")
        try:
            info = find_device(s["usb_vid"], s["usb_pid"])
            if not info:
                raise PrinterGone("printer is off")
            with UsbSession(info) as u:
                u.write(data, timeout_ms=5000, deadline=time.monotonic() + timeout_s)
        finally:
            self.usb_lock.release()

    # ---------------------------------------------------------------- direct commands
    def direct(self, data: bytes, timeout_s: float = 15):
        if not self.online:
            raise PrinterGone("printer is off")
        self.busy = True
        try:
            self._send(data, timeout_s)
        except PrinterGone:
            self._set_online(False, None)
            raise
        finally:
            self.busy = False
