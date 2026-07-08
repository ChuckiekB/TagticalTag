"""
Client (tenant) blueprint.

This is the workspace a paying business logs into. Everything is scoped to the
user's effective tenant via effective_tenant_id() + the RBAC decorators —
there is NO way for a client to pass a tenant_id and see another tenant's data.

Role gating summary:
  * dashboard / tag detail / event log / CSV .... read_only_analyst and up
  * create / edit / archive tags ................ tenant_staff and up
  (Platform super admins always pass and operate on the session's active tenant.)
"""
import csv
import io
from datetime import datetime, timedelta

from flask import (
    Blueprint, render_template, redirect, url_for, request, flash, abort,
    Response, g
)
from flask_login import login_required
from sqlalchemy import desc, func

from ..extensions import db
from ..models import (
    Tag, Destination, Campaign, TapEvent, Conversion, Tenant,
    TAG_TYPES,
    ROLE_READ_ONLY_ANALYST, ROLE_TENANT_STAFF,
)
from ..services import analytics
from ..utils.security import (
    min_role_required, unique_slug, write_audit,
)

client_bp = Blueprint("client", __name__, template_folder="../templates/client")


# --------------------------------------------------------------------------- #
# Dashboard
# --------------------------------------------------------------------------- #
@client_bp.route("/")
@login_required
@min_role_required(ROLE_READ_ONLY_ANALYST)
def dashboard():
    tenant_id = g.tenant_id
    tenant = db.session.get(Tenant, tenant_id) if tenant_id else None
    summary = analytics.dashboard_summary(tenant_id)
    return render_template("client/dashboard.html", tenant=tenant,
                           summary=summary)


# --------------------------------------------------------------------------- #
# Tags: list / create / edit / archive
# --------------------------------------------------------------------------- #
@client_bp.route("/tags")
@login_required
@min_role_required(ROLE_READ_ONLY_ANALYST)
def tags_list():
    tenant_id = g.tenant_id
    show_archived = request.args.get("archived") == "1"
    q = db.session.query(Tag).filter(Tag.tenant_id == tenant_id)
    if not show_archived:
        q = q.filter(Tag.status != "archived")
    tags = q.order_by(desc(Tag.created_at)).all()

    # Tap count per tag for the list view. One grouped query (tenant-scoped,
    # hits the (tenant_id, ...) composite index) instead of N per-tag COUNTs.
    counts = dict(
        db.session.query(TapEvent.tag_id, func.count(TapEvent.id))
        .filter(TapEvent.tenant_id == tenant_id)
        .group_by(TapEvent.tag_id)
        .all()
    )
    return render_template("client/tags_list.html", tags=tags,
                           counts={t.id: counts.get(t.id, 0) for t in tags},
                           show_archived=show_archived)


def _tenant_destinations(tenant_id):
    return (db.session.query(Destination)
            .filter(Destination.tenant_id == tenant_id,
                    Destination.archived_at.is_(None))
            .order_by(Destination.name).all())


def _tenant_campaigns(tenant_id):
    return (db.session.query(Campaign)
            .filter(Campaign.tenant_id == tenant_id,
                    Campaign.status != "archived")
            .order_by(Campaign.name).all())


@client_bp.route("/tags/new", methods=["GET", "POST"])
@login_required
@min_role_required(ROLE_TENANT_STAFF)
def tag_create():
    tenant_id = g.tenant_id
    if request.method == "POST":
        name = (request.form.get("internal_name") or "").strip()
        tag_type = request.form.get("tag_type") or "business_card"
        redirect_url = (request.form.get("redirect_url") or "").strip() or None
        destination_id = request.form.get("destination_id") or None
        campaign_id = request.form.get("campaign_id") or None

        if not name or tag_type not in TAG_TYPES:
            flash("A name and valid tag type are required.", "danger")
            return render_template(
                "client/tag_form.html", tag=None, tag_types=TAG_TYPES,
                destinations=_tenant_destinations(tenant_id),
                campaigns=_tenant_campaigns(tenant_id))

        slug = unique_slug(name, lambda s: db.session.query(Tag.id)
                           .filter_by(public_slug=s).first() is not None)
        tag = Tag(
            tenant_id=tenant_id, internal_name=name, public_slug=slug,
            tag_type=tag_type, status="active",
            destination_id=destination_id or None,
            campaign_id=campaign_id or None,
            redirect_url=redirect_url, activated_at=datetime.utcnow(),
        )
        db.session.add(tag)
        db.session.commit()
        write_audit("tag.create", entity_type="tag", entity_id=tag.id,
                    tenant_id=tenant_id)
        flash(f"Tag “{name}” created. Its public link is /t/{slug}.", "success")
        return redirect(url_for("client.tag_detail", tag_id=tag.id))

    return render_template("client/tag_form.html", tag=None, tag_types=TAG_TYPES,
                           destinations=_tenant_destinations(tenant_id),
                           campaigns=_tenant_campaigns(tenant_id))


