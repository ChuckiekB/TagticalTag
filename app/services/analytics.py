"""
Analytics query functions.

Every function here is TENANT-SCOPED: it takes a tenant_id and leads its
WHERE clause with it, matching the tenant_id-leading composite indexes on
tap_events / conversions. Callers must pass a tenant_id resolved by
effective_tenant_id() — these functions never trust client input directly.

ANALYTICS HONESTY (surfaced to the user in the dashboard):
  * device / browser / os / scan_method .......... RELIABLE (server-parsed UA)
  * referrer / UTM ............................... OFTEN EMPTY for NFC taps
  * country / region ............................. APPROXIMATE (IP geo)
  * city ......................................... WEAK
  * unique visitors .............................. ESTIMATE (daily visitor_hash;
                                                   shared IPs undercount)
  * conversions .................................. require a ping (server postback
                                                   or browser beacon); legitimately
                                                   <= taps, never counted twice
"""
from datetime import datetime, timedelta

from sqlalchemy import func

from ..extensions import db
from ..models import TapEvent, Conversion, Tag


def _window(days):
    """Return (start, end) UTC datetimes for the last `days` days."""
    end = datetime.utcnow()
    start = end - timedelta(days=days)
    return start, end


# --------------------------------------------------------------------------- #
# Headline counters
# --------------------------------------------------------------------------- #
def total_taps(tenant_id):
    return (db.session.query(func.count(TapEvent.id))
            .filter(TapEvent.tenant_id == tenant_id).scalar() or 0)


def taps_today(tenant_id):
    start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return (db.session.query(func.count(TapEvent.id))
            .filter(TapEvent.tenant_id == tenant_id,
                    TapEvent.tap_timestamp_utc >= start).scalar() or 0)


def taps_last_days(tenant_id, days):
    start, _ = _window(days)
    return (db.session.query(func.count(TapEvent.id))
            .filter(TapEvent.tenant_id == tenant_id,
                    TapEvent.tap_timestamp_utc >= start).scalar() or 0)


def taps_this_week(tenant_id):
    return taps_last_days(tenant_id, 7)


def taps_this_month(tenant_id):
    return taps_last_days(tenant_id, 30)


def unique_visitors_estimate(tenant_id, days=30):
    """
    APPROXIMATE unique visitors via distinct daily-rotating visitor_hash.
    Undercounts shared IPs; presented as an estimate in the UI.
    """
    start, _ = _window(days)
    return (db.session.query(func.count(func.distinct(TapEvent.visitor_hash)))
            .filter(TapEvent.tenant_id == tenant_id,
                    TapEvent.tap_timestamp_utc >= start,
                    TapEvent.visitor_hash.isnot(None)).scalar() or 0)


# --------------------------------------------------------------------------- #
# Time series
# --------------------------------------------------------------------------- #
def taps_by_day(tenant_id, days=30, tag_id=None):
    """
    Returns a dense list of {"date": "YYYY-MM-DD", "count": n} for charting.
    We bucket in Python (date() of the timestamp) so the logic is identical
    across SQLite and Postgres rather than relying on DB-specific date funcs.
    """
    start, end = _window(days)
    q = (db.session.query(TapEvent.tap_timestamp_utc)
         .filter(TapEvent.tenant_id == tenant_id,
                 TapEvent.tap_timestamp_utc >= start))
    if tag_id:
        q = q.filter(TapEvent.tag_id == tag_id)

    counts = {}
    for (ts,) in q.all():
        key = ts.date().isoformat()
        counts[key] = counts.get(key, 0) + 1

    # Fill gaps so the chart has one point per day.
    series = []
    cursor = start.date()
    last = end.date()
    while cursor <= last:
        key = cursor.isoformat()
        series.append({"date": key, "count": counts.get(key, 0)})
        cursor += timedelta(days=1)
    return series


# --------------------------------------------------------------------------- #
# Breakdowns
# --------------------------------------------------------------------------- #
def _breakdown(tenant_id, column, days=None, limit=None):
    q = db.session.query(column, func.count(TapEvent.id)) \
        .filter(TapEvent.tenant_id == tenant_id)
    if days:
        start, _ = _window(days)
        q = q.filter(TapEvent.tap_timestamp_utc >= start)
    q = q.group_by(column).order_by(func.count(TapEvent.id).desc())
    if limit:
        q = q.limit(limit)
    return [{"label": (label or "unknown"), "count": count} for label, count in q.all()]


def taps_by_device(tenant_id, days=30):
    return _breakdown(tenant_id, TapEvent.device_type, days)


def taps_by_browser(tenant_id, days=30):
    return _breakdown(tenant_id, TapEvent.browser_family, days)


def taps_by_scan_method(tenant_id, days=30):
    return _breakdown(tenant_id, TapEvent.scan_method, days)


