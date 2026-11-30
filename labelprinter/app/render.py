"""Server-side label rendering. One code path feeds the browser preview and the printer."""
from __future__ import annotations

import datetime as dt
import glob
import io
import math
import os
import re
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont, ImageOps

FONT_FILES = {
    # family: (regular, bold)
    "Inter": ("Inter-Regular.otf", "Inter-Bold.otf"),
    "Roboto": ("Roboto-Regular.ttf", "Roboto-Bold.ttf"),
    "Roboto Condensed": ("RobotoCondensed-Regular.ttf", "RobotoCondensed-Bold.ttf"),
    "Bebas Neue": ("BebasNeue-Regular.otf", "BebasNeue-Bold.otf"),
    "League Spartan": ("LeagueSpartan-Regular.otf", "LeagueSpartan-Bold.otf"),
    "JetBrains Mono": ("JetBrainsMono-Regular.ttf", "JetBrainsMono-Bold.ttf"),
    "DejaVu Sans": ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
    "DejaVu Serif": ("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf"),
}
DEFAULT_FONT = "Inter"


@lru_cache(maxsize=1)
def _font_index() -> dict[str, str]:
    idx = {}
    for root in ("/usr/share/fonts", os.path.join(os.path.dirname(__file__), "fonts")):
        for p in glob.glob(os.path.join(root, "**", "*.[ot]tf"), recursive=True):
            idx.setdefault(os.path.basename(p), p)
    return idx


def font_families() -> list[str]:
    idx = _font_index()
    return [f for f, (r, _b) in FONT_FILES.items() if r in idx]


@lru_cache(maxsize=256)
def get_font(family: str, bold: bool, px: int) -> ImageFont.FreeTypeFont:
    idx = _font_index()
    files = FONT_FILES.get(family) or FONT_FILES[DEFAULT_FONT]
    path = idx.get(files[1] if bold else files[0]) or idx.get(files[0])
    if not path:
        path = idx.get(FONT_FILES["DejaVu Sans"][1 if bold else 0])
    if not path:
        return ImageFont.load_default(max(px, 6))
    return ImageFont.truetype(path, max(px, 4))


# ---------------------------------------------------------------- settings

DEFAULT_SETTINGS = {
    "label_w_mm": 59.0,
    "label_h_mm": 37.0,
    "gap_mm": 2.0,
    "gap_offset_mm": 0.0,
    "dpi": 203,
    "density": 8,
    "speed": 4,
    "direction": 1,
    "x_offset_mm": -0.75,
    "y_offset_mm": 0.0,
    "usb_vid": "09c5",
    "usb_pid": "0588",
}

_SETTING_LIMITS = {
    "label_w_mm": (10, 104), "label_h_mm": (5, 300), "gap_mm": (0, 20), "gap_offset_mm": (-10, 10),
    "dpi": (100, 600), "density": (0, 15), "speed": (1, 8), "direction": (0, 1),
    "x_offset_mm": (-20, 40), "y_offset_mm": (-10, 20),
}


def clean_settings(raw: dict) -> dict:
    s = dict(DEFAULT_SETTINGS)
    for k, default in DEFAULT_SETTINGS.items():
        if k not in raw:
            continue
        v = raw[k]
        try:
            if isinstance(default, str):
                v = str(v).strip().lower()
                if not re.fullmatch(r"[0-9a-f]{4}", v):
                    continue
            elif isinstance(default, int):
                v = int(round(float(v)))
            else:
                v = round(float(v), 2)
        except (TypeError, ValueError):
            continue
        if k in _SETTING_LIMITS:
            lo, hi = _SETTING_LIMITS[k]
            v = min(max(v, lo), hi)
        s[k] = v
    return s


def mm2d(mm: float, dpi: int) -> int:
    return int(round(mm * dpi / 25.4))


