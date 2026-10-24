FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# tracepath (iputils): the Ping tab's trace route; it works without root.
RUN apt-get update \
    && apt-get install -y --no-install-recommends iputils-tracepath \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini .
COPY alembic ./alembic
COPY app ./app

# /srv/orbit-packages: the software library's installers; /srv/orbit-releases: agent release bundles uploaded on the
# dashboard (named volumes; Docker copies each folder's owner into the new volume, so the backend's own user can
# write them). /srv/orbit-door-ca: the outside door's CA key (private); /srv/orbit-door-pub: its certificate, which
# Caddy reads (app/door_ca.py).
RUN useradd --system --uid 10001 --home /app orbit \
    && mkdir -p /app/data /srv/orbit-packages /srv/orbit-releases /srv/orbit-policy-key /srv/orbit-door-ca /srv/orbit-door-pub \
    && chown -R orbit:orbit /app/data /srv/orbit-packages /srv/orbit-releases /srv/orbit-policy-key /srv/orbit-door-ca /srv/orbit-door-pub \
    && chmod 0700 /srv/orbit-packages /srv/orbit-releases /srv/orbit-policy-key /srv/orbit-door-ca \
    && chmod 0755 /srv/orbit-door-pub
USER orbit

ENV ORBIT_ENV=prod \
    ORBIT_DATABASE_URL=sqlite:////app/data/orbit.db

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"

# ONE worker: the background loops, rate limiters and the live-update bus (app/live_events.py) are in-process.
# --timeout-graceful-shutdown: the dashboards' open live-update streams never end on their own, so a stop would
# otherwise wait for Docker's kill; after 5 s they are cut (the browsers reconnect) and the app shuts down cleanly.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "5"]
