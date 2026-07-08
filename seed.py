"""
Seed script: creates a realistic demo dataset so the app is explorable
immediately after setup.

    python seed.py            # drops & recreates all tables, then seeds

Creates:
  * roles (the 4 RBAC roles)
  * 1 platform tenant + 1 platform super admin
  * 2 client tenants (Coastal Coffee Co. — business; Harbor Realty Group — solo)
  * users + memberships (tenant admin + staff per tenant)
  * subscriptions (billing placeholders)
  * campaigns, destinations
  * tags (several per tenant, across tag types)
  * ~600 tap_events spread over the last 30 days (realistic device/geo mix)
  * conversions (a believable subset of taps, <= taps, deduped)

DEMO CREDENTIALS
  Super admin ............ admin@tagtical.io / tagtical123
  Coastal Coffee admin ... admin@coastal-coffee-co.example / client123
  Coastal Coffee staff ... staff@coastal-coffee-co.example / client123
  Harbor Realty admin .... admin@harbor-realty-group.example / client123
  Harbor Realty staff .... staff@harbor-realty-group.example / client123
"""
import random
import uuid
from datetime import datetime, timedelta

from app import create_app
from app.extensions import db
from app.models import (
    Tenant, User, Role, Membership, Subscription, Campaign, Destination,
    Tag, TapEvent, Conversion,
    ROLE_KEYS, ROLE_PLATFORM_SUPER_ADMIN, ROLE_TENANT_ADMIN, ROLE_TENANT_STAFF,
    ROLE_READ_ONLY_ANALYST,
)
from app.utils.security import (
    hash_ip, daily_visitor_hash, slugify,
)

random.seed(42)  # deterministic demo data

ROLE_LABELS = {
    ROLE_PLATFORM_SUPER_ADMIN: "Platform Super Admin",
    ROLE_TENANT_ADMIN: "Tenant Admin",
    ROLE_TENANT_STAFF: "Tenant Staff",
    ROLE_READ_ONLY_ANALYST: "Read-only Analyst",
}

DEVICES = [("mobile", "Mobile Safari", "iOS"), ("mobile", "Chrome Mobile", "Android"),
           ("desktop", "Chrome", "Windows"), ("tablet", "Mobile Safari", "iOS"),
           ("desktop", "Safari", "Mac OS X")]
GEO = [("US", "Florida", "Seminole"), ("US", "Florida", "Tampa"),
       ("US", "Florida", "St. Petersburg"), ("US", "Georgia", "Atlanta"),
       ("US", "California", "San Francisco"), ("CA", "Ontario", "Toronto")]
UTM = [(None, None, None), ("qr_flyer", "print", "spring_promo"),
       ("instagram", "social", "launch"), (None, None, None), (None, None, None)]


def make_user(email, name, password, is_platform_admin=False):
    u = User(email=email.lower(), name=name, is_platform_admin=is_platform_admin)
    u.set_password(password)
    db.session.add(u)
    db.session.flush()
    return u


def add_membership(user, tenant, role):
    db.session.add(Membership(user_id=user.id, tenant_id=tenant.id,
                              role_id=role.id, status="active"))


def make_tag(tenant, name, tag_type, url, destination=None, campaign=None):
    slug = f"{slugify(name)}-{uuid.uuid4().hex[:6]}"
    tag = Tag(tenant_id=tenant.id, internal_name=name, public_slug=slug,
              tag_type=tag_type, status="active", redirect_url=url,
              destination_id=destination.id if destination else None,
              campaign_id=campaign.id if campaign else None,
              activated_at=datetime.utcnow())
    db.session.add(tag)
    db.session.flush()
    return tag


def seed_taps_for_tag(tag, salt, n, days=30):
    """Create n tap_events for a tag, spread over the window, plus some conversions."""
    now = datetime.utcnow()
    conv_types_for = {
        "review": ["outbound_link_click", "custom_conversion"],
        "business_card": ["contact_save", "call_click", "email_click"],
        "lead_gen": ["form_submit", "purchase_intent"],
        "event": ["form_submit", "custom_conversion"],
    }.get(tag.tag_type, ["outbound_link_click"])

    for _ in range(n):
        offset = timedelta(days=random.uniform(0, days),
                           hours=random.uniform(0, 24))
        ts = now - offset
        device, browser, os_family = random.choice(DEVICES)
        country, region, city = random.choice(GEO)
        utm_s, utm_m, utm_c = random.choice(UTM)
        scan = "qr" if random.random() < 0.25 else "nfc"
        fake_ip = f"{random.randint(11,220)}.{random.randint(0,255)}." \
                  f"{random.randint(0,255)}.{random.randint(1,254)}"
        ua = f"{browser}/{os_family}"
        session_id = str(uuid.uuid4())

        event = TapEvent(
            tenant_id=tag.tenant_id, tag_id=tag.id,
            destination_id=tag.destination_id, session_id=session_id,
            tap_timestamp_utc=ts, scan_method=scan,
            request_path=f"/t/{tag.public_slug}",
            referrer=None,  # NFC taps typically have no referrer
            utm_source=utm_s, utm_medium=utm_m, utm_campaign=utm_c,
            device_type=device, browser_family=browser, os_family=os_family,
            user_agent=ua, ip_hash=hash_ip(fake_ip, salt),
            visitor_hash=daily_visitor_hash(fake_ip, ua, salt),
            country=country, region=region, city=city,
            redirect_status=302 if tag.redirect_url else 200,
            redirect_target=tag.redirect_url,
        )
        db.session.add(event)
        db.session.flush()

        # A realistic subset converts (always <= taps). Beacon-style.
        if random.random() < 0.22:
            ctype = random.choice(conv_types_for)
            conv = Conversion(
                tenant_id=tag.tenant_id, tap_event_id=event.id,
                session_id=session_id, tag_id=tag.id,
                conversion_type=ctype, source="browser",
                dedup_key=f"{session_id}:{ctype}",
                occurred_at=ts + timedelta(seconds=random.randint(5, 120)),
            )
            db.session.add(conv)
            event.conversion_flag = True  # cached rollup