def canvas_dots(settings: dict, rotation: int) -> tuple[int, int]:
    w, h = mm2d(settings["label_w_mm"], settings["dpi"]), mm2d(settings["label_h_mm"], settings["dpi"])
    return (h, w) if rotation in (90, 270) else (w, h)


# ---------------------------------------------------------------- placeholders

_PH = re.compile(r"\{(date|time|datetime|day|month|year)(?::([^}]*))?\}")
_PH_DEFAULT = {"date": "%d/%m/%Y", "time": "%H:%M", "datetime": "%d/%m/%Y %H:%M",
               "day": "%A", "month": "%B", "year": "%Y"}


# {rand}: a 6-character code that looks random but is a persistent label counter pushed
# through a bijection on 2**30, so two labels can never get the same code (until ~1 billion).
_RAND = "{rand}"
_B32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I, L, O, U
_M = (1 << 30) - 1


def rand_code(n: int) -> str:
    x = (n * 0x2545F49 + 0x1B873593) & _M
    x ^= x >> 15
    x = (x * 0x3C2B4E1) & _M
    x ^= x >> 13
    return "".join(_B32[(x >> (5 * i)) & 31] for i in range(5, -1, -1))


def uses_rand(design: dict | None) -> bool:
    if not design:
        return False
    return any(_RAND in str(el.get("text", "")) or _RAND in str(el.get("data", ""))
               for el in design.get("elements", []))


def fill_placeholders(text: str, now: dt.datetime | None = None, code: str | None = None) -> str:
    now = now or dt.datetime.now()
    if code is not None:
        text = text.replace(_RAND, code)

    def rep(m):
        fmt = m.group(2) or _PH_DEFAULT[m.group(1)]
        try:
            return now.strftime(fmt)
        except ValueError:
            return m.group(0)

    return _PH.sub(rep, text)


# ---------------------------------------------------------------- design model

def _num(v, default, lo=None, hi=None):
    try:
        v = float(v)
        if math.isnan(v):
            raise ValueError
    except (TypeError, ValueError):
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def clean_design(d: dict | None) -> dict:
    d = d if isinstance(d, dict) else {}
    rot = int(_num(d.get("rotation"), 0))
    out = {
        "rotation": rot if rot in (0, 90, 180, 270) else 0,
        "inverse": bool(d.get("inverse", False)),
        "border": bool(d.get("border", False)),
        "border_mm": _num(d.get("border_mm"), 0.5, 0.1, 5),
        "elements": [],
    }
    for e in (d.get("elements") or [])[:40]:
        if not isinstance(e, dict):
            continue
        t = e.get("type", "text")
        if t not in ("text", "qr", "barcode"):
            continue
        el = {
            "id": str(e.get("id", ""))[:40],
            "type": t,
            "x": _num(e.get("x"), 1, -200, 400), "y": _num(e.get("y"), 1, -200, 400),
            "w": _num(e.get("w"), 20, 1, 400), "h": _num(e.get("h"), 10, 1, 400),
        }
        if t == "text":
            el.update({
                "text": str(e.get("text", ""))[:2000],
                "font": e.get("font") if e.get("font") in FONT_FILES else DEFAULT_FONT,
                "size": _num(e.get("size"), 14, 3, 400),
                "bold": bool(e.get("bold", False)),
                "align": e.get("align") if e.get("align") in ("left", "center", "right") else "center",
                "valign": e.get("valign") if e.get("valign") in ("top", "middle", "bottom") else "middle",
                "autofit": bool(e.get("autofit", True)),
                "wrap": bool(e.get("wrap", False)),
                "line_spacing": _num(e.get("line_spacing"), 1.0, 0.5, 3),
            })
        elif t == "qr":
            el.update({"data": str(e.get("data", ""))[:1500],
                       "ec": e.get("ec") if e.get("ec") in ("L", "M", "Q", "H") else "M"})
        else:
            el.update({"data": str(e.get("data", ""))[:80], "show_text": bool(e.get("show_text", True))})
        out["elements"].append(el)
    return out


# ---------------------------------------------------------------- element renderers

