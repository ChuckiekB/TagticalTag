"""
Data model for the Tagtical multi-tenant NFC analytics SaaS.

Design decisions (kept consistent across the whole codebase):

* ROW-BASED MULTI-TENANCY. Every tenant-scoped table carries a `tenant_id`.
  There is no schema-per-tenant. All scoped queries MUST filter by tenant_id,
  and non-super-admins are locked to their own tenant (see utils/security.py).

* TEXT + CHECK constraints for enum-like columns, NOT native Postgres ENUM.
  Adding a new value is a code change + data migration, not a fragile
  `ALTER TYPE`. Constants below are the single source of truth.

* CONVERSIONS ARE A SEPARATE TABLE linked to tap_events. `tap_events.conversion_flag`
  is a cached boolean rollup for fast dashboard filtering. Idempotency
  (dedup_key uniqueness) prevents double-counting.

* JSONB only for flexible/sparse fields (settings, metadata, landing_config).
  Never used for columns we GROUP BY.

* Portable types. We use generic SQLAlchemy types (String/Text/DateTime/JSON)
  so the exact same models run on Postgres (production) and SQLite (dev/smoke).
  UUID primary keys are stored as 36-char strings for cross-DB portability.

--- EXTENSION POINTS ---
# STRIPE BILLING: the Subscription model holds stripe_customer_id /
#   stripe_subscription_id placeholders. Wire real Stripe objects there.
# API KEYS: add an ApiKey model (tenant_id, key_hash, scopes, last_used_at).
# WHITE-LABEL: Tenant.brand_color / logo_url / custom domain live here.
# ADVANCED ANALYTICS: TapEvent is append-only and partition-friendly; add a
#   monthly partition strategy or a rollup table for high volume later.
"""
import uuid
from datetime import datetime

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, UniqueConstraint, Index
from werkzeug.security import generate_password_hash, check_password_hash

from .extensions import db, login_manager


# --------------------------------------------------------------------------- #
# Enum-like value constants (source of truth for the CHECK constraints below)
# --------------------------------------------------------------------------- #
TENANT_PLANS = ("trial", "solo", "business", "events", "asset", "enterprise")
TENANT_STATUSES = ("active", "suspended", "archived")

USER_STATUSES = ("active", "disabled")

ROLE_PLATFORM_SUPER_ADMIN = "platform_super_admin"
ROLE_TENANT_ADMIN = "tenant_admin"
ROLE_TENANT_STAFF = "tenant_staff"
ROLE_READ_ONLY_ANALYST = "read_only_analyst"
ROLE_KEYS = (
    ROLE_PLATFORM_SUPER_ADMIN,
    ROLE_TENANT_ADMIN,
    ROLE_TENANT_STAFF,
    ROLE_READ_ONLY_ANALYST,
)

MEMBERSHIP_STATUSES = ("active", "invited", "revoked")

SUBSCRIPTION_STATUSES = ("trialing", "active", "past_due", "canceled")
BILLING_INTERVALS = ("monthly", "annual")

CAMPAIGN_STATUSES = ("active", "paused", "archived")

DESTINATION_KINDS = ("redirect", "landing_page")
DESTINATION_STATUSES = ("active", "inactive")

TAG_TYPES = (
    "business_card", "review", "event", "asset",
    "product", "social", "landing", "lead_gen",
)
TAG_STATUSES = ("active", "inactive", "archived")

SCAN_METHODS = ("nfc", "qr")

CONVERSION_TYPES = (
    "outbound_link_click", "contact_save", "form_submit", "call_click",
    "sms_click", "email_click", "purchase_intent", "custom_conversion",
)
CONVERSION_SOURCES = ("server", "browser")


def _uuid() -> str:
    return str(uuid.uuid4())


def _check(column: str, allowed: tuple) -> CheckConstraint:
    """Build a portable CHECK (column IN (...)) constraint."""
    values = ", ".join(f"'{v}'" for v in allowed)
    return CheckConstraint(f"{column} IN ({values})", name=f"ck_{column}")


