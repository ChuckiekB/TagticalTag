"""
Application factory.

Wires up config, extensions, blueprints, CLI commands, and a few Jinja
globals. Import-time side effects are avoided so the app is test-friendly.
"""
import os
from datetime import datetime

from flask import Flask, redirect, url_for, render_template
from flask_login import current_user

from .config import config_by_name
from .extensions import db, migrate, login_manager


def create_app(config_name=None):
    config_name = config_name or os.environ.get("FLASK_CONFIG", "default")

    app = Flask(__name__)
    # Instantiate the selected config so ProductionConfig runs its SECRET_KEY
    # guard. from_object() reads uppercase attrs from the instance the same way
    # it would from the class.
    app.config.from_object(config_by_name[config_name]())

    # --- run behind a reverse proxy (Render/Railway/Fly/nginx) ---
    # Hosting platforms terminate TLS and forward the request over plain HTTP
    # with X-Forwarded-* headers. ProxyFix teaches Flask to trust one proxy hop
    # so url_for(..., _external=True) produces https:// links and
    # request.remote_addr reflects the real client (used for IP hashing).
    if app.config.get("TRUST_PROXY"):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    # --- serve static files without a separate web server (WhiteNoise) ---
    # Optional and low-maintenance: if WhiteNoise is installed it will serve
    # everything under app/static/ with far-future cache headers, so you don't
    # need nginx/CDN config. The app has no local static assets today (all CSS
    # /JS come from a CDN), so this is a no-op until you add files there.
    try:
        from whitenoise import WhiteNoise
        app.wsgi_app = WhiteNoise(
            app.wsgi_app,
            root=os.path.join(app.root_path, "static"),
            prefix="static/",
        )
    except ImportError:
        pass  # WhiteNoise is optional; skip cleanly if not installed.

    # --- extensions ---
    db.init_app(app)
    migrate.init_app(app, db)  # Alembic-ready
    login_manager.init_app(app)

    # --- blueprints ---
    from .auth.routes import auth_bp
    from .admin.routes import admin_bp
    from .client.routes import client_bp
    from .taps.routes import taps_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(client_bp, url_prefix="/app")
    app.register_blueprint(taps_bp)  # public tap routes live at the root (/t/...)

    # --- root: send users to the right place ---
    @app.route("/")
    def index():
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        if current_user.is_platform_admin:
            return redirect(url_for("admin.dashboard"))
        return redirect(url_for("client.dashboard"))

    # --- Jinja helpers available in every template ---
    @app.context_processor
    def inject_globals():
        return {"now": datetime.utcnow, "current_year": datetime.utcnow().year}

    # --- error pages ---
    @app.errorhandler(403)
    def forbidden(_e):
        return render_template("error.html", code=403,
                               message="You don't have access to that."), 403

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("error.html", code=404,
                               message="Page not found."), 404

    # --- CLI: `flask init-db` creates tables directly (no migration needed
    #     for a quick local start; use `flask db upgrade` for real migrations) ---
    @app.cli.command("init-db")
    def init_db():
        db.create_all()
        print("Database tables created.")

    return app