def run():
    app = create_app("development")
    with app.app_context():
        salt = app.config["IP_HASH_SALT"]

        print("Dropping and recreating all tables...")
        db.drop_all()
        db.create_all()

        # --- Roles ---
        roles = {}
        for i, key in enumerate(ROLE_KEYS, start=1):
            r = Role(id=i, key=key, label=ROLE_LABELS[key])
            db.session.add(r)
            roles[key] = r
        db.session.flush()

        # --- Platform tenant + super admin ---
        platform = Tenant(name="Tagtical (Platform)", slug="tagtical-platform",
                          is_platform=True, plan="enterprise", status="active")
        db.session.add(platform)
        db.session.flush()
        super_admin = make_user("admin@tagtical.io", "Chuck Boyd", "tagtical123",
                                is_platform_admin=True)
        add_membership(super_admin, platform, roles[ROLE_PLATFORM_SUPER_ADMIN])

        # --- Client tenant 1: Coastal Coffee Co. (business plan) ---
        coastal = Tenant(name="Coastal Coffee Co.", slug="coastal-coffee-co",
                         plan="business", status="active", brand_color="#0d9488")
        db.session.add(coastal)
        db.session.flush()
        db.session.add(Subscription(tenant_id=coastal.id, plan_key="business",
                                    status="active", billing_interval="annual",
                                    seats=3))
        c_admin = make_user("admin@coastal-coffee-co.example", "Maria Lopez",
                            "client123")
        c_staff = make_user("staff@coastal-coffee-co.example", "Devin Park",
                            "client123")
        add_membership(c_admin, coastal, roles[ROLE_TENANT_ADMIN])
        add_membership(c_staff, coastal, roles[ROLE_TENANT_STAFF])

        # --- Client tenant 2: Harbor Realty Group (solo plan) ---
        harbor = Tenant(name="Harbor Realty Group", slug="harbor-realty-group",
                        plan="solo", status="active", brand_color="#2563eb")
        db.session.add(harbor)
        db.session.flush()
        db.session.add(Subscription(tenant_id=harbor.id, plan_key="solo",
                                    status="trialing", billing_interval="annual",
                                    seats=1,
                                    trial_ends_at=datetime.utcnow() + timedelta(days=10)))
        h_admin = make_user("admin@harbor-realty-group.example", "Sam Rivera",
                            "client123")
        h_staff = make_user("staff@harbor-realty-group.example", "Jordan Kim",
                            "client123")
        add_membership(h_admin, harbor, roles[ROLE_TENANT_ADMIN])
        add_membership(h_staff, harbor, roles[ROLE_TENANT_STAFF])

        db.session.flush()

        # --- Campaigns + destinations ---
        spring = Campaign(tenant_id=coastal.id, name="Spring Promo",
                          utm_campaign="spring_promo", status="active")
        db.session.add(spring)
        review_dest = Destination(tenant_id=coastal.id, name="Google Review Page",
                                  kind="redirect",
                                  target_url="https://g.page/r/coastal-coffee/review")
        card_landing = Destination(tenant_id=harbor.id, name="Agent Landing",
                                   kind="landing_page",
                                   landing_config={"headline": "Meet your agent"})
        db.session.add_all([review_dest, card_landing])
        db.session.flush()

        # --- Tags ---
        tags = []
        tags.append(make_tag(coastal, "Counter Review Tag", "review",
                             "https://g.page/r/coastal-coffee/review",
                             destination=review_dest, campaign=spring))
        tags.append(make_tag(coastal, "Table Tent Menu", "product",
                             "https://coastalcoffee.example/menu"))
        tags.append(make_tag(coastal, "Loyalty Signup", "lead_gen",
                             "https://coastalcoffee.example/loyalty",
                             campaign=spring))
        tags.append(make_tag(coastal, "Instagram Card", "social",
                             "https://instagram.com/coastalcoffee"))

        tags.append(make_tag(harbor, "Sam Rivera Business Card", "business_card",
                             "https://harborrealty.example/agents/sam"))
        tags.append(make_tag(harbor, "Open House Sign", "lead_gen",
                             "https://harborrealty.example/openhouse"))
        tags.append(make_tag(harbor, "Yard Sign QR", "landing", None,
                             destination=card_landing))

        db.session.flush()

        # --- Tap events + conversions (varied volume per tag) ---
        print("Generating tap events + conversions...")
        volumes = [180, 60, 45, 30, 120, 70, 25]  # ~530 taps total
        for tag, vol in zip(tags, volumes):
            seed_taps_for_tag(tag, salt, vol)

        db.session.commit()

        # --- Summary ---
        taps = db.session.query(TapEvent).count()
        convs = db.session.query(Conversion).count()
        print("\nSeed complete.")
        print(f"  Tenants:     {db.session.query(Tenant).count()}")
        print(f"  Users:       {db.session.query(User).count()}")
        print(f"  Tags:        {db.session.query(Tag).count()}")
        print(f"  Tap events:  {taps}")
        print(f"  Conversions: {convs}  ({round(convs/taps*100,1)}% of taps)")
        print("\nLogin: admin@tagtical.io / tagtical123 (super admin)")
        print("       admin@coastal-coffee-co.example / client123 (client admin)")


if __name__ == "__main__":
    run()
