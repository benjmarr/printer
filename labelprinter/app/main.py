"""Label printer web app (FastAPI)."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import render
from .db import DB
from .printer import PrinterService
from .usbprinter import PrinterError

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

DATA_DIR = os.environ.get("DATA_DIR", "/data")
STATIC = os.path.join(os.path.dirname(__file__), "static")

db = DB(os.path.join(DATA_DIR, "labelprinter.db"))
svc = PrinterService(db)


@asynccontextmanager
async def lifespan(_app):
    if not db.get_settings():
        db.put_settings(render.DEFAULT_SETTINGS)
    svc.start()
    yield
    svc.stop.set()


app = FastAPI(title="Label printer", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

NO_STORE = {"Cache-Control": "no-store"}


def _png(data: bytes) -> Response:
    return Response(data, media_type="image/png", headers=NO_STORE)


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"), headers=NO_STORE)


@app.get("/healthz")
def healthz():
    return {"ok": True}


# ---------------------------------------------------------------- status / settings
@app.get("/api/status")
def status():
    return JSONResponse(svc.snapshot(), headers=NO_STORE)


@app.get("/api/meta")
def meta():
    s = svc.settings()
    return {"fonts": render.font_families(), "settings": s, "defaults": render.DEFAULT_SETTINGS}


@app.get("/api/settings")
def get_settings():
    return svc.settings()


@app.put("/api/settings")
def put_settings(body: dict = Body(...)):
    s = render.clean_settings({**svc.settings(), **body})
    db.put_settings(s)
    return s


# ---------------------------------------------------------------- preview / print
@app.post("/api/preview")
def preview(body: dict = Body(...)):
    s = svc.settings()
    code = render.rand_code(db.peek_rand())  # shows the next code without using it up
    img = render.to_mono(render.render_design(body.get("design") or body, s, code=code))
    return _png(render.png_bytes(img))


def _thumb(design: dict, s: dict) -> bytes:
    return render.png_bytes(render.render_for_print(design, s, code=render.rand_code(db.peek_rand())), 0.5)


def _enqueue_check(queue: bool):
    if not svc.online and not queue:
        raise HTTPException(409, "Printer off")


@app.post("/api/print")
def print_label(body: dict = Body(...)):
    _enqueue_check(bool(body.get("queue")))
    s = svc.settings()
    design = render.clean_design(body.get("design"))
    copies = int(render._num(body.get("copies"), 1, 1, 999))
    name = str(body.get("name") or "")[:120] or None
    job = db.add_job("label", name, design, copies, _thumb(design, s))
    svc.wake.set()
    return job


@app.post("/api/printer/test")
def print_test(body: dict = Body(default={})):
    _enqueue_check(bool(body.get("queue")))
    s = svc.settings()
    job = db.add_job("test", "Test label", None, 1, render.png_bytes(render.test_image(s), 0.5))
    svc.wake.set()
    return job


def _direct(data: bytes):
    if svc.busy:
        raise HTTPException(409, "Printer busy")
    try:
        svc.direct(data)
    except PrinterError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/api/printer/calibrate")
def calibrate():
    return _direct(render.calibrate_tspl(svc.settings()))


@app.post("/api/printer/feed")
def feed():
    return _direct(render.feed_tspl(svc.settings()))


# ---------------------------------------------------------------- jobs
@app.get("/api/jobs")
def jobs():
    return JSONResponse(db.list_jobs(), headers=NO_STORE)


@app.get("/api/jobs/{jid}")
def job(jid: int):
    j = db.get_job(jid, with_design=True)
    if not j:
        raise HTTPException(404, "No such job")
    return j


@app.get("/api/jobs/{jid}/thumb.png")
def job_thumb(jid: int):
    t = db.get_thumb(jid)
    if not t:
        raise HTTPException(404)
    return Response(t, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@app.delete("/api/jobs/{jid}")
def cancel(jid: int):
    if not db.cancel_job(jid):
        raise HTTPException(409, "Only queued jobs can be cancelled")
    return {"ok": True}


@app.post("/api/jobs/{jid}/reprint")
def reprint(jid: int, body: dict = Body(default={})):
    j = db.get_job(jid, with_design=True)
    if not j:
        raise HTTPException(404, "No such job")
    _enqueue_check(bool(body.get("queue")))
    s = svc.settings()
    if j["kind"] == "test":
        new = db.add_job("test", "Test label", None, 1, render.png_bytes(render.test_image(s), 0.5))
    else:
        new = db.add_job("label", j["name"], j["design"], j["copies"], _thumb(j["design"], s))
    svc.wake.set()
    return new


# ---------------------------------------------------------------- templates
def _name(body: dict) -> str:
    n = str(body.get("name") or "").strip()[:120]
    if not n:
        raise HTTPException(400, "Name required")
    return n


@app.get("/api/templates")
def templates():
    return db.list_templates()


@app.post("/api/templates")
def create_template(body: dict = Body(...)):
    tid = db.create_template(_name(body), render.clean_design(body.get("design")))
    return db.get_template(tid)


@app.get("/api/templates/{tid}")
def get_template(tid: int):
    t = db.get_template(tid)
    if not t:
        raise HTTPException(404, "No such template")
    return t


@app.put("/api/templates/{tid}")
def update_template(tid: int, body: dict = Body(...)):
    name = _name(body) if "name" in body else None
    design = render.clean_design(body["design"]) if "design" in body else None
    if not db.update_template(tid, name, design):
        raise HTTPException(404, "No such template")
    return db.get_template(tid)


@app.delete("/api/templates/{tid}")
def delete_template(tid: int):
    if not db.delete_template(tid):
        raise HTTPException(404, "No such template")
    return {"ok": True}


@app.get("/api/templates/{tid}/thumb.png")
def template_thumb(tid: int):
    t = db.get_template(tid)
    if not t:
        raise HTTPException(404)
    return _png(_thumb(t["design"], svc.settings()))
