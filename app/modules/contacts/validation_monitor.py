from datetime import timedelta
from uuid import uuid4

from celery import shared_task
from redis.exceptions import RedisError
from sqlalchemy import any_, cast, literal, String
from sqlalchemy.dialects.postgresql import ARRAY
from app.queue_data import broker

from flask import Blueprint, flash, make_response, redirect, render_template, request, url_for
from kombu.exceptions import OperationalError
from sqlalchemy import case, func, select

from app.extensions import db, workspace_key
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


def current_checks(now, workspace_id=None):
    # Rechecks replace the previous result in the monitor, as on the contact profile.
    activity = ContactActivity
    latest = select(func.max(activity.id).label("event_id")).where(
        activity.type == "email_validation"
    ).group_by(activity.contact_id).subquery()
    state = activity.metadata_json["state"].as_string()
    status = case(
        (Contact.email_status.in_(['Valid', 'Bounced']), Contact.email_status),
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
    ).where(Contact.workspace_id == (workspace_id or workspace_key()), Contact.deleted_at.is_(None), Contact.email.isnot(None)).subquery()


def filtered_checks(checks, status, term):
    rows = select(checks)
    if status:
        rows = rows.where(checks.status == status)
    if term:
        rows = rows.where(checks.email.icontains(term, autoescape=True))
    return rows


def queue_checks(ids, eligible, maximum, report=None):
    """Recheck locked contacts, then publish the committed events in small batches."""
    if db.engine.dialect.name == "postgresql":
        # One server-side pass over the latest validation state for the locked IDs.
        rows = select(
            eligible.c.id, literal("email_validation"), literal("Sendra Worker"),
            literal("Email validation queued"),
            func.json_build_object(literal("state"), literal("Queued"), literal("email"), eligible.c.email),
            literal(utcnow())
        ).where(eligible.c.id == any_(cast(ids, ARRAY(String))))
        stmt = ContactActivity.__table__.insert().from_select(
            ["contact_id", "type", "source", "description", "metadata_json", "created_at"], rows
        ).returning(ContactActivity.id)
        events = db.session.scalars(stmt).all()
        if len(events) > maximum:
            db.session.rollback()
            return None
    else:
        events = insert_checks(ids, eligible, maximum)
        if events is None:
            return None
    return publish_checks(events, report)


def insert_checks(ids, eligible, maximum):
    events = []
    queued_at = utcnow()
    for offset in range(0, len(ids), DB_BATCH_SIZE):
        group = select(eligible.c.id, eligible.c.email).where(
            eligible.c.id.in_(ids[offset:offset + DB_BATCH_SIZE]))
        records = [dict(contact_id=row.id, created_at=queued_at, type="email_validation", source="Sendra Worker",
                        description="Email validation queued", metadata_json={"state": "Queued", "email": row.email})
                   for row in db.session.execute(group)]
        if len(events) + len(records) > maximum:
            db.session.rollback()
            return None
        if records:
            insert = db.insert(ContactActivity).returning(ContactActivity.id)
            events.extend(db.session.scalars(insert, records).all())
    return events


def publish_checks(events, report):
    db.session.commit()
    for offset in range(0, len(events), BATCH_SIZE):
        if report and offset % 2500 == 0:
            report(offset, len(events))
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
            return offset, False
    return len(events), True


def automatic_checks(key, now):
    checks = current_checks(now, key).c
    # The monitor also classifies expired Queued and Checking jobs as inconclusive.
    retry = db.and_(checks.status == "Inconclusive", db.or_(
        checks.state.in_(BUSY), checks.created_at.is_(None),
        checks.created_at <= now - timedelta(hours=24)))
    return select(checks.id, checks.email).where(
        db.or_(checks.status == "Unverified", retry)).subquery()