def _get_owned_tag(tenant_id, tag_id):
    """Fetch a tag ONLY if it belongs to the current tenant (isolation)."""
    tag = db.session.get(Tag, tag_id)
    if not tag or tag.tenant_id != tenant_id:
        abort(404)
    return tag


@client_bp.route("/tags/<tag_id>/edit", methods=["GET", "POST"])
@login_required
@min_role_required(ROLE_TENANT_STAFF)
def tag_edit(tag_id):
    tenant_id = g.tenant_id
    tag = _get_owned_tag(tenant_id, tag_id)

    if request.method == "POST":
        tag.internal_name = (request.form.get("internal_name")
                             or tag.internal_name).strip()
        new_type = request.form.get("tag_type")
        if new_type in TAG_TYPES:
            tag.tag_type = new_type
        new_status = request.form.get("status")
        if new_status in ("active", "inactive"):
            tag.status = new_status
        tag.redirect_url = (request.form.get("redirect_url") or "").strip() or None
        tag.destination_id = request.form.get("destination_id") or None
        tag.campaign_id = request.form.get("campaign_id") or None
        db.session.commit()
        write_audit("tag.update", entity_type="tag", entity_id=tag.id,
                    tenant_id=tenant_id)
        flash("Tag updated.", "success")
        return redirect(url_for("client.tag_detail", tag_id=tag.id))

    return render_template("client/tag_form.html", tag=tag, tag_types=TAG_TYPES,
                           destinations=_tenant_destinations(tenant_id),
                           campaigns=_tenant_campaigns(tenant_id))


@client_bp.route("/tags/<tag_id>/archive", methods=["POST"])
@login_required
@min_role_required(ROLE_TENANT_STAFF)
def tag_archive(tag_id):
    tenant_id = g.tenant_id
    tag = _get_owned_tag(tenant_id, tag_id)
    tag.status = "archived"
    tag.archived_at = datetime.utcnow()
    db.session.commit()
    write_audit("tag.archive", entity_type="tag", entity_id=tag.id,
                tenant_id=tenant_id)
    flash("Tag archived. Existing taps are kept for reporting.", "info")
    return redirect(url_for("client.tags_list"))


# --------------------------------------------------------------------------- #
# Tag detail (per-tag analytics)
# --------------------------------------------------------------------------- #
@client_bp.route("/tags/<tag_id>")
@login_required
@min_role_required(ROLE_READ_ONLY_ANALYST)
def tag_detail(tag_id):
    tenant_id = g.tenant_id
    tag = _get_owned_tag(tenant_id, tag_id)

    by_day = analytics.taps_by_day(tenant_id, days=30, tag_id=tag.id)
    total = (db.session.query(func.count(TapEvent.id))
             .filter(TapEvent.tenant_id == tenant_id,
                     TapEvent.tag_id == tag.id).scalar() or 0)

    # Per-tag conversion rate over the last 30 days. Compute directly for THIS
    # tag (two scoped counts) instead of building the all-tags rate table and
    # picking one row out of it — avoids the heavy 3-subquery join.
    window_start = datetime.utcnow() - timedelta(days=30)
    window_taps = (db.session.query(func.count(TapEvent.id))
                   .filter(TapEvent.tenant_id == tenant_id,
                           TapEvent.tag_id == tag.id,
                           TapEvent.tap_timestamp_utc >= window_start)
                   .scalar() or 0)
    window_convs = (db.session.query(func.count(Conversion.id))
                    .filter(Conversion.tenant_id == tenant_id,
                            Conversion.tag_id == tag.id,
                            Conversion.occurred_at >= window_start)
                    .scalar() or 0)
    if window_taps or window_convs:
        rate = round((window_convs / window_taps) * 100, 1) if window_taps else 0.0
        this_tag_rate = {"tag_id": tag.id, "name": tag.internal_name,
                         "taps": window_taps, "conversions": window_convs,
                         "rate": rate}
    else:
        this_tag_rate = None

    # public URL for QR display
    public_url = url_for("taps.tap", tag_slug=tag.public_slug, _external=True)

    return render_template("client/tag_detail.html", tag=tag, by_day=by_day,
                           total_taps=total, conv=this_tag_rate,
                           public_url=public_url)


