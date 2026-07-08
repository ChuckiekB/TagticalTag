"""
Production WSGI entry point.

Gunicorn imports the `app` object from this module. FLASK_CONFIG defaults to
"production" here (unlike run.py, which defaults to development) so you never
accidentally serve debug mode from your process manager.

    gunicorn "wsgi:app" --workers 3 --bind 0.0.0.0:$PORT

Most hosts (Render, Railway, Fly.io, a systemd unit) run exactly that command.
See DEPLOYMENT.md for the full, copy-pasteable setup for each option.
"""
import os

from app import create_app

app = create_app(os.environ.get("FLASK_CONFIG", "production"))
