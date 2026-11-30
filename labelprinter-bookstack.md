Self-hosted web app for designing text labels in the browser and printing them on the QIRUI QR-486BT USB thermal printer. LAN-only, no authentication.

- **URL:** http://printer.axiom
- **Runs on:** docker-host (VM104, 192.168.68.70), container `labelprinter`
- **Printer is plugged into:** Axiom (Proxmox host, 192.168.68.69), passed through to VM104 by USB ID
- **Deployed:** 29 Nov 2026 (updated 30 Nov 2026: placeholders in QR codes/barcodes, `{rand}`)

## Printer facts (confirmed by test prints)

| Item | Value |
|---|---|
| Model | QIRUI QR-486BT (maker Shanghai Wanchen), 4" direct thermal, 203 dpi |
| USB ID | `09c5:0588` (lsusb: "Memory Corp. Printer", manufacturer string "Wan Chen LabelPrinter", serial N2052301002) |
| USB interface | Printer class 7/1, bidirectional; bulk OUT `0x02`, bulk IN `0x81` |
| IEEE-1284 ID | `MFG:WanChen;CMD:XPP,XL;MDL:QR-486BT;CLS:PRINTER;` |
| Language | **TSPL** (SIZE, GAP, DIRECTION, DENSITY, SPEED, CLS, BOX, BAR, TEXT, BITMAP, PRINT, GAPDETECT, FORMFEED all work) |
| Status query | `<ESC>!?` returns one status byte (`0x00` ready, `0x20` printing). Gives no answer while busy. The `~!T` / `~!I` / `~!F` / `~!@` info queries are ignored. |
| BITMAP polarity | bit **0 = black**, 1 = white |
| Media | Sold as 60 × 40 mm, measured ≈ 59 × 39 mm, 2 mm gap, gap sensor works (`GAPDETECT`) |
| Horizontal placement | The printer **centres the image under the head using the SIZE width**. There is no 22 mm left-edge offset. |

### Printer quirks (important)

- **Only one `PRINT` per job is honoured.** `PRINT n` and `PRINT n,m` give a single label, and the extra copies come out unpredictably later. The app makes copies by sending a complete single-label job (ending `PRINT 1`) once per copy. It waits for the status byte to go `0x20` (printing) and back to `0x00` before sending the next, so it always knows exactly how many labels have printed. That takes about 1 s per label (7 labels in about 7 s in testing).
- **Power-cut recovery needs gap detection.** After a power cut mid-label, the printer has lost the paper position. `FORMFEED` only feeds one label length from wherever the paper is, so the app re-runs `GAPDETECT` before resuming.
- **`SHIFT` and `OFFSET` are ignored**, and `GAP x,offset` doesn't move the image up. Anything below about 37 mm on the physical 39 mm label is unreliable (the position drifts by about 0.5 mm after a recalibration). The usable area is therefore set to **59 × 37 mm**.
- **X offset** is applied by widening `SIZE` symmetrically: with X = −0.75 mm, `SIZE` is 60.5 mm and the bitmap sits at x = 0.

### Confirmed default settings (stored in the app, editable on its Settings page)

| Setting | Value |
|---|---|
| Label (usable area) | 59 × 37 mm = 472 × 296 dots |
| Gap | 2 mm, offset 0 |
| DPI | 203 |
| Density / speed / direction | 8 / 4 / 1 |
| X offset | −0.75 mm (moves the image left; sent as SIZE 60.5 mm) |
| Y offset | 0 mm (positive moves down; negative crops the top) |

## USB passthrough (Axiom → VM104)

Added on Axiom with:

```bash
qm set 104 -usb0 host=09c5:0588
```

VM104 config line: `usb0: host=09c5:0588`.

- QEMU re-attaches the printer automatically every time it's powered on. This was tested by power-cycling it: it disappeared from and reappeared in `lsusb` on docker-host with no VM action.
- It was hot-added (VM104 uses the default hotplug setting, which includes USB), so no VM restart was needed.
- `lsusb` on Axiom still lists the device while it's on, because it's physically attached there. QEMU owns it.
- No firewall changes were needed.

## How the container reaches a printer that comes and goes