def schedule_checks(key):
    scope = automatic_checks(key, utcnow())
    locked = (select(Contact.id).join(scope, Contact.id == scope.c.id).order_by(Contact.created_at, Contact.id)
              .limit(500).with_for_update(of=Contact, skip_locked=True))
    ids = db.session.scalars(locked).all()
    if not ids:
        db.session.rollback()
        return 0
    submitted, available = queue_checks(ids, automatic_checks(key, utcnow()), len(ids))
    if not available:
        raise OperationalError("Could not queue automatic email checks.")
    return submitted


def prepare_checks(key, status, term, maximum, report):
    checks = current_checks(utcnow(), key).c
    scope = filtered_checks(checks, status, term).where(checks.status.not_in((*BUSY, 'Valid', 'Bounced'))).subquery()
    locked = (select(Contact.id).join(scope, Contact.id == scope.c.id)
              .order_by(Contact.id).limit(maximum + 1).with_for_update(of=Contact, skip_locked=True))
    ids = db.session.scalars(locked).all()
    if not ids:
        db.session.rollback()
        return "No matching emails are available for validation."
    if len(ids) > maximum:
        db.session.rollback()
        return "More emails now match this filter. Review the new count and try again."
    checks = current_checks(utcnow(), key).c
    eligible = filtered_checks(checks, status, term).where(checks.status.not_in((*BUSY, 'Valid', 'Bounced'))).subquery()
    submitted, available = queue_checks(ids, eligible, maximum, report)
    if not available:
        return f"Queue unavailable. {submitted:,} submitted. Retry the remaining emails."
    return f"Queued {submitted:,} email checks."


def job_keys(key):
    return f"validation:preparing:{key}", f"validation:message:{key}"


@shared_task(ignore_result=True, queue="imports")
def prepare_validation(key, status, term, maximum, token):
    cache = broker()
    lock, message = job_keys(key)
    if cache.get(lock) != token.encode():
        return

    def report(sent, total):
        try:
            cache.set(message, f"Submitting email checks: {sent:,} / {total:,}", ex=120)
        except RedisError:
            pass  # A progress update must never interrupt publishing committed events.

    result = "Could not prepare checks. Review the queue before retrying."
    try:
        result = prepare_checks(key, status, term, maximum, report)
    finally:
        cache.eval("""
            if redis.call('get', KEYS[1]) == ARGV[1] then
                redis.call('set', KEYS[2], ARGV[2], 'EX', 120)
                redis.call('del', KEYS[1])
            end
        """, 2, lock, message, token, result)


@monitor_bp.post("/start")
def start():
    status = request.form.get("status", "").strip()[:40]
    term = request.form.get("q", "").strip()[:320]
    target = url_for("validation_monitor.dashboard", status=status, q=term)
    maximum = request.form.get("count", 0, type=int)
    if status in BUSY or not 0 < maximum <= 2147483647:
        return redirect(target, 303)
    key = workspace_key()
    lock, message = job_keys(key)
    token = uuid4().hex
    try:
        cache = broker()
        if cache.set(lock, token, nx=True, ex=3600):
            try:
                cache.set(message, "Preparing email checks in the background…", ex=3600)
                prepare_validation.apply_async(args=(key, status, term, maximum, token),
                                               retry=False, expires=3300)
            except (OperationalError, RedisError, OSError):
                cache.delete(lock, message)
                raise
        else:
            flash("A validation request is already being prepared.", "info")
    except (OperationalError, RedisError, OSError):
        flash("Queue unavailable. Please try again.", "error")
    return redirect(target, 303)


def preparation_status():
    try:
        running, message = broker().mget(job_keys(workspace_key()))
        return bool(running), message.decode() if message else ""
    except RedisError:
        return False, "Could not refresh the validation queue."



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
    preparing, preparation = preparation_status()
    response = make_response(render_template(
        template, preparing=preparing, preparation=preparation, title="Email Validation", active="settings", now=now, states=options,
        counts=counts, total=total, rows=db.session.execute(rows).all(), matches=matches,
        page=page, pages=pages, term=term, status=status, eligible=eligible,
    ))
    response.cache_control.no_store = True
    response.vary.add("X-Validation-Refresh")
    return response