# --------------------------------------------------------------------------- #
# GLOBAL tables (not tenant-scoped): tenants, users, roles, memberships
# --------------------------------------------------------------------------- #
class Tenant(db.Model):
    __tablename__ = "tenants"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    name = db.Column(db.String(160), nullable=False)
    slug = db.Column(db.String(80), nullable=False, unique=True)

    # The platform tenant (Tagtical itself). Exactly one row should have this.
    is_platform = db.Column(db.Boolean, nullable=False, default=False)

    plan = db.Column(db.String(20), nullable=False, default="trial")
    status = db.Column(db.String(20), nullable=False, default="active")

    # WHITE-LABEL fields.
    brand_color = db.Column(db.String(9), nullable=False, default="#2563eb")
    logo_url = db.Column(db.String(500))

    settings_json = db.Column(db.JSON, nullable=False, default=dict)

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow,
                           onupdate=datetime.utcnow)
    archived_at = db.Column(db.DateTime)

    # Relationships (tenant-scoped children).
    memberships = db.relationship("Membership", back_populates="tenant",
                                  cascade="all, delete-orphan")
    subscription = db.relationship("Subscription", back_populates="tenant",
                                   uselist=False, cascade="all, delete-orphan")
    campaigns = db.relationship("Campaign", back_populates="tenant",
                                cascade="all, delete-orphan")
    destinations = db.relationship("Destination", back_populates="tenant",
                                   cascade="all, delete-orphan")
    tags = db.relationship("Tag", back_populates="tenant",
                           cascade="all, delete-orphan")

    __table_args__ = (
        _check("plan", TENANT_PLANS),
        _check("status", TENANT_STATUSES),
    )

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    def __repr__(self):
        return f"<Tenant {self.slug} ({self.plan})>"


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    # CITEXT in Postgres; here we normalize to lowercase in code for portability.
    email = db.Column(db.String(255), nullable=False, unique=True)
    password_hash = db.Column(db.String(255), nullable=False)
    name = db.Column(db.String(160), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")

    # Fast path for the super admin: platform admins bypass tenant scoping.
    is_platform_admin = db.Column(db.Boolean, nullable=False, default=False)

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow,
                           onupdate=datetime.utcnow)

    memberships = db.relationship("Membership", back_populates="user",
                                  cascade="all, delete-orphan")

    __table_args__ = (
        _check("status", USER_STATUSES),
    )

    # --- password helpers ---
    def set_password(self, raw: str):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw: str) -> bool:
        return check_password_hash(self.password_hash, raw)

    # --- Flask-Login integration ---
    @property
    def is_active(self):  # noqa: overrides UserMixin
        return self.status == "active"

    def membership_for(self, tenant_id):
        for m in self.memberships:
            if m.tenant_id == tenant_id and m.status == "active":
                return m
        return None

    def __repr__(self):
        return f"<User {self.email}>"


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, user_id)


class Role(db.Model):
    __tablename__ = "roles"

    id = db.Column(db.SmallInteger, primary_key=True)
    key = db.Column(db.String(40), nullable=False, unique=True)
    label = db.Column(db.String(80), nullable=False)

    memberships = db.relationship("Membership", back_populates="role")

    __table_args__ = (
        _check("key", ROLE_KEYS),
    )

    def __repr__(self):
        return f"<Role {self.key}>"


