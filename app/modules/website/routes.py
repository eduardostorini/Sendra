import hashlib
import re
import uuid
from collections import Counter
from datetime import timedelta, timezone
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, g, render_template, request
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.extensions import csrf, db, workspace_key
from ..contacts.models import Contact, ContactActivity, utcnow
from .models import PageView, Visitor, Website


website_bp = Blueprint("website", __name__, template_folder="templates")
collector = Blueprint("website_collector", __name__)


def insert_once(model, **values):
    insert = pg_insert if db.engine.dialect.name == "postgresql" else sqlite_insert
    return db.session.execute(insert(model).values(**values).on_conflict_do_nothing()).rowcount


def clean(value, size=120):
    if not isinstance(value, str) or "@" in value or "%40" in value.lower():
        return ""
    return " ".join(value.replace("\x00", "").split())[:size]


def page_url(value):
    if not isinstance(value, str) or len(value) > 3000 or any(c.isspace() for c in value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
            return ""
        if not parsed.port and parsed.port is not None:
            return ""
    except ValueError:
        return ""
    path = "/".join("[redacted]" if re.search(r"@|%40|[A-Za-z0-9_-]{40,}", part, re.I)
                    else part for part in parsed.path.split("/"))
    return clean(f"{parsed.scheme}://{parsed.netloc}{path}", 1500)


def visitor_id(token, origin, browser):
    if not isinstance(browser, str) or not re.fullmatch(r"[a-f0-9-]{36}", browser):
        return None
    return hashlib.sha256(f"{token}|{origin}|{browser}".encode()).hexdigest()


def get_visitor(key):
    insert_once(Visitor, id=key, workspace_id=workspace_key())
    return Visitor.query.filter_by(id=key, workspace_id=workspace_key()).with_for_update().one()


def record_activity(view):
    db.session.add(ContactActivity(
        contact_id=view.contact_id, type="page_visited", source="Website Monitor",
        description=("Visited " + (view.title or view.url))[:500], created_at=view.created_at,
        metadata_json={"url": view.url, "title": view.title, "referrer": view.details["referrer"],
                       "source": view.details["source"], "source_id": view.details["campaign"]},
    ))


def identify_from_form(contact):
    token = request.form.get("_site", "")
    origin = request.form.get("_origin", "")
    if not token or len(origin) > 500 or not page_url(origin):
        return
    site = Website.query.filter_by(workspace_id=contact.workspace_id, token=token).first()
    key = visitor_id(token, origin, request.form.get("_visitor"))
    if not site or not key:
        return
    visitor = get_visitor(key)
    visitor.contact_id = contact.id
    for view in PageView.query.filter_by(visitor_id=key, workspace_id=contact.workspace_id, contact_id=None):
        view.contact_id = contact.id
        record_activity(view)


@collector.post("/website/<uuid:token>/view")
@csrf.exempt
def collect(token):
    request.max_content_length = 16384
    if request.mimetype != "text/plain" or request.headers.get("Sec-GPC") == "1" or request.headers.get("DNT") == "1":
        return "", 204
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        abort(400)
    origin = request.headers.get("Origin", "")
    url = page_url(data.get("url"))
    key = visitor_id(str(token), origin, data.get("visitor"))
    view_id = data.get("id")
    if not key or not url or not origin or not url.startswith(origin + "/"):
        abort(400)
    if not isinstance(view_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", view_id):
        abort(400)
    site = Website.query.filter_by(token=str(token)).first_or_404()
    g.workspace_id = site.workspace_id
    visible = data.get("visible") is True
    if data.get("event") == "pulse":
        db.session.execute(db.update(PageView).where(
            PageView.workspace_id == site.workspace_id, PageView.visitor_id == key, PageView.id == view_id
        ).values(last_seen=utcnow(), visible=visible))
        db.session.commit()
        return "", 204
    if data.get("event") != "view":
        abort(400)
    details = {field: clean(data.get(field)) for field in (
        "language", "timezone", "device", "browser", "os", "screen", "source", "medium", "campaign"
    )}
    details["referrer"] = page_url(data.get("referrer"))
    if current_app.config["WEBSITE_TRUST_GEO_HEADERS"]:
        for field in ("City", "Region", "Country"):
            details[field.lower()] = clean(request.headers.get("X-Geo-" + field))
    visitor = get_visitor(key)
    contact_id = visitor.contact_id
    if contact_id and not db.session.scalar(select(Contact.id).where(
            Contact.workspace_id == site.workspace_id, Contact.id == contact_id, Contact.deleted_at.is_(None))):
        contact_id = None
    created = insert_once(PageView, id=view_id, workspace_id=site.workspace_id, visitor_id=key,
                          contact_id=contact_id, url=url, title=clean(data.get("title"), 300),
                          details=details, visible=visible)
    if created and contact_id:
        record_activity(db.session.get(PageView, view_id))
    db.session.commit()
    return "", 204


PERIODS = {"24h": timedelta(days=1), "7d": timedelta(days=7), "30d": timedelta(days=30)}


def selected_period():
    period = request.args.get("period", "24h")
    return period if period in PERIODS else "24h"


def overview(period, now):
    start = now - PERIODS[period]
    scope = (PageView.workspace_id == workspace_key(), PageView.created_at >= start, PageView.created_at < now)
    totals = db.session.execute(select(
        func.count(func.distinct(PageView.visitor_id)),
        func.count(func.distinct(Contact.id))
    ).select_from(PageView).outerjoin(Contact, db.and_(
        Contact.id == PageView.contact_id, Contact.workspace_id == PageView.workspace_id,
        Contact.deleted_at.is_(None))).where(*scope)).one()
    interval = timedelta(hours=1) if period == "24h" else timedelta(days=1)
    buckets = [0] * (PERIODS[period] // interval)
    locations, sources, devices, pages = Counter(), Counter(), Counter(), Counter()
    fields = ("city", "region", "country", "timezone", "source", "referrer", "device")
    query = select(PageView.created_at, PageView.url, *(PageView.details[key].as_string() for key in fields))
    for created, url, city, region, country, zone, source, referrer, device in db.session.execute(
            query.where(*scope).execution_options(yield_per=1000)):
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        buckets[(created - start) // interval] += 1
        location = ", ".join(filter(None, (city, region, country)))
        if not location and zone:
            location = "Time zone · " + zone.replace("_", " ")
        locations[location or "Unknown"] += 1
        sources[source or urlsplit(referrer or "").hostname or "Direct or unavailable"] += 1
        devices[device or "Unknown"] += 1
        pages[url.split("://", 1)[-1]] += 1
    series = [(start + index * interval, count) for index, count in enumerate(buckets)]
    peak = max(buckets)
    return dict(totals=(sum(buckets), *totals), series=series, peak=peak, peak_index=buckets.index(peak),
                interval=interval, period=period,
                rankings=[("Locations", locations), ("Traffic sources", sources),
                          ("Top pages", pages), ("Devices", devices)])


def activity():
    now = utcnow()
    workspace = PageView.workspace_id == workspace_key()
    live = db.and_(PageView.visible.is_(True), PageView.last_seen >= now - timedelta(seconds=45))
    online_count = db.session.scalar(select(func.count(func.distinct(PageView.visitor_id))).where(workspace, live))
    views = db.session.execute(select(
        PageView, live.label("online"), Contact.id, Contact.first_name, Contact.last_name, Contact.email
    ).outerjoin(Contact, db.and_(Contact.id == PageView.contact_id, Contact.workspace_id == PageView.workspace_id,
                                 Contact.deleted_at.is_(None))).where(workspace)
        .order_by(live.desc(), PageView.created_at.desc()).limit(60)).all()
    return dict(views=views, online_count=online_count, now=now)


@website_bp.get("/s/website-monitor")
def monitor():
    site = db.session.get(Website, workspace_key())
    if not site:
        insert_once(Website, workspace_id=workspace_key(), token=str(uuid.uuid4()))
        db.session.commit()
        site = db.session.get(Website, workspace_key())
    feed = activity()
    return render_template("website/monitor.html", title="Website Monitor", active="website-monitor",
                           site=site, **feed, **overview(selected_period(), feed["now"]))


@website_bp.get("/s/website-monitor/overview")
def charts():
    return render_template("website/overview.html", **overview(selected_period(), utcnow()))


@website_bp.get("/s/website-monitor/live")
def live():
    return render_template("website/live.html", **activity())
