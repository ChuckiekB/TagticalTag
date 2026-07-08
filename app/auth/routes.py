"""
Authentication blueprint: session-based login / logout.

We use Flask-Login for session management and werkzeug for password hashing
(configured on the User model). No JWTs, no API tokens for the MVP.

# API KEYS: when you add a public API, issue per-tenant API keys (hashed) and
#   authenticate machine requests separately from this human session flow.
"""
from flask import (
    Blueprint, render_template, redirect, url_for, request, flash, session,
    current_app
)
from flask_login import login_user, logout_user, login_required, current_user

from ..extensions import db
from ..models import User
from ..utils.security import (
    set_active_tenant, _first_active_membership, write_audit, hash_ip,
    ACTIVE_TENANT_KEY,
)

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        user = db.session.query(User).filter_by(email=email).first()

        if user is None or not user.check_password(password):
            flash("Invalid email or password.", "danger")
            return render_template("auth/login.html"), 401

        if not user.is_active:
            flash("This account is disabled. Contact your administrator.", "warning")
            return render_template("auth/login.html"), 403

        login_user(user)

        # Establish the active tenant for non-platform users so tenant
        # isolation has something to key off immediately after login.
        if not user.is_platform_admin:
            m = _first_active_membership(user)
            if m is None:
                logout_user()
                flash("Your account has no active workspace. Contact support.",
                      "warning")
                return render_template("auth/login.html"), 403
            set_active_tenant(m.tenant_id)

        write_audit("user.login", entity_type="user", entity_id=user.id,
                    ip_hash=hash_ip(request.remote_addr,
                                    current_app.config["IP_HASH_SALT"]))

        flash(f"Welcome back, {user.name}.", "success")
        next_url = request.args.get("next")
        return redirect(next_url or url_for("index"))

    return render_template("auth/login.html")


@auth_bp.route("/logout")
@login_required
def logout():
    write_audit("user.logout", entity_type="user", entity_id=current_user.id)
    logout_user()
    session.pop(ACTIVE_TENANT_KEY, None)
    flash("You've been signed out.", "info")
    return redirect(url_for("auth.login"))
