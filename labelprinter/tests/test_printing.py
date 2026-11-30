"""Copies, power-cut resume, app-restart resume and {rand}, with a fake USB printer.

Run: python -m unittest discover -s tests   (needs requirements.txt installed)
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import printer, render  # noqa: E402
from app.db import DB  # noqa: E402
from app.usbprinter import PrinterGone  # noqa: E402

DESIGN = {"elements": [
    {"type": "barcode", "data": "{rand}", "x": 2, "y": 2, "w": 50, "h": 20},
    {"type": "text", "text": "ID {rand}", "x": 2, "y": 24, "w": 50, "h": 8},
]}


class FakeUsb:
    writes, fail_at = [], None  # fail_at: raise PrinterGone on this write number (1-based)

    def __init__(self, info):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def write(self, data, **kw):
        if FakeUsb.fail_at == len(FakeUsb.writes) + 1:
            FakeUsb.fail_at = None
            raise PrinterGone("write: printer disconnected")
        FakeUsb.writes.append(data)


class PrintingTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "t.db")
        self.db = DB(self.path)
        self.svc = printer.PrinterService(self.db)
        self.svc._wait_label = lambda u, timeout_s=15: None
        printer.UsbSession = FakeUsb
        printer.find_device = lambda vid, pid: {"bus": 1, "dev": 2}
        FakeUsb.writes, FakeUsb.fail_at = [], None

    def run_next(self):
        self.svc._run_job(self.db.next_queued())

    def labels(self):
        return [w for w in FakeUsb.writes if b"PRINT 1" in w]

    def test_rand_codes_never_repeat(self):
        codes = {render.rand_code(n) for n in range(1, 200_001)}
        self.assertEqual(len(codes), 200_000)

    def test_each_copy_gets_its_own_code(self):
        jid = self.db.add_job("label", "t", render.clean_design(DESIGN), 5, None)["id"]
        self.run_next()
        job = self.db.get_job(jid)
        self.assertEqual((job["status"], job["printed"]), ("done", 5))
        self.assertEqual(len(set(self.labels())), 5)

    def test_power_cut_resumes_at_the_right_label(self):
        jid = self.db.add_job("label", "t", render.clean_design(DESIGN), 5, None)["id"]
        FakeUsb.fail_at = 3  # labels 1 and 2 out, power cut while sending the 3rd
        self.run_next()
        job = self.db.get_job(jid)
        self.assertEqual((job["status"], job["printed"], job["resync"]), ("queued", 2, 1))
        self.run_next()
        job = self.db.get_job(jid)
        self.assertEqual((job["status"], job["printed"]), ("done", 5))
        self.assertIn(b"GAPDETECT", FakeUsb.writes[2])  # paper resync before resuming
        self.assertEqual(len(self.labels()), 5)
        self.assertEqual(len(set(self.labels())), 5)

    def test_app_restart_resumes_instead_of_failing(self):
        jid = self.db.add_job("label", "t", render.clean_design(DESIGN), 5, None)["id"]
        self.db.set_status(jid, "printing")
        self.db.set_printed(jid, 2)
        job = DB(self.path).get_job(jid)  # reopening = app restart
        self.assertEqual((job["status"], job["printed"], job["resync"]), ("queued", 2, 1))


if __name__ == "__main__":
    unittest.main()