class Membership(db.Model):
    """Join table: which user has which role inside which tenant."""
    __tablename__ = "memberships"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    user_id = db.Column(db.String(36), db.ForeignKey("users.id"), nullable=False)
    tenant_id = db.Column(db.String(36), db.ForeignKey("tenants.id"), nullable=False)
    role_id = db.Column(db.SmallInteger, db.ForeignKey("roles.id"), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship("User", back_populates="memberships")
    tenant = db.relationship("Tenant", back_populates="memberships")
    role = db.relationship("Role", back_populates="memberships")

    __table_args__ = (
        UniqueConstraint("user_id", "tenant_id", name="uq_membership_user_tenant"),
        _check("status", MEMBERSHIP_STATUSES),
        Index("ix_memberships_tenant", "tenant_id"),
        Index("ix_memberships_user", "user_id"),
    )

    @property
    def role_key(self):
        return self.role.key if self.role else None

    def __repr__(self):
        return f"<Membership u={self.user_id} t={self.tenant_id} r={self.role_id}>"


# --------------------------------------------------------------------------- #
# BILLING placeholder (tenant-scoped)
# --------------------------------------------------------------------------- #
class Subscription(db.Model):
    """
    Billing state for a tenant. This is intentionally a thin placeholder for
    the MVP — no real charges happen.

    # STRIPE BILLING: replace the manual status flips with Stripe webhooks
    #   (checkout.session.completed, invoice.paid, customer.subscription.*).
    #   stripe_customer_id / stripe_subscription_id are ready to hold real IDs.
    """
    __tablename__ = "subscriptions"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    tenant_id = db.Column(db.String(36), db.ForeignKey("tenants.id"),
                          nullable=False, unique=True)

    plan_key = db.Column(db.String(20), nullable=False, default="trial")
    status = db.Column(db.String(20), nullable=False, default="trialing")
    billing_interval = db.Column(db.String(10), nullable=False, default="annual")
    seats = db.Column(db.Integer, nullable=False, default=1)

    # Stripe placeholders (null until billing is wired up).
    stripe_customer_id = db.Column(db.String(80))
    stripe_subscription_id = db.Column(db.String(80))

    trial_ends_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow,
                           onupdate=datetime.utcnow)

    tenant = db.relationship("Tenant", back_populates="subscription")

    __table_args__ = (
        _check("plan_key", TENANT_PLANS),
        _check("status", SUBSCRIPTION_STATUSES),
        _check("billing_interval", BILLING_INTERVALS),
    )


# --------------------------------------------------------------------------- #
# TENANT-SCOPED tables: campaigns, destinations, tags, tap_events, conversions
# --------------------------------------------------------------------------- #
class Campaign(db.Model):
    __tablename__ = "campaigns"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    tenant_id = db.Column(db.String(36), db.ForeignKey("tenants.id"), nullable=False)
    name = db.Column(db.String(160), nullable=False)
    utm_campaign = db.Column(db.String(120))
    status = db.Column(db.String(20), nullable=False, default="active")
    starts_at = db.Column(db.DateTime)
    ends_at = db.Column(db.DateTime)
    metadata_json = db.Column(db.JSON, nullable=False, default=dict)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    archived_at = db.Column(db.DateTime)

    tenant = db.relationship("Tenant", back_populates="campaigns")
    tags = db.relationship("Tag", back_populates="campaign")

    __table_args__ = (
        _check("status", CAMPAIGN_STATUSES),
        Index("ix_campaigns_tenant", "tenant_id"),
    )


class Destination(db.Model):
    """
    Where a tag sends people. Either a simple redirect URL, or a hosted
    landing page (landing_html + landing_config).
    """
    __tablename__ = "destinations"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    tenant_id = db.Column(db.String(36), db.ForeignKey("tenants.id"), nullable=False)
    name = db.Column(db.String(160), nullable=False)
    kind = db.Column(db.String(20), nullable=False, default="redirect")
    target_url = db.Column(db.String(2000))
    landing_html = db.Column(db.Text)
    landing_config = db.Column(db.JSON, nullable=False, default=dict)
    status = db.Column(db.String(20), nullable=False, default="active")
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    archived_at = db.Column(db.DateTime)

    tenant = db.relationship("Tenant", back_populates="destinations")
    tags = db.relationship("Tag", back_populates="destination")

    __table_args__ = (
        _check("kind", DESTINATION_KINDS),
        _check("status", DESTINATION_STATUSES),
        Index("ix_destinations_tenant", "tenant_id"),
    )