# --------------------------------------------------------------------------- #
# Tap event log (with filters) + CSV export
# --------------------------------------------------------------------------- #
def _filtered_events_query(tenant_id):
    """Build the tap-event query from request filters. Tenant-scoped."""
    q = db.session.query(TapEvent).filter(TapEvent.tenant_id == tenant_id)

    tag_id = request.args.get("tag_id")
    if tag_id:
        q = q.filter(TapEvent.tag_id == tag_id)

    device = request.args.get("device")
    if device:
        q = q.filter(TapEvent.device_type == device)

    scan = request.args.get("scan_method")
    if scan:
        q = q.filter(TapEvent.scan_method == scan)

    # date range (YYYY-MM-DD)
    start = request.args.get("start")
    end = request.args.get("end")
    if start:
        try:
            q = q.filter(TapEvent.tap_timestamp_utc >= datetime.fromisoformat(start))
        except ValueError:
            pass
    if end:
        try:
            end_dt = datetime.fromisoformat(end)
            # A date-only value (e.g. "2026-07-07") parses to 00:00:00, which
            # would exclude that whole day. If no time component was given,
            # roll forward to the start of the next day and use a strict `<`
            # so the entire selected end date is included.
            if end_dt.time() == datetime.min.time() and "T" not in end and " " not in end:
                q = q.filter(TapEvent.tap_timestamp_utc < end_dt + timedelta(days=1))
            else:
                q = q.filter(TapEvent.tap_timestamp_utc <= end_dt)
        except ValueError:
            pass

    return q.order_by(desc(TapEvent.tap_timestamp_utc))


@client_bp.route("/events")
@login_required
@min_role_required(ROLE_READ_ONLY_ANALYST)
def events():
    tenant_id = g.tenant_id
    page = max(1, request.args.get("page", 1, type=int))
    per_page = 50
    q = _filtered_events_query(tenant_id)
    total = q.count()
    rows = q.limit(per_page).offset((page - 1) * per_page).all()

    tags = (db.session.query(Tag).filter(Tag.tenant_id == tenant_id)
            .order_by(Tag.internal_name).all())
    # Filter args used to rebuild links (drop pagination so we can re-inject it).
    filter_args = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("client/events.html", events=rows, tags=tags,
                           page=page, per_page=per_page, total=total,
                           args=filter_args)


@client_bp.route("/events.csv")
@login_required
@min_role_required(ROLE_READ_ONLY_ANALYST)
def events_csv():
    """
    Synchronous streamed CSV download of the filtered tap events.

    For the MVP this streams directly in the request. For very large exports
    you'd move this to a background job + the (optional) exports table.
    """
    tenant_id = g.tenant_id
    q = _filtered_events_query(tenant_id)

    # Materialize rows INSIDE the request (while the app/DB context is live).
    # A generator that queried lazily would run after the context is torn
    # down and fail. We build lightweight tuples here, then stream them.
    slug_by_id = dict(db.session.query(Tag.id, Tag.public_slug)
                      .filter(Tag.tenant_id == tenant_id).all())
    rows = [[
        e.tap_timestamp_utc.isoformat() if e.tap_timestamp_utc else "",
        slug_by_id.get(e.tag_id, ""),
        e.scan_method, e.device_type or "", e.browser_family or "",
        e.os_family or "", e.country or "", e.region or "", e.city or "",
        e.utm_source or "", e.utm_campaign or "", e.referrer or "",
        "1" if e.conversion_flag else "0",
    ] for e in q.all()]

    def generate():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["tap_timestamp_utc", "tag_slug", "scan_method",
                         "device_type", "browser_family", "os_family",
                         "country", "region", "city", "utm_source",
                         "utm_campaign", "referrer", "conversion_flag"])
        yield buffer.getvalue()
        buffer.seek(0); buffer.truncate(0)
        for row in rows:
            writer.writerow(row)
            yield buffer.getvalue()
            buffer.seek(0); buffer.truncate(0)

    write_audit("events.export_csv", entity_type="tenant", entity_id=tenant_id,
                tenant_id=tenant_id)
    filename = f"tagtical-events-{datetime.utcnow():%Y%m%d}.csv"
    return Response(generate(), mimetype="text/csv",
                    headers={"Content-Disposition":
                             f"attachment; filename={filename}"})