def taps_by_country(tenant_id, days=30, limit=10):
    """APPROXIMATE — coarse IP geolocation."""
    return _breakdown(tenant_id, TapEvent.country, days, limit)


def taps_by_city(tenant_id, days=30, limit=10):
    """WEAK — city-level IP geo is unreliable; show with a caveat."""
    return _breakdown(tenant_id, TapEvent.city, days, limit)


def top_tags(tenant_id, days=30, limit=10):
    """Most-tapped tags, joined to their internal name."""
    q = (db.session.query(Tag.id, Tag.internal_name, Tag.public_slug,
                          func.count(TapEvent.id).label("taps"))
         .join(TapEvent, TapEvent.tag_id == Tag.id)
         .filter(Tag.tenant_id == tenant_id))
    if days:
        start, _ = _window(days)
        q = q.filter(TapEvent.tap_timestamp_utc >= start)
    q = (q.group_by(Tag.id, Tag.internal_name, Tag.public_slug)
         .order_by(func.count(TapEvent.id).desc()).limit(limit))
    return [{"tag_id": tid, "name": name, "slug": slug, "taps": taps}
            for tid, name, slug, taps in q.all()]


# --------------------------------------------------------------------------- #
# Conversions
# --------------------------------------------------------------------------- #
def total_conversions(tenant_id, days=None):
    q = db.session.query(func.count(Conversion.id)) \
        .filter(Conversion.tenant_id == tenant_id)
    if days:
        start, _ = _window(days)
        q = q.filter(Conversion.occurred_at >= start)
    return q.scalar() or 0


def conversions_by_type(tenant_id, days=30):
    q = (db.session.query(Conversion.conversion_type, func.count(Conversion.id))
         .filter(Conversion.tenant_id == tenant_id))
    if days:
        start, _ = _window(days)
        q = q.filter(Conversion.occurred_at >= start)
    q = q.group_by(Conversion.conversion_type) \
         .order_by(func.count(Conversion.id).desc())
    return [{"label": t, "count": c} for t, c in q.all()]


def conversion_rate_by_tag(tenant_id, days=30, limit=10):
    """
    Per-tag conversion rate = conversions / taps within the window.

    Rate can be < 100% but should not exceed it for well-behaved data, since
    conversions require a follow-up ping that only some visitors trigger.
    """
    start, _ = _window(days)

    taps_sub = (db.session.query(TapEvent.tag_id,
                                 func.count(TapEvent.id).label("taps"))
                .filter(TapEvent.tenant_id == tenant_id,
                        TapEvent.tap_timestamp_utc >= start)
                .group_by(TapEvent.tag_id).subquery())

    conv_sub = (db.session.query(Conversion.tag_id,
                                 func.count(Conversion.id).label("convs"))
                .filter(Conversion.tenant_id == tenant_id,
                        Conversion.occurred_at >= start)
                .group_by(Conversion.tag_id).subquery())

    rows = (db.session.query(
                Tag.id, Tag.internal_name,
                func.coalesce(taps_sub.c.taps, 0),
                func.coalesce(conv_sub.c.convs, 0))
            .filter(Tag.tenant_id == tenant_id)
            .outerjoin(taps_sub, taps_sub.c.tag_id == Tag.id)
            .outerjoin(conv_sub, conv_sub.c.tag_id == Tag.id)
            .all())

    out = []
    for tag_id, name, taps, convs in rows:
        if taps == 0 and convs == 0:
            continue
        rate = round((convs / taps) * 100, 1) if taps else 0.0
        out.append({"tag_id": tag_id, "name": name, "taps": taps,
                    "conversions": convs, "rate": rate})
    out.sort(key=lambda r: r["taps"], reverse=True)
    return out[:limit]


def overall_conversion_rate(tenant_id, days=30):
    taps = taps_last_days(tenant_id, days)
    convs = total_conversions(tenant_id, days)
    return round((convs / taps) * 100, 1) if taps else 0.0


# --------------------------------------------------------------------------- #
# Convenience: one call that assembles the whole dashboard payload
# --------------------------------------------------------------------------- #
def dashboard_summary(tenant_id, days=30):
    return {
        "total_taps": total_taps(tenant_id),
        "taps_today": taps_today(tenant_id),
        "taps_week": taps_this_week(tenant_id),
        "taps_month": taps_this_month(tenant_id),
        "unique_visitors": unique_visitors_estimate(tenant_id, days),
        "total_conversions": total_conversions(tenant_id, days),
        "conversion_rate": overall_conversion_rate(tenant_id, days),
        "by_day": taps_by_day(tenant_id, days),
        "by_device": taps_by_device(tenant_id, days),
        "by_scan_method": taps_by_scan_method(tenant_id, days),
        "by_country": taps_by_country(tenant_id, days),
        "top_tags": top_tags(tenant_id, days),
        "conversions_by_type": conversions_by_type(tenant_id, days),
    }