def _wrap_lines(lines: list[str], font, max_w: int) -> list[str]:
    out = []
    for line in lines:
        words = line.split(" ")
        cur = ""
        for w in words:
            cand = w if not cur else cur + " " + w
            if not cur or font.getlength(cand) <= max_w:
                cur = cand
            else:
                out.append(cur)
                cur = w
        out.append(cur)
    return out


def _text_block(lines: list[str], font, align: str, spacing: float) -> Image.Image | None:
    """Render lines as a white-on-black L mask, cropped to the ink."""
    asc, desc = font.getmetrics()
    lh = int(round((asc + desc) * spacing))
    widths = [int(math.ceil(font.getlength(l))) for l in lines]
    bw = max(widths + [1]) + 4
    bh = lh * (len(lines) - 1) + asc + desc + 4
    img = Image.new("L", (bw, bh), 0)
    dr = ImageDraw.Draw(img)
    for i, (l, w) in enumerate(zip(lines, widths)):
        x = 2 if align == "left" else (bw - 2 - w if align == "right" else (bw - w) // 2)
        dr.text((x, 2 + i * lh), l, font=font, fill=255)
    bbox = img.getbbox()
    if not bbox:
        return None
    if align == "left":
        bbox = (min(bbox[0], 2), bbox[1], bbox[2], bbox[3])
    return img.crop(bbox)


def _render_text(el: dict, bw: int, bh: int, dpi: int, now, code=None) -> Image.Image | None:
    text = fill_placeholders(el["text"], now, code).replace("\r", "")
    if not text.strip():
        return None
    raw_lines = text.split("\n")

    def build(px):
        font = get_font(el["font"], el["bold"], px)
        lines = _wrap_lines(raw_lines, font, bw) if el["wrap"] else raw_lines
        return _text_block(lines, font, el["align"], el["line_spacing"])

    px = max(4, int(round(el["size"] * dpi / 72)))
    blk = build(px)
    if el["autofit"] and blk is not None and (blk.width > bw or blk.height > bh):
        lo, hi, best = 4, px, None
        while lo <= hi:
            mid = (lo + hi) // 2
            b = build(mid)
            if b is None or (b.width <= bw and b.height <= bh):
                best, lo = b, mid + 1
            else:
                hi = mid - 1
        blk = best if best is not None else build(4)
    return blk


def _render_qr(el: dict, bw: int, bh: int) -> Image.Image | None:
    import qrcode
    if not el["data"]:
        return None
    ec = {"L": qrcode.constants.ERROR_CORRECT_L, "M": qrcode.constants.ERROR_CORRECT_M,
          "Q": qrcode.constants.ERROR_CORRECT_Q, "H": qrcode.constants.ERROR_CORRECT_H}[el["ec"]]
    q = qrcode.QRCode(error_correction=ec, border=0, box_size=1)
    q.add_data(el["data"])
    q.make(fit=True)
    m = q.get_matrix()
    n = len(m)
    scale = max(1, min(bw, bh) // n)
    img = Image.new("L", (n, n), 0)
    img.putdata([255 if c else 0 for row in m for c in row])
    return img.resize((n * scale, n * scale), Image.NEAREST)


def _render_barcode(el: dict, bw: int, bh: int, dpi: int) -> Image.Image | None:
    from barcode import Code128
    if not el["data"]:
        return None
    try:
        modules = Code128(el["data"]).build()[0]
    except Exception:
        return None
    quiet = 10
    total = len(modules) + 2 * quiet
    mw = max(1, bw // total)
    text_h = 0
    font = None
    if el["show_text"]:
        font = get_font("DejaVu Sans", False, max(10, min(int(bh * 0.22), int(3.0 * dpi / 25.4))))
        asc, desc = font.getmetrics()
        text_h = asc + desc + 2
    bar_h = max(8, bh - text_h)
    w = total * mw
    img = Image.new("L", (w, bar_h + text_h), 0)
    dr = ImageDraw.Draw(img)
    x = quiet * mw
    for c in modules:
        if c == "1":
            dr.rectangle([x, 0, x + mw - 1, bar_h - 1], fill=255)
        x += mw
    if font:
        tw = font.getlength(el["data"])
        dr.text(((w - tw) / 2, bar_h + 1), el["data"], font=font, fill=255)
    return img


def render_design(design: dict, settings: dict, now: dt.datetime | None = None,
                  code: str | None = None) -> Image.Image:
    """Return an L image (white background, black ink) in design orientation."""
    design = clean_design(design)
    dpi = settings["dpi"]
    W, H = canvas_dots(settings, design["rotation"])
    canvas = Image.new("L", (W, H), 255)
    for el in design["elements"]:
        bx, by = mm2d(el["x"], dpi), mm2d(el["y"], dpi)
        bw, bh = max(1, mm2d(el["w"], dpi)), max(1, mm2d(el["h"], dpi))
        if el["type"] == "text":
            mask = _render_text(el, bw, bh, dpi, now, code)
            ha, va = el["align"], el["valign"]
        elif el["type"] == "qr":
            el = {**el, "data": fill_placeholders(el["data"], now, code)}
            mask, ha, va = _render_qr(el, bw, bh), "center", "middle"
        else:
            el = {**el, "data": fill_placeholders(el["data"], now, code)}
            mask, ha, va = _render_barcode(el, bw, bh, dpi), "center", "middle"
        if mask is None:
            continue
        ox = 0 if ha == "left" else (bw - mask.width if ha == "right" else (bw - mask.width) // 2)
        oy = 0 if va == "top" else (bh - mask.height if va == "bottom" else (bh - mask.height) // 2)
        box = Image.new("L", (bw, bh), 0)
        box.paste(mask, (ox, oy))
        canvas.paste(0, (bx, by), box)  # paste black ink through the mask, clipped to the box
    if design["border"]:
        t = max(1, mm2d(design["border_mm"], dpi))
        ImageDraw.Draw(canvas).rectangle([0, 0, W - 1, H - 1], outline=0, width=t)
    if design["inverse"]:
        canvas = ImageOps.invert(canvas)
    return canvas


def to_mono(img: Image.Image) -> Image.Image:
    return img.point([0 if v < 128 else 255 for v in range(256)], "1") if img.mode != "1" else img


def to_print_orientation(img: Image.Image, rotation: int) -> Image.Image:
    if rotation == 90:
        return img.transpose(Image.ROTATE_270)  # clockwise
    if rotation == 180:
        return img.transpose(Image.ROTATE_180)
    if rotation == 270:
        return img.transpose(Image.ROTATE_90)
    return img


def render_for_print(design: dict, settings: dict, now=None, code: str | None = None) -> Image.Image:
    d = clean_design(design)
    return to_mono(to_print_orientation(render_design(d, settings, now, code), d["rotation"]))


def test_image(settings: dict) -> Image.Image:
    """Alignment label: nested boxes 1 mm apart (thick = 5 mm in), centre cross, mm rulers."""
    dpi = settings["dpi"]
    W, H = canvas_dots(settings, 0)
    img = Image.new("L", (W, H), 255)
    dr = ImageDraw.Draw(img)
    for i in range(6):
        o = mm2d(i, dpi)
        dr.rectangle([o, o, W - 1 - o, H - 1 - o], outline=0, width=4 if i == 5 else 2)
    small = get_font("DejaVu Sans", False, 14)
    for i in range(6, int(settings["label_w_mm"]) - 5):
        x = mm2d(i, dpi)
        L = 26 if i % 10 == 0 else (18 if i % 5 == 0 else 10)
        top = mm2d(6, dpi)
        dr.rectangle([x, top, x + 1, top + L], fill=0)
        if i % 10 == 0:
            dr.text((x + 3, top + 12), str(i), font=small, fill=0)
    for j in range(6, int(settings["label_h_mm"]) - 5):
        y = mm2d(j, dpi)
        L = 26 if j % 10 == 0 else (18 if j % 5 == 0 else 10)
        left = mm2d(6, dpi)
        dr.rectangle([left, y, left + L, y + 1], fill=0)
        if j % 10 == 0:
            dr.text((left + 30, y - 7), str(j), font=small, fill=0)
    cx, cy = W // 2, H // 2
    dr.rectangle([cx - 40, cy - 1, cx + 40, cy + 1], fill=0)
    dr.rectangle([cx - 1, cy - 40, cx + 1, cy + 40], fill=0)
    info = get_font("DejaVu Sans", True, 18)
    txt = (f"{settings['label_w_mm']:g}x{settings['label_h_mm']:g}mm  "
           f"X{settings['x_offset_mm']:+g} Y{settings['y_offset_mm']:+g}")
    tw = info.getlength(txt)
    dr.text(((W - tw) / 2, cy + 48), txt, font=info, fill=0)
    return to_mono(img)


# ---------------------------------------------------------------- TSPL

def build_tspl(img: Image.Image, settings: dict) -> bytes:
    """img: 1-bit image in print orientation, label-sized. Returns a single-label TSPL job.

    This printer honours only one PRINT per job (PRINT n / PRINT n,m give one label), so
    copies resend this job, one at a time, each confirmed before the next (see _print_copies).
    """
    dpi = settings["dpi"]
    xo, yo = settings["x_offset_mm"], settings["y_offset_mm"]
    # This printer centres the image under the head using the SIZE width, so an X offset is
    # applied by widening SIZE symmetrically and placing the bitmap inside it.
    size_w = settings["label_w_mm"] + 2 * abs(xo)
    x_pos = mm2d(abs(xo) + xo, dpi)
    img = to_mono(img)
    if yo < 0:  # SHIFT is ignored by this printer; a negative Y offset crops the top.
        img = img.crop((0, mm2d(-yo, dpi), img.width, img.height))
        y_pos = 0
    else:
        y_pos = mm2d(yo, dpi)
    wpad = (img.width + 7) // 8 * 8
    if wpad != img.width:
        padded = Image.new("1", (wpad, img.height), 1)
        padded.paste(img, (0, 0))
        img = padded
    # PIL '1' packs white as bit 1, black as bit 0 -- exactly this printer's BITMAP polarity.
    data = img.tobytes()
    head = (
        f"SIZE {size_w:.2f} mm,{settings['label_h_mm']:.2f} mm\r\n"
        f"GAP {settings['gap_mm']:.2f} mm,{settings['gap_offset_mm']:.2f} mm\r\n"
        f"DIRECTION {settings['direction']}\r\n"
        f"REFERENCE 0,0\r\n"
        f"DENSITY {settings['density']}\r\n"
        f"SPEED {settings['speed']}\r\n"
        f"CLS\r\n"
        f"BITMAP {x_pos},{y_pos},{wpad // 8},{img.height},0,"
    ).encode()
    return head + data + b"\r\nPRINT 1\r\n"


def calibrate_tspl(settings: dict) -> bytes:
    return (f"SIZE {settings['label_w_mm']:.2f} mm,{settings['label_h_mm']:.2f} mm\r\n"
            f"GAP {settings['gap_mm']:.2f} mm,{settings['gap_offset_mm']:.2f} mm\r\n"
            f"GAPDETECT\r\n").encode()


def feed_tspl(settings: dict) -> bytes:
    return (f"SIZE {settings['label_w_mm']:.2f} mm,{settings['label_h_mm']:.2f} mm\r\n"
            f"GAP {settings['gap_mm']:.2f} mm,{settings['gap_offset_mm']:.2f} mm\r\n"
            f"FORMFEED\r\n").encode()


def png_bytes(img: Image.Image, scale: float = 1.0) -> bytes:
    if img.mode == "1":
        img = img.convert("L")
    if scale != 1.0:
        img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
