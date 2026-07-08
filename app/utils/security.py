"""
Security helpers: RBAC decorators, tenant isolation, IP hashing, slugs.

Tenant isolation is the single most important invariant in a multi-tenant
SaaS. The rule enforced here:

    * Platform super admins may act across all tenants.
    * Everyone else is LOCKED to the tenant on their active session. The
      server derives the effective tenant_id from the logged-in user's
      membership — it NEVER trusts a tenant_id supplied by the client.

Every client-facing query in this app funnels through effective_tenant_id().
"""
import hashlib
import re
import secrets
from datetime import date
from functools import wraps

from flask import session, abort, g
from flask_login import current_user

from ..extensions import db
from ..models import (
    AuditLog,
    ROLE_PLATFORM_SUPER_ADMIN, ROLE_TENANT_ADMIN,
    ROLE_TENANT_STAFF, ROLE_READ_ONLY_ANALYST,
)

# Session key that stores which tenant the user is currently operating in.
ACTIVE_TENANT_KEY = "active_tenant_id"

# Role rank: higher number = more privilege. Used for "at least" checks.
ROLE_RANK = {
    ROLE_READ_ONLY_ANALYST: 1,
    ROLE_TENANT_STAFF: 2,
    ROLE_TENANT_ADMIN: 3,
    ROLE_PLATFORM_SUPER_ADMIN: 4,
}


# --------------------------------------------------------------------------- #
# IP hashing (privacy) and slug generation
# --------------------------------------------------------------------------- #
def hash_ip(ip: str, salt: str) -> str:
    """
    Salted SHA-256 of an IP. We store ONLY this hash, never the raw address,
    so we can count/deduplicate without holding PII.
    """
    if not ip:
        ip = "unknown"
    return hashlib.sha256(f"{salt}:{ip}".encode("utf-8")).hexdigest()


def daily_visitor_hash(ip: str, user_agent: str, salt: str) -> str:
    """
    Privacy-safe unique-visitor estimate. Rotates DAILY so the same person on
    the same device hashes to one value per day and cannot be tracked across
    days. Shared IPs (offices, mobile carriers) will UNDERCOUNT — this is an
    estimate, presented as such in the UI.
    """
    today = date.today().isoformat()
    material = f"{salt}:{today}:{ip}:{user_agent}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def slugify(text: str) -> str:
    text = (text or "").lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-") or "tag"


def unique_slug(base_name: str, exists_fn) -> str:
    """
    Build a globally-unique slug: slugify(name) + short random hex suffix.
    `exists_fn(slug) -> bool` checks the DB; we retry until unique.
    """
    base = slugify(base_name)
    for _ in range(20):
        candidate = f"{base}-{secrets.token_hex(3)}"
        if not exists_fn(candidate):
            return candidate
    # Extremely unlikely fallback.
    return f"{base}-{secrets.token_hex(6)}"


# --------------------------------------------------------------------------- #
# Tenant isolation
# --------------------------------------------------------------------------- #
def set_active_tenant(tenant_id: str):
    session[ACTIVE_TENANT_KEY] = tenant_id


def _first_active_membership(user):
    for m in user.memberships:
        if m.status == "active":
            return m
    return None


def effective_tenant_id():
    """
    The tenant the current user is allowed to operate in RIGHT NOW.

    * Platform admins: whatever tenant they've selected in the session
      (super admins can impersonate/inspect any tenant), else None.
    * Regular users: derived strictly from their active membership. Any
      tenant_id the client tries to pass is ignored.
    """
    if not current_user.is_authenticated:
        return None

    if current_user.is_platform_admin:
        return session.get(ACTIVE_TENANT_KEY)  # may be None (platform view)

    # Regular user: prefer the session value ONLY if it matches a real
    # active membership; otherwise fall back to their first membership.
    chosen = session.get(ACTIVE_TENANT_KEY)
    membership = None
    if chosen:
        membership = current_user.membership_for(chosen)
    if membership is None:
        membership = _first_active_membership(current_user)
        if membership:
            session[ACTIVE_TENANT_KEY] = membership.tenant_id
    return membership.tenant_id if membership else None


def current_role_key():
    """Role of the current user within the effective tenant."""
    if not current_user.is_authenticated:
        return None
    if current_user.is_platform_admin:
        return ROLE_PLATFORM_SUPER_ADMIN
    tid = effective_tenant_id()
    if not tid:
        return None
    m = current_user.membership_for(tid)
    return m.role_key if m else None


# --------------------------------------------------------------------------- #
# RBAC decorators
# --------------------------------------------------------------------------- #
def super_admin_required(fn):
    """Only platform super admins (Tagtical staff) may access."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401)
        if not current_user.is_platform_admin:
            abort(403)
        return fn(*args, **kwargs)
    return wrapper


def role_required(*allowed_role_keys):
    """
    Require the user's role in the effective tenant to be one of the allowed
    keys. Platform admins always pass. Also stashes the resolved tenant_id on
    `g` so views don't recompute it.
    """
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                abort(401)
            if current_user.is_platform_admin:
                g.tenant_id = effective_tenant_id()
                return fn(*args, **kwargs)

            tid = effective_tenant_id()
            if not tid:
                abort(403)
            role_key = current_role_key()
            if role_key not in allowed_role_keys:
                abort(403)
            g.tenant_id = tid
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def min_role_required(min_role_key):
    """Require at least the rank of `min_role_key` (see ROLE_RANK)."""
    threshold = ROLE_RANK[min_role_key]

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                abort(401)
            if current_user.is_platform_admin:
                g.tenant_id = effective_tenant_id()
                return fn(*args, **kwargs)
            tid = effective_tenant_id()
            if not tid:
                abort(403)
            rank = ROLE_RANK.get(current_role_key(), 0)
            if rank < threshold:
                abort(403)
            g.tenant_id = tid
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# --------------------------------------------------------------------------- #
# Audit trail helper
# --------------------------------------------------------------------------- #
def write_audit(action, entity_type=None, entity_id=None, tenant_id=None,
                details=None, ip_hash=None):
    """Record a privileged action. Never raises into the request path."""
    try:
        log = AuditLog(
            tenant_id=tenant_id,
            actor_user_id=(current_user.id if current_user.is_authenticated else None),
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            ip_hash=ip_hash,
            details_json=details or {},
        )
        db.session.add(log)
        db.session.commit()
    except Exception:  # pragma: no cover - audit must not break the request
        db.session.rollback()