- It doesn't map a fixed device node. The whole `/dev/bus/usb` tree is bind-mounted **read-only** (device nodes can still be opened read-write), with the cgroup rule `c 189:* rwm` (USB device nodes).
- The app finds the printer **in sysfs by VID:PID on every poll and every job**, then opens `/dev/bus/usb/BBB/DDD` directly through Linux **usbfs ioctls**. It doesn't use libusb, whose device list goes stale in a container because hotplug events don't reach it.
- For each job or status query it detaches the kernel `usblp` driver (`USBDEVFS_DISCONNECT_CLAIM`), claims interface 0, and releases it afterwards. As a result, `/dev/usb/lp0` on docker-host disappears once the app has used the printer. That's expected.
- docker-host's udev rules give the printer's node `root:lp 0664`, so the container runs **as non-root (UID 10002) with supplementary group `lp` (gid 7)**.
- It runs with `cap_drop: ALL`, a read-only root filesystem and `no-new-privileges`. There's no `privileged` mode.

## Files and locations (docker-host)

| Path | What |
|---|---|
| `/opt/docker/labelprinter/Dockerfile` | Image build: `python:3.13-slim-trixie` plus Debian font packages |
| `/opt/docker/labelprinter/requirements.txt` | fastapi 0.115.12, uvicorn 0.34.0, pillow 11.1.0, qrcode 8.0, python-barcode 0.15.1 |
| `/opt/docker/labelprinter/app/` | `main.py` (API), `printer.py` (monitor + queue worker), `usbprinter.py` (usbfs), `render.py` (rendering + TSPL), `db.py` (SQLite), `static/` (UI) |
| `/opt/docker/labelprinter/data/labelprinter.db` | SQLite (WAL): settings, templates, job queue and the last 50 history entries with thumbnails |
| `/opt/docker/docker-compose.yml` | Service `labelprinter` added before `# END SERVICES`. Backup: `docker-compose.yml.bak` |
| `/opt/docker/caddy/Caddyfile` | `http://printer.axiom` block added at the end. Backup: `caddy/Caddyfile.bak3` |

Source copy (Mac): `Nextcloud/Benjamin/Claude Code/printer/labelprinter/`.

### Compose service

```yaml
  labelprinter:
    build: ./labelprinter
    image: labelprinter:latest
    container_name: labelprinter
    restart: unless-stopped
    environment:
      - TZ=Australia/Melbourne
    volumes:
      - /opt/docker/labelprinter/data:/data
      # Printer is switched on/off often: bind the whole usbfs tree, not one device node.
      - /dev/bus/usb:/dev/bus/usb:ro
    device_cgroup_rules:
      - "c 189:* rwm"   # USB device nodes (usbfs)
    group_add:
      - "7"             # lp: owns the printer node via host udev rules
    read_only: true
    tmpfs:
      - /tmp:size=32m,mode=1777
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    mem_limit: 256m
    pids_limit: 100
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
```

- No ports are published: Caddy reaches it as `labelprinter:8000` on `docker_default`.
- No What's Up Docker labels, because the image is built locally.
- The healthcheck (in the Dockerfile) only checks `GET /healthz`, so the container reports **healthy with the printer off**.

### Caddy block

```
http://printer.axiom {
	reverse_proxy labelprinter:8000
}
```

## Features

- **Designer:**
  - Multiple text blocks, each with font, size, bold, horizontal and vertical alignment, auto-fit (shrink to fit), wrap and line spacing.
  - QR code and Code128 barcode elements.
  - Label-level rotation (0/90/180/270), inverse and border.
  - Drag and resize boxes on the preview (works with touch on a tablet).
- **Placeholders:** `{date}` (dd/mm/yyyy), `{time}`, `{datetime}`, `{day}`, `{month}`, `{year}`, or a custom format such as `{date:%d %b %Y}`. They're filled in when the label prints, in text, QR codes and barcodes alike.
- **`{rand}`:** a 6-character code (e.g. `JR6H8R`) that is different on every label, including each copy. It comes from a counter stored in the database (`rand_counter` in the settings table) that only goes up, scrambled so it looks random, so codes never repeat (for about a billion labels; after that they would wrap round, without crashing). All `{rand}`s on one label show the same code. The preview and history thumbnails show the next code without using it up; a label cut off by a power cut uses up its code and the reprint gets a new one.
- **Fonts bundled:** Inter, Roboto, Roboto Condensed, Bebas Neue, League Spartan, JetBrains Mono, DejaVu Sans, DejaVu Serif.
- **Rendering:** server-side with Pillow, to a 1-bit bitmap at the exact label size in dots, sent as TSPL `BITMAP`. The preview PNG comes from the same code, so it matches the print.
- **Templates:** save, load, rename and delete.
- **History:** the last 50 jobs, with thumbnail, time, copies and status, plus a reprint button.
- **Printer status:**
  - USB presence is polled every 2 s and shown as Online/Offline in the header.
  - `<ESC>!?` flags (head open, out of paper, etc.) are shown when the printer reports them.
  - Jobs wait while the printer reports a blocking state.
