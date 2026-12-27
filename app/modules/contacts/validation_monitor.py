from flask import Blueprint, flash, make_response, redirect, render_template, request, url_for
from kombu.exceptions import OperationalError
from sqlalchemy import case, func, select

from app.extensions import db
from .email_validation import CHECK_TIMEOUT, QUEUE_TIMEOUT
from .models import Contact, ContactActivity, utcnow
from .tasks import validate_email_batch


monitor_bp = Blueprint("validation_monitor", __name__, url_prefix="/s/settings/email-validation",
                       template_folder="templates")
BUSY = ("Queued", "Checking")
BATCH_SIZE = 50
DB_BATCH_SIZE = 5000
STATES = ("Queued", "Checking", "Valid", "Bounced", "Inconclusive", "Unverified")
PAGE_SIZE = 25


def current_checks(now):
    # Rechecks replace the previous result in the monitor, as on the contact profile.
    activity = ContactActivity
    latest = select(func.max(activity.id).label("event_id")).where(
        activity.type == "email_validation"
    ).group_by(activity.contact_id).subquery()
    state = activity.metadata_json["state"].as_string()
    status = case(
        (db.and_(state == "Queued", activity.created_at > now - QUEUE_TIMEOUT), "Queued"),
        (db.and_(state == "Checking", activity.created_at > now - CHECK_TIMEOUT), "Checking"),
        (state.in_(("Queued", "Checking", "Inconclusive")), "Inconclusive"),
        else_=Contact.email_status
    ).label("status")
    return select(
        Contact.id, Contact.email, Contact.first_name, Contact.last_name, status,
        activity.created_at, state.label("state"), activity.metadata_json["reason"].as_string().label("reason")
    ).select_from(Contact).outerjoin(
        latest.join(activity, latest.c.event_id == activity.id), Contact.id == activity.contact_id
    ).where(Contact.workspace_id == "default", Contact.deleted_at.is_(None)).subquery()


def filtered_checks(checks, status, term):
    rows = select(checks)
    if status:
        rows = rows.where(checks.status == status)
    if term:
        rows = rows.where(checks.email.icontains(term, autoescape=True))
    return rows


@monitor_bp.post("/start")
def start():
    status = request.form["status"].strip()
    term = request.form["q"].strip()[:320]
    target = url_for("validation_monitor.dashboard", status=status, q=term)
    if status in BUSY:
        return redirect(target, 303)
    # Lock matching contacts in a consistent order, then recheck the latest state
    # after any concurrent profile or monitor submission has committed.
    checks = current_checks(utcnow()).c
    scope = filtered_checks(checks, status, term).where(checks.status.not_in(BUSY)).subquery()
    locked = select(Contact.id).join(scope, Contact.id == scope.c.id).order_by(Contact.id).with_for_update(of=Contact)
    ids = db.session.scalars(locked).all()
    if not ids:
        flash("No matching emails are available for validation.", "info")
        return redirect(target, 303)
    checks = current_checks(utcnow()).c
    eligible = filtered_checks(checks, status, term).where(checks.status.not_in(BUSY))
    maximum = request.form.get("count", 0, type=int)
    events = []
    for offset in range(0, len(ids), DB_BATCH_SIZE):
        group = eligible.where(checks.id.in_(ids[offset:offset + DB_BATCH_SIZE]))
        records = [dict(contact_id=row.id, type="email_validation", source="Sendra Worker",
                        description="Email validation queued", metadata_json={"state": "Queued", "email": row.email})
                   for row in db.session.execute(group)]
        if len(events) + len(records) > maximum:
            db.session.rollback()
            flash("More emails now match this filter. Review the new count and try again.", "error")
            return redirect(target, 303)
        if records:
            insert = db.insert(ContactActivity).returning(ContactActivity.id)
            events.extend(db.session.scalars(insert, records).all())
    db.session.commit()
    for offset in range(0, len(events), BATCH_SIZE):
        try:
            validate_email_batch.apply_async(args=(events[offset:offset + BATCH_SIZE],), retry=False)
        except OperationalError:
            for index in range(offset, len(events), 1000):
                db.session.execute(db.update(ContactActivity).where(
                    ContactActivity.id.in_(events[index:index + 1000]),
                    ContactActivity.metadata_json["state"].as_string() == "Queued"
                ).values(metadata_json={"state": "Inconclusive", "reason": "Queue unavailable. Please retry."},
                         description="Email validation could not be queued."))
            db.session.commit()
            flash(f"Queue unavailable. {offset:,} submitted. Retry the remaining emails.", "error")
            return redirect(target, 303)
    flash(f"Queued {len(events):,} email checks.", "success")
    return redirect(target, 303)


@monitor_bp.get("")
def dashboard():
    now = utcnow()
    checks = current_checks(now).c
    counts = dict(db.session.execute(select(checks.status, func.count()).group_by(checks.status)).all())
    total = sum(counts.values())
    options = list(STATES) + sorted(set(counts) - set(STATES))
    status = request.args.get("status", "")
    if status not in options:
        status = ""
    term = request.args.get("q", "").strip()[:320]
    rows = filtered_checks(checks, status, term)
    if term:
        grouped = rows.subquery().c
        filtered = dict(db.session.execute(select(grouped.status, func.count()).group_by(grouped.status)).all())
    else:
        filtered = {status: counts.get(status, 0)} if status else counts
    matches = sum(filtered.values())
    eligible = sum(count for key, count in filtered.items() if key not in BUSY)
    pages = max(1, (matches + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(pages, max(1, request.args.get("page", 1, type=int)))
    rows = rows.order_by((checks.status == "Checking").desc(), checks.created_at.desc().nullslast(),
                         checks.email, checks.id).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)
    template = "contacts/_monitor_results.html" if request.headers.get("X-Validation-Refresh") else "contacts/monitor.html"
    response = make_response(render_template(
        template, title="Email Validation", active="settings", now=now, states=options,
        counts=counts, total=total, rows=db.session.execute(rows).all(), matches=matches,
        page=page, pages=pages, term=term, status=status, eligible=eligible,
    ))
    response.cache_control.no_store = True
    response.vary.add("X-Validation-Refresh")
    return response
