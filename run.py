"""
Local entry point.

    python run.py            # dev server on http://localhost:5000

For production use a WSGI server instead, e.g.:

    gunicorn "run:app" --bind 0.0.0.0:8000 --workers 3
"""
import os
from app import create_app

app = create_app(os.environ.get("FLASK_CONFIG", "development"))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