- **When the printer is off:**
  - The Print button says **"Printer off"**, and **"Queue – print when printer comes on"** queues the job instead.
  - Queued jobs print automatically when the printer is detected, within about 2 s of switching it on.
  - Queued jobs can be cancelled.
- **Switched off mid-job:**
  - The job goes **back into the queue** with a note such as `Interrupted after 3 of 10 labels … The remaining 7 will print when the printer is back on`. It's still visible and can be cancelled.
  - When the printer comes back, the app re-runs gap detection (one or two blank labels), then prints only the missing labels. The half-printed label is reprinted.
  - The finished job is marked done with "Resumed after an interruption mid-job". This was tested on 29 Nov 2026: 10 of 10 good labels.
- **Failures:**
  - A printer that stays connected but stops responding fails the job with a reason, after a 5 s USB timeout per transfer or 15 s per label.
  - Blocking status flags (head open, out of paper) also fail the job with a reason.
  - A job that was printing when the app itself restarted (e.g. docker-host rebooted) goes back into the queue and resumes like after a power cut: gap detection, then only the missing labels.
- **Settings page:** label size, gap, DPI, density, speed, direction, X/Y offset, USB IDs. Buttons: **Print test label** (nested boxes 1 mm apart, the thick one 5 mm in, a centre cross and mm rulers), **Feed one label** and **Calibrate gap sensor**.

## Operations

### Rebuild or update after editing code

```bash
cd /opt/docker && docker compose build labelprinter && docker compose up -d --no-deps labelprinter
```

To pick up newer base-image and font packages:

```bash
cd /opt/docker && docker compose build --pull --no-cache labelprinter && docker compose up -d --no-deps labelprinter
```

### Tests

`labelprinter/tests/test_printing.py` checks copies, power-cut resume, app-restart resume and `{rand}` with a fake USB printer. Run it on the Mac (needs requirements.txt installed):

```bash
python -m unittest discover -s tests
```

### Logs and status

```bash
docker logs -f labelprinter
```

```bash
curl -s http://printer.axiom/api/status
```

### Fine-tuning alignment

1. On the Settings page, click **Print test label**.
2. On each side, count the thin lines outside the thick box. All 5 means nothing is cut off; each missing line is 1 mm clipped.
3. Adjust the X offset (negative = left) or the label height, then print the test label again.

### Backup

Back up `/opt/docker/labelprinter/data/`. The database is SQLite in WAL mode, so either stop the container first or use:

```bash
sqlite3 labelprinter.db ".backup copy.db"
```

### Rollback of the infrastructure changes

1. Restore `docker-compose.yml.bak` and `caddy/Caddyfile.bak3`.
2. Run:
   ```bash
   docker compose up -d --remove-orphans
   ```
3. Run:
   ```bash
   docker compose up -d --force-recreate caddy
   ```
4. Remove the USB passthrough on Axiom:
   ```bash
   qm set 104 -delete usb0
   ```

### Maintenance account

The `claude` user on docker-host was created for this build. It's in the `docker` group, and has an ACL `rwx` on `/opt/docker`. Disable it when it's not needed:

```bash
sudo chage -E 0 claude
```

Enable it again with:

```bash
sudo chage -E -1 claude
```

The files in `/opt/docker/labelprinter` (except `data/`) are owned by `claude`. To take them over:

```bash
sudo chown -R benjamin:benjamin /opt/docker/labelprinter/{Dockerfile,requirements.txt,.dockerignore,app}
```

## Known limitations

- **The bottom ~2 mm of the physical label isn't used.** The usable area is 59 × 37 mm, because this printer ignores SHIFT/OFFSET and its vertical position varies by about 0.5 mm after a recalibration.
- **Recovery uses a label or two.** Resuming after a mid-job power cut spends one or two blank labels on gap detection.
- **Confirmation relies on the status byte.** Each label is confirmed by its status going `0x20` (printing) and back to `0x00`. If a future firmware stops reporting `0x20`, labels are assumed done after 3 s idle, or after 8 unanswered queries.
- **The status flags themselves haven't been tested** (paper-out and head-open weren't tried). Online/Offline from USB presence is the reliable signal.
- **One app process.** The queue and monitor run inside a single uvicorn worker; don't scale it to several workers.
- **No authentication.** It's LAN-only via Caddy and has no published ports.
- **The app owns the printer.** Its 2-second status poll detaches `usblp`, so `/dev/usb/lp0` on docker-host only exists for a moment after each power-on. Other tools that print through `lp0` would conflict with the app.
- **Existing Caddy warning:** Caddy warns that the Caddyfile is not `caddy fmt` formatted (line 46, the portainer block). This was already the case before this change.