class Tag(db.Model):
    """A physical NFC/QR tag. public_slug is globally unique (it's in the URL)."""
    __tablename__ = "tags"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    tenant_id = db.Column(db.String(36), db.ForeignKey("tenants.id"), nullable=False)
    internal_name = db.Column(db.String(160), nullable=False)

    # public_slug is the /t/<slug> path segment — globally unique across tenants.
    public_slug = db.Column(db.String(80), nullable=False, unique=True)
    public_short_code = db.Column(db.String(16))

    tag_type = db.Column(db.String(20), nullable=False, default="business_card")
    status = db.Column(db.String(20), nullable=False, default="active")

    destination_id = db.Column(db.String(36),
                               db.ForeignKey("destinations.id", ondelete="SET NULL"))
    campaign_id = db.Column(db.String(36),
                            db.ForeignKey("campaigns.id", ondelete="SET NULL"))

    # Denormalized redirect target so the hot tap path avoids an extra join.
    # Kept in sync whenever the tag or its destination changes.
    redirect_url = db.Column(db.String(2000))

    metadata_json = db.Column(db.JSON, nullable=False, default=dict)
    activated_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow,
                           onupdate=datetime.utcnow)
    archived_at = db.Column(db.DateTime)

    tenant = db.relationship("Tenant", back_populates="tags")
    destination = db.relationship("Destination", back_populates="tags")
    campaign = db.relationship("Campaign", back_populates="tags")
    tap_events = db.relationship("TapEvent", back_populates="tag",
                                 cascade="all, delete-orphan")

    __table_args__ = (
        _check("tag_type", TAG_TYPES),
        _check("status", TAG_STATUSES),
        # tenant_id-leading composite index: the shape of almost every client query.
        Index("ix_tags_tenant_status", "tenant_id", "status"),
    )

    @property
    def is_archived(self) -> bool:
        return self.status == "archived" or self.archived_at is not None

    def __repr__(self):
        return f"<Tag {self.public_slug} ({self.tag_type})>"


class TapEvent(db.Model):
    """
    Append-only record of a single tap/scan. This is the analytics fact table.

    Reliability of each field is documented inline — this drives how honestly
    we present analytics (see services/analytics.py and the dashboard notes).

    # ADVANCED ANALYTICS: for high volume, partition this table by month
    #   (tap_timestamp_utc) in Postgres, or roll up into a daily summary table.
    """
    __tablename__ = "tap_events"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    tenant_id = db.Column(db.String(36), db.ForeignKey("tenants.id"), nullable=False)
    tag_id = db.Column(db.String(36), db.ForeignKey("tags.id"), nullable=False)
    destination_id = db.Column(db.String(36), db.ForeignKey("destinations.id"))

    # Correlates a landing view / conversion beacon back to this tap.
    session_id = db.Column(db.String(36), index=True)

    tap_timestamp_utc = db.Column(db.DateTime, nullable=False,
                                  default=datetime.utcnow)

    # RELIABLE: we set this ourselves based on the entry route.
    scan_method = db.Column(db.String(8), nullable=False, default="nfc")

    request_path = db.Column(db.String(300))
    referrer = db.Column(db.String(500))  # OFTEN EMPTY for NFC taps.

    # UTM params — only present if the encoded URL carried them.
    utm_source = db.Column(db.String(120))
    utm_medium = db.Column(db.String(120))
    utm_campaign = db.Column(db.String(120))
    utm_content = db.Column(db.String(120))

    # RELIABLE (parsed from User-Agent).
    device_type = db.Column(db.String(20))    # mobile / tablet / desktop / bot
    browser_family = db.Column(db.String(40))
    os_family = db.Column(db.String(40))
    user_agent = db.Column(db.String(500))

    # PRIVACY: salted SHA-256 of the IP. We NEVER store the raw IP.
    ip_hash = db.Column(db.String(64))

    # APPROXIMATE (country/region) / WEAK (city) — coarse geo only.
    country = db.Column(db.String(2))
    region = db.Column(db.String(80))
    city = db.Column(db.String(120))

    # CONSENT-ONLY: precise coordinates, populated only if the visitor opts in.
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)

    # Daily-rotating hash for privacy-safe unique-visitor ESTIMATES.
    visitor_id = db.Column(db.String(36))
    visitor_hash = db.Column(db.String(64), index=True)

    redirect_status = db.Column(db.Integer)   # e.g. 302, or 404 if misrouted
    redirect_target = db.Column(db.String(2000))

    # Cached rollup: true once a conversion is linked to this tap. Lets the
    # dashboard filter converting taps without joining the conversions table.
    conversion_flag = db.Column(db.Boolean, nullable=False, default=False)

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    tag = db.relationship("Tag", back_populates="tap_events")
    conversions = db.relationship("Conversion", back_populates="tap_event",
                                  cascade="all, delete-orphan")

    __table_args__ = (
        _check("scan_method", SCAN_METHODS),
        # The two dominant query shapes: per-tenant time series and per-tag drill-down.
        Index("ix_taps_tenant_time", "tenant_id", "tap_timestamp_utc"),
        Index("ix_taps_tag_time", "tag_id", "tap_timestamp_utc"),
    )


