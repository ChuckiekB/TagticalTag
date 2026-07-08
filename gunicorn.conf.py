"""
Gunicorn configuration.

Sensible, low-maintenance defaults for a small SaaS on a single instance.
Used by the Procfile (`gunicorn "wsgi:app" --config gunicorn.conf.py`) and by
any host that runs bare gunicorn. Everything here can be overridden with the
matching GUNICORN_* / WEB_* env vars if you ever need to.
"""
import multiprocessing
import os

# Bind to the port the host injects (Render/Railway/Fly set $PORT). 8000 locally.
bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"

# Workers: (2 x CPU) + 1 is the classic starting point. Most small hosts give
# you 1 shared vCPU, so this lands at 3. Override with WEB_CONCURRENCY on bigger
# boxes. Each worker is a separate process holding its own DB connections.
workers = int(os.environ.get("WEB_CONCURRENCY", (multiprocessing.cpu_count() * 2) + 1))

# Threads per worker: cheap concurrency for an I/O-bound app (DB + redirects).
threads = int(os.environ.get("GUNICORN_THREADS", 2))

# Recycle workers periodically to shrug off any slow memory growth.
max_requests = 1000
max_requests_jitter = 100

# Give slow requests room but don't hang forever.
timeout = 30
graceful_timeout = 30
keepalive = 5

# Log to stdout/stderr so the platform captures it (no log files to rotate).
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOGLEVEL", "info")
