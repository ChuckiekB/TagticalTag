"""
Tap-logging + redirect service.

This is the hot path: a physical NFC tap (or QR scan) hits /t/<slug>, we log
an append-only TapEvent, then send the visitor onward. Keep it fast and
resilient — a logging hiccup must never stop the redirect.

BROWSER / PRIVACY LIMITATIONS that affect analytics quality (documented for
the client, see dashboard notes):
  * REFERRER is usually EMPTY for NFC taps — the OS opens the URL directly,
    there is no referring page. Do not rely on it for attribution.
  * UTM params only exist if we encoded them into the tag URL ourselves.
  * IP GEO is coarse: country/region approximate, city weak. We hash the IP
    immediately and never store it raw.
  * Precise GPS requires an explicit in-page consent prompt (navigator.
    geolocation) — it is NOT available from a server-side redirect, which is
    why latitude/longitude are consent-only and populated by the landing page.
  * UNIQUE VISITORS use a daily-rotating hash; shared IPs (offices, carrier
    NAT) collapse multiple people into one and UNDERCOUNT.
"""
from datetime import datetime

from flask import current_app
from user_agents import parse as parse_ua

from ..extensions import db
from ..models import TapEvent
from ..utils.security import hash_ip, daily_visitor_hash


def _classify_device(ua) -> str:
    if ua.is_bot:
        return "bot"
    if ua.is_mobile:
        return "mobile"
    if ua.is_tablet:
        return "tablet"
    if ua.is_pc:
        return "desktop"
    return "unknown"


def log_tap(tag, request, scan_method="nfc", session_id=None):
    """
    Build and persist a TapEvent from the incoming request. Returns the
    TapEvent (already committed) or None if logging failed (redirect still
    proceeds either way).

    Reliability of each captured field is annotated inline.
    """
    salt = current_app.config["IP_HASH_SALT"]
    ua_string = request.headers.get("User-Agent", "")[:500]
    ua = parse_ua(ua_string or "")
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "")
    # X-Forwarded-For may be a comma list; take the first (client) hop.
    ip = ip.split(",")[0].strip() if ip else ""

    event = TapEvent(
        tenant_id=tag.tenant_id,
        tag_id=tag.id,
        destination_id=tag.destination_id,
        session_id=session_id,
        tap_timestamp_utc=datetime.utcnow(),

        scan_method=scan_method,                      # RELIABLE
        request_path=request.path[:300],
        referrer=(request.referrer or "")[:500] or None,  # OFTEN EMPTY (NFC)

        utm_source=request.args.get("utm_source"),
        utm_medium=request.args.get("utm_medium"),
        utm_campaign=request.args.get("utm_campaign"),
        utm_content=request.args.get("utm_content"),

        device_type=_classify_device(ua),            # RELIABLE
        browser_family=(ua.browser.family or None),
        os_family=(ua.os.family or None),
        user_agent=ua_string or None,

        ip_hash=hash_ip(ip, salt),                    # PRIVACY: never raw IP
        visitor_hash=daily_visitor_hash(ip, ua_string, salt),  # ESTIMATE

        # country/region/city would be filled by a geo-IP lookup in production
        # (MaxMind, ipinfo, Cloudflare headers). Left null in the MVP; the seed
        # script populates realistic approximate values for demo purposes.
        country=request.headers.get("CF-IPCountry"),  # Cloudflare gives this free
    )

    try:
        db.session.add(event)
        db.session.commit()
        return event
    except Exception:  # pragma: no cover - never break the redirect on log fail
        db.session.rollback()
        current_app.logger.exception("Failed to log tap for tag %s", tag.id)
        return None


def resolve_redirect_target(tag):
    """
    Decide where a tag sends the visitor.

    Priority:
      1. The tag's denormalized redirect_url (fast path, kept in sync).
      2. The linked destination's target_url (if it's a redirect kind).
      3. None -> caller renders the built-in landing page (or a 404).
    """
    if tag.redirect_url:
        return tag.redirect_url
    dest = tag.destination
    if dest and dest.kind == "redirect" and dest.target_url:
        return dest.target_url
    return None


def mark_redirect_result(event, status, target):
    """Record the outcome of the redirect on the tap event (best-effort)."""
    if event is None:
        return
    try:
        event.redirect_status = status
        event.redirect_target = (target or "")[:2000] or None
        db.session.commit()
    except Exception:  # pragma: no cover
        db.session.rollback()
