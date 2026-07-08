"""
Public tap blueprint — no authentication.

This is what a physical NFC tag (or QR code) points at:

    /t/<tag_slug>            -> log the tap, then redirect (or show landing)
    /t/<tag_slug>?method=qr  -> same, but recorded as a QR scan
    /collect                 -> browser beacon endpoint for conversions

Design goals: fast, resilient, honest about what we can and can't measure.
"""
import uuid

from flask import (
    Blueprint, redirect, render_template, request, abort, jsonify
)

from ..extensions import db
from ..models import Tag, Conversion, CONVERSION_TYPES
from ..services.redirects import (
    log_tap, resolve_redirect_target, mark_redirect_result,
)

taps_bp = Blueprint("taps", __name__)


@taps_bp.route("/t/<tag_slug>")
def tap(tag_slug):
    """
    The tap entry point. Steps:
      1. Look up the tag by its globally-unique public_slug.
      2. Refuse if the tag or its tenant is not active (retention lever:
         suspended tenants stop resolving — see admin.set_tenant_status).
      3. Log an append-only TapEvent (never blocks the redirect).
      4. Redirect to the resolved target, or render the built-in landing page.
    """
    tag = db.session.query(Tag).filter_by(public_slug=tag_slug).first()
    if tag is None:
        abort(404)

    # scan_method is RELIABLE because WE set it from the entry route.
    scan_method = "qr" if request.args.get("method") == "qr" else "nfc"

    # A session id ties a later landing view / conversion beacon back to this tap.
    session_id = str(uuid.uuid4())

    # Tenant/tag gating.
    tenant = tag.tenant
    if tenant is None or not tenant.is_active or tag.is_archived \
            or tag.status == "inactive":
        # Still log the attempt so the client can see "taps while paused",
        # but send them to a friendly notice instead of a broken link.
        event = log_tap(tag, request, scan_method=scan_method,
                        session_id=session_id)
        mark_redirect_result(event, 200, None)
        return render_template("tap_inactive.html", tag=tag), 200

    event = log_tap(tag, request, scan_method=scan_method, session_id=session_id)

    target = resolve_redirect_target(tag)
    if target:
        mark_redirect_result(event, 302, target)
        resp = redirect(target, code=302)
        # Pass the session id forward so a landing/thank-you page can post a
        # conversion beacon that correlates back to THIS tap.
        resp.set_cookie("tg_sid", session_id, max_age=3600, samesite="Lax",
                        httponly=False)
        return resp

    # No redirect target -> render the built-in landing page (or 404 notice).
    dest = tag.destination
    if dest and dest.kind == "landing_page":
        mark_redirect_result(event, 200, None)
        return render_template("tap_landing.html", tag=tag, destination=dest,
                               session_id=session_id)

    mark_redirect_result(event, 404, None)
    return render_template("tap_inactive.html", tag=tag,
                           reason="This tag has no destination set yet."), 404


@taps_bp.route("/collect", methods=["POST"])
def collect():
    """
    Browser-side conversion beacon.

    A landing/thank-you page calls this (fetch/sendBeacon) when a meaningful
    action happens — outbound click, contact save, form submit, etc.

    IDEMPOTENCY: (tap_event? , type, dedup_key) is unique, so a beacon that
    fires twice (retries, double taps) is recorded ONCE. This is exactly how
    we AVOID DOUBLE-COUNTING conversions.

    BROWSER LIMITATIONS: this fires only if JavaScript runs and the request
    isn't blocked by a privacy extension / tracking protection. Server-side
    conversions (e.g. a form POST we handle) are more reliable; browser
    beacons are best-effort. Conversions are therefore legitimately <= taps.
    """
    data = request.get_json(silent=True) or request.form
    tag_slug = data.get("tag_slug")
    conversion_type = data.get("type")
    dedup_key = data.get("dedup_key") or str(uuid.uuid4())
    session_id = request.cookies.get("tg_sid") or data.get("session_id")
    label = data.get("label")

    if conversion_type not in CONVERSION_TYPES:
        return jsonify({"ok": False, "error": "invalid conversion type"}), 400

    tag = db.session.query(Tag).filter_by(public_slug=tag_slug).first()
    if tag is None:
        return jsonify({"ok": False, "error": "unknown tag"}), 404

    # Try to link back to the originating tap via the session id.
    tap_event = None
    if session_id:
        from ..models import TapEvent
        tap_event = (db.session.query(TapEvent)
                     .filter_by(session_id=session_id, tag_id=tag.id).first())

    conv = Conversion(
        tenant_id=tag.tenant_id,
        tap_event_id=tap_event.id if tap_event else None,
        session_id=session_id,
        tag_id=tag.id,
        conversion_type=conversion_type,
        source="browser",
        dedup_key=dedup_key,
        label=label,
    )
    try:
        db.session.add(conv)
        # Cache the rollup flag on the tap for fast dashboard filtering.
        if tap_event and not tap_event.conversion_flag:
            tap_event.conversion_flag = True
        db.session.commit()
    except Exception:
        # Unique constraint hit => duplicate beacon => already counted. Fine.
        db.session.rollback()
        return jsonify({"ok": True, "deduped": True})

    return jsonify({"ok": True})
