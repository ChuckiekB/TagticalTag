"""
Platform admin blueprint (Tagtical staff only).

Every route here is gated by @super_admin_required. These are cross-tenant
operations: create/list tenants, inspect a tenant, list all users, and
suspend/reactivate a tenant. Regular tenant users can NEVER reach these.
"""
from datetime import datetime

from flask import (
    Blueprint, render_template, redirect, url_for, request, flash, abort,
    current_app
)
from flask_login import login_required
from sqlalchemy import func
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..models import (
    Tenant, User, Membership, Role, Subscription, Tag, TapEvent,
    TENANT_PLANS, ROLE_TENANT_ADMIN,
)
from ..utils.security import (
    super_admin_required, unique_slug, write_audit, hash_ip,
)

admin_bp = Blueprint("admin", __name__, template_folder="../templates/admin")


@admin_bp.route("/")
@login_required
@super_admin_required
def dashboard():
    tenant_count = db.session.query(func.count(Tenant.id)).scalar() or 0
    active_tenants = (db.session.query(func.count(Tenant.id))
                      .filter(Tenant.status == "active",
                              Tenant.is_platform.is_(False)).scalar() or 0)
    user_count = db.session.query(func.count(User.id)).scalar() or 0
    tap_count = db.session.query(func.count(TapEvent.id)).scalar() or 0

    # Per-tenant rollup for the table.
    #
    # NOTE: we must NOT outerjoin Tag AND TapEvent to Tenant in one query --
    # that produces a cartesian product (each tap row multiplied by the
    # number of tags), inflating the tap count. Instead we aggregate tags and
    # taps in independent grouped subqueries and stitch them together. This is
    # both correct and a single round-trip per metric (no N+1).
    tag_counts = dict(
        db.session.query(Tag.tenant_id, func.count(Tag.id))
        .group_by(Tag.tenant_id).all())
    tap_counts = dict(
        db.session.query(TapEvent.tenant_id, func.count(TapEvent.id))
        .group_by(TapEvent.tenant_id).all())

    tenant_rows = (db.session.query(Tenant)
                   .filter(Tenant.is_platform.is_(False))
                   .order_by(Tenant.created_at.desc()).all())
    tenants = [{"tenant": t,
                "tags": tag_counts.get(t.id, 0),
                "taps": tap_counts.get(t.id, 0)}
               for t in tenant_rows]

    return render_template("admin/dashboard.html",
                           tenant_count=tenant_count,
                           active_tenants=active_tenants,
                           user_count=user_count,
                           tap_count=tap_count,
                           tenants=tenants)


@admin_bp.route("/tenants/new", methods=["GET", "POST"])
@login_required
@super_admin_required
def create_tenant():
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        plan = request.form.get("plan") or "trial"
        admin_email = (request.form.get("admin_email") or "").strip().lower()
        admin_name = (request.form.get("admin_name") or "").strip()
        admin_password = request.form.get("admin_password") or ""

        if not name or plan not in TENANT_PLANS:
            flash("Name and a valid plan are required.", "danger")
            return render_template("admin/tenant_form.html", plans=TENANT_PLANS)

        # 1) Tenant
        slug = unique_slug(name, lambda s: db.session.query(Tenant.id)
                           .filter_by(slug=s).first() is not None)
        tenant = Tenant(name=name, slug=slug, plan=plan, status="active")
        db.session.add(tenant)
        db.session.flush()  # get tenant.id

        # 2) Billing placeholder
        # STRIPE BILLING: create a Stripe customer here and store the id.
        db.session.add(Subscription(tenant_id=tenant.id, plan_key=plan,
                                    status="trialing"))

        # 3) First tenant admin (optional but usual).
        if admin_email and admin_password:
            existing = db.session.query(User).filter_by(email=admin_email).first()
            if existing:
                flash("A user with that email already exists.", "danger")
                db.session.rollback()
                return render_template("admin/tenant_form.html", plans=TENANT_PLANS)
            user = User(email=admin_email,
                        name=admin_name or admin_email.split("@")[0])
            user.set_password(admin_password)
            db.session.add(user)
            db.session.flush()
            role = db.session.query(Role).filter_by(key=ROLE_TENANT_ADMIN).first()
            db.session.add(Membership(user_id=user.id, tenant_id=tenant.id,
                                      role_id=role.id, status="active"))

        db.session.commit()
        write_audit("tenant.create", entity_type="tenant", entity_id=tenant.id,
                    tenant_id=tenant.id, details={"plan": plan},
                    ip_hash=hash_ip(request.remote_addr,
                                    current_app.config["IP_HASH_SALT"]))
        flash(f"Tenant “{name}” created.", "success")
        return redirect(url_for("admin.tenant_detail", tenant_id=tenant.id))

    return render_template("admin/tenant_form.html", plans=TENANT_PLANS)


@admin_bp.route("/tenants/<tenant_id>")
@login_required
@super_admin_required
def tenant_detail(tenant_id):
    tenant = db.session.get(Tenant, tenant_id)
    if not tenant:
        abort(404)

    members = (db.session.query(User, Role, Membership)
               .join(Membership, Membership.user_id == User.id)
               .join(Role, Role.id == Membership.role_id)
               .filter(Membership.tenant_id == tenant_id).all())

    tag_count = (db.session.query(func.count(Tag.id))
                 .filter(Tag.tenant_id == tenant_id).scalar() or 0)
    tap_count = (db.session.query(func.count(TapEvent.id))
                 .filter(TapEvent.tenant_id == tenant_id).scalar() or 0)

    return render_template("admin/tenant_detail.html", tenant=tenant,
                           members=members, tag_count=tag_count,
                           tap_count=tap_count)


@admin_bp.route("/tenants/<tenant_id>/set-status", methods=["POST"])
@login_required
@super_admin_required
def set_tenant_status(tenant_id):
    """Suspend (deactivate) or reactivate a tenant."""
    tenant = db.session.get(Tenant, tenant_id)
    if not tenant:
        abort(404)
    if tenant.is_platform:
        flash("You can't change the platform tenant's status.", "warning")
        return redirect(url_for("admin.tenant_detail", tenant_id=tenant_id))

    new_status = request.form.get("status")
    if new_status not in ("active", "suspended", "archived"):
        abort(400)

    tenant.status = new_status
    if new_status == "archived":
        tenant.archived_at = datetime.utcnow()
    db.session.commit()
    write_audit(f"tenant.{new_status}", entity_type="tenant",
                entity_id=tenant.id, tenant_id=tenant.id,
                ip_hash=hash_ip(request.remote_addr,
                                current_app.config["IP_HASH_SALT"]))
    flash(f"Tenant status set to “{new_status}”. "
          "Suspended tenants stop resolving dynamic redirects "
          "(a natural retention lever).", "info")
    return redirect(url_for("admin.tenant_detail", tenant_id=tenant_id))


@admin_bp.route("/users")
@login_required
@super_admin_required
def users():
    """List every user across all tenants, with their memberships."""
    # Eager-load memberships -> tenant/role so the template loop does NOT
    # trigger an N+1 (one query per user per relationship).
    all_users = (db.session.query(User)
                 .options(selectinload(User.memberships)
                          .selectinload(Membership.tenant),
                          selectinload(User.memberships)
                          .selectinload(Membership.role))
                 .order_by(User.created_at.desc()).all())
    data = []
    for u in all_users:
        memberships = [{"tenant": m.tenant.name, "role": m.role.label,
                        "status": m.status} for m in u.memberships]
        data.append({"user": u, "memberships": memberships})
    return render_template("admin/users.html", users=data)