class Conversion(db.Model):
    """
    A meaningful action after a tap (link click, contact save, form submit...).

    Kept SEPARATE from tap_events so one tap can yield several conversions and
    so we can enforce idempotency. dedup_key + type + (tap/session) is unique,
    which is how we AVOID DOUBLE-COUNTING when a beacon fires more than once.

    # ADVANCED ANALYTICS: value_cents + purchase_intent enables revenue
    #   attribution later; props_json holds arbitrary event properties.
    """
    __tablename__ = "conversions"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    tenant_id = db.Column(db.String(36), db.ForeignKey("tenants.id"), nullable=False)
    tap_event_id = db.Column(db.String(36), db.ForeignKey("tap_events.id"))
    session_id = db.Column(db.String(36))
    tag_id = db.Column(db.String(36), db.ForeignKey("tags.id"), nullable=False)

    conversion_type = db.Column(db.String(30), nullable=False)
    source = db.Column(db.String(10), nullable=False, default="server")
    dedup_key = db.Column(db.String(80), nullable=False)

    value_cents = db.Column(db.Integer)
    label = db.Column(db.String(160))
    props_json = db.Column(db.JSON, nullable=False, default=dict)

    occurred_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    tap_event = db.relationship("TapEvent", back_populates="conversions")

    __table_args__ = (
        _check("conversion_type", CONVERSION_TYPES),
        _check("source", CONVERSION_SOURCES),
        # Idempotency: the same logical conversion can't be recorded twice.
        UniqueConstraint("tap_event_id", "conversion_type", "dedup_key",
                         name="uq_conversion_dedup"),
        Index("ix_conversions_tenant_time", "tenant_id", "occurred_at"),
        Index("ix_conversions_tag", "tag_id"),
    )


class AuditLog(db.Model):
    """
    Append-only trail of privileged actions (create tenant, deactivate, etc.).
    tenant_id is nullable for platform-level actions.
    """
    __tablename__ = "audit_logs"

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    tenant_id = db.Column(db.String(36), db.ForeignKey("tenants.id"))  # nullable
    actor_user_id = db.Column(db.String(36), db.ForeignKey("users.id"))
    action = db.Column(db.String(80), nullable=False)
    entity_type = db.Column(db.String(60))
    entity_id = db.Column(db.String(36))
    ip_hash = db.Column(db.String(64))
    details_json = db.Column(db.JSON, nullable=False, default=dict)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        Index("ix_audit_tenant_time", "tenant_id", "created_at"),
    )
