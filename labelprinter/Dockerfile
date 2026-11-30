# Label printer web UI: FastAPI + Pillow, talks TSPL to a USB thermal printer via usbfs.
FROM python:3.13-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data \
    TZ=Australia/Melbourne

# Bundled fonts (all SIL OFL / free licences) + tzdata for {date}/{time} placeholders.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      tzdata fonts-inter fonts-roboto-unhinted fonts-bebas-neue fonts-league-spartan \
      fonts-jetbrains-mono fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# Unprivileged user. USB access comes from supplementary group "lp" (gid 7 on the host),
# which owns the printer's /dev/bus/usb node via the host's udev rules.
RUN groupadd --system --gid 10002 labels \
 && useradd --system --uid 10002 --gid labels --no-create-home --shell /usr/sbin/nologin labels \
 && mkdir -p /data && chown labels:labels /data

COPY app ./app

USER labels
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]

# One worker on purpose: the printer monitor and job queue live inside the app process.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--no-server-header"]
