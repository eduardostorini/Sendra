from datetime import datetime, timedelta, timezone
import re
import uuid
from html import escape
from app.queue_data import record, now as utc_now
from ..emails.mailbox import configured, deliver_via, tracking_base
from ..emails.footer import decorate
from .models import DripMessage
from .calendars import daily_windows, next_open, pacing
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from zoneinfo import ZoneInfo

from flask import current_app
from sqlalchemy import select, func
from sqlalchemy.orm import aliased

from app.extensions import db
from ..contacts.models import Contact, ContactActivity, GlobalSuppression
from ..contacts.company_sync import _contact_domain
from ..contacts.validators import normalize_email
from ..emails.message import clean_text, personalize, recipient_values
from ..segments.models import SegmentAttributes
from ..points.tasks import send_smtp
from ..segments.models import Membership, Segment
from .models import DripSettings, Enrollment, SendingAccount, Sequence
from app.saturation import SaturationService, apply_queue_decision
from ..deliverability import telemetry
from ..deliverability.models import Monitor


def today():
    return datetime.now(ZoneInfo(DripSettings.timezone_name())).date()


def recipients(ids, excluded=(), address=None):
    if isinstance(ids, int):
        ids = [ids]
    rules = []
    if excluded:
        other = aliased(Contact)
        blocked = (select(func.lower(func.trim(other.email)))
                   .join(Membership, Membership.contact_id == other.id)
                   .where(Membership.segment_id.in_(excluded), other.deleted_at.is_(None),
                          other.email.isnot(None)).correlate(None))
        if address:
            blocked = blocked.where(func.lower(func.trim(other.email)) == address.strip().lower())
        rules.append(func.lower(func.trim(Contact.email)).not_in(blocked))

    suppressed = GlobalSuppression.suppresses_contact()
    return (select(Contact.id, Contact.email)
            .join(Membership, Membership.contact_id == Contact.id)
            .join(Segment, Segment.id == Membership.segment_id)
            .where(Segment.id.in_(ids), Segment.workspace_id == Contact.workspace_id,
                   func.trim(Contact.email) != "", *rules,
                   Contact.deleted_at.is_(None),
                   Contact.email.isnot(None), Contact.email_status.notin_(["Invalid", "Bounced"]),
                   Contact.subscription_status.notin_(["Blocked", "Blacklisted", "Unsubscribed", "Manually Unsubscribed"]),
                   ~suppressed).distinct())


def compose(account, step, contact):
    raw, _ = compose_with_thread(account, step, contact, None)
    return raw


def compose_with_thread(account, step, contact, previous, delivery=None, sequence=None):
    extra = db.session.get(SegmentAttributes, contact.id)
    values = recipient_values(contact, extra.attributes if extra else {})
    values["domain"] = _contact_domain(contact.email, contact.company_domain, contact.website)
    message = EmailMessage()
    message["From"] = formataddr((account.sender, account.address))
    message["To"] = normalize_email(contact.email)
    message_id = make_msgid(domain=account.address.rsplit("@", 1)[1])
    if delivery and account.mail_settings.get("provider") == "postal":
        message_id = f"<sendra-drip-{delivery.token}@{account.address.rsplit('@', 1)[1]}>"
    message["Message-ID"] = message_id
    references = []
    if step["subject"]:
        subject = clean_text(personalize(step["subject"], values), 1000)
    else:
        if not previous:
            raise ValueError("Missing previous email")
        subject = previous["subject"]
        if not subject.lower().startswith("re:"):
            subject = "Re: " + subject
        references = previous["references"] + [previous["id"]]
        message["In-Reply-To"] = previous["id"]
        message["References"] = " ".join(references)
    body = personalize(step["body"], values)
    if not subject or not body.strip():
        raise ValueError("Empty personalized email")
    message["Subject"] = subject
    from app.utm import parameters, tag_html, tag_text
    params = parameters(contact.workspace_id, "sequence", sequence.name, sequence.id,
                        step["subject"], step.get("utm_mode")) if sequence else {}
    message.set_content(tag_text(body, params))
    rich = tag_html(step.get("body_html") or "", params)
    if rich:
        safe = {key: escape(str(value)) if value is not None else "" for key, value in values.items()}
        rich = "".join(part if part.startswith("<") else personalize(part, safe)
                       for part in re.split(r"(<[^>]*>)", rich))
    decorate(message, account, contact, values, delivery, rich_body=rich, utm=params)
    return message.as_bytes(), dict(id=message_id, subject=subject, references=references)


def local_now():
    return datetime.now(ZoneInfo(DripSettings.timezone_name()))


def set_slot(sequence, stamp):
    # Scheduling does not change the editable campaign revision.
    db.session.execute(db.update(Sequence).where(Sequence.id == sequence.id).values(next_slot=stamp))


def reserve(day, blocked=()):
    # Serialize reservations across campaigns and workers, then release before SMTP.
    now = local_now()
    instant = now.astimezone(timezone.utc)
    early = db.session.query(Enrollment, SendingAccount).select_from(Enrollment).join(
        Sequence, Enrollment.sequence_id == Sequence.id
    ).join(SendingAccount, SendingAccount.id == Sequence.account_id).filter(
        db.or_(SendingAccount.day.is_(None), SendingAccount.day != day, SendingAccount.used < SendingAccount.daily_limit),
        db.or_(SendingAccount.next_send.is_(None), SendingAccount.next_send <= instant, SendingAccount.day != day),
        ~Sequence.list_id.in_(select(Segment.id).join(Monitor, Monitor.workspace_id == Segment.workspace_id).where(Monitor.paused)),
        Sequence.status == "Active", Enrollment.status == "Pending", Enrollment.due <= day,
        db.or_(Sequence.next_slot.is_(None), Sequence.next_slot <= instant),
        db.or_(Enrollment.scheduled_at.is_(None), Enrollment.scheduled_at <= instant)
    ).order_by(Sequence.next_slot.asc().nullsfirst(), Enrollment.due, Enrollment.step.desc(), Enrollment.sequence_id, Enrollment.contact_id)
    if blocked:
        early = early.filter(~SendingAccount.id.in_(blocked))
    row = early.with_for_update(skip_locked=True).first()
    if not row:
        db.session.rollback()
        return None
    job, account = row
    sequence = db.session.get(Sequence, job.sequence_id)
    contact = db.session.get(Contact, job.contact_id)
    ids = set(sequence.list_ids + sequence.exclude_ids)
    owner = db.session.get(Segment, sequence.list_id)
    ready = owner and db.session.scalar(select(func.count()).select_from(Segment).where(
        Segment.id.in_(ids), Segment.status == "Ready", Segment.workspace_id == owner.workspace_id)) == len(ids)
    if not ready:
        sequence.status = "Paused"
        db.session.commit()
        return False
    calendar = sequence.calendar
    if sequence.calendar_id and (not calendar or calendar.workspace_id != owner.workspace_id):
        sequence.status = "Paused"
        db.session.commit()
        return False
    week = calendar.windows if calendar else None
    if calendar and (sequence.audience or {}).get("calendar_zone"):
        now = now.astimezone(ZoneInfo(sequence.audience["calendar_zone"]))
    opening = next_open(week, now)
    if opening > now:
        set_slot(sequence, opening.astimezone(timezone.utc))
        db.session.commit()
        return False
    windows = daily_windows(week, now.date(), now.tzinfo)
    eligible = db.session.scalar(recipients(
        sequence.list_ids, sequence.exclude_ids, job.address).where(Contact.id == job.contact_id))
    if (not eligible or not contact or contact.email != job.address
            or ((sequence.audience or {}).get("stop_conversion") and contact.lifecycle_status=="Customer")
            or GlobalSuppression.matches(job.address)
            or contact.subscription_status in ("Blocked", "Blacklisted", "Unsubscribed", "Manually Unsubscribed")):
        job.status = "Skipped"
        job.finished_at = utc_now()
        owner = db.session.get(Segment, sequence.list_id)
        if owner:
            record(owner.workspace_id, job, "CANCELLED", "Recipient ineligible")
        db.session.commit()
        return False
    if not configured(account):
        db.session.rollback()
        return account.id
    try:
        delivery = None
        tracking = sequence.tracking
        if not tracking_base(account):
            tracking = dict(track_opens=False, track_clicks=False)
        if any(tracking.values()) or (account.mail_settings or {}).get("provider") == "postal":
            delivery = DripMessage(token=uuid.uuid4().hex, sequence_id=sequence.id, contact_id=contact.id, links=[], **tracking)
        raw, thread = compose_with_thread(account, sequence.steps[job.step], contact, job.thread, delivery, sequence)
        if delivery:
            db.session.add(delivery)
    except ValueError:
        job.status = "Failed"
        job.finished_at = utc_now()
        job.last_error = "Invalid message"
        record(contact.workspace_id, job, "FAILED", job.last_error)
        db.session.commit()
        return False
    service = SaturationService(contact.workspace_id)
    pressure = service.reserve(contact, f"drip:{sequence.id}:{contact.id}:{job.step}:{job.queued_at}",
        job.scheduled_at, campaign=f"drip:{sequence.id}", segment=sequence.list_id,
        seller=account.address, message_id=delivery.token if delivery else "", kind="followup" if job.step else "prospecting")
    if apply_queue_decision(pressure, contact.workspace_id, job):
        if delivery:
            db.session.expunge(delivery)
        db.session.commit()
        return False
    used = account.used if account.day == day else 0
    quota = account.daily_limit - used
    # Count only today's pending steps, bounded by the shared daily quota.
    due = select(Enrollment.contact_id).where(
        Enrollment.sequence_id == sequence.id, Enrollment.due <= day, Enrollment.status == "Pending",
        db.or_(Enrollment.scheduled_at.is_(None), Enrollment.scheduled_at < windows[-1][1].astimezone(timezone.utc))
    ).limit(quota).subquery()
    pending = db.session.scalar(select(func.count()).select_from(due))
    slot = pacing(windows, now, pending, quota, account.daily_limit)
    set_slot(sequence, slot)
    account.used = used + 1
    account.day = day
    # Shared senders also need a gap across simultaneous drip campaigns.
    open_seconds = sum(end.timestamp() - start.timestamp() for start, end in windows)
    close = next(end for start, end in windows if start <= now < end)
    account.next_send = min(close.astimezone(timezone.utc),
                            instant + timedelta(seconds=max(1, open_seconds / account.daily_limit)))
    job.status = "Sending"
    job.started_at = utc_now()
    job.attempts += 1
    job.last_error = None
    job.event_token = delivery.token if delivery else uuid.uuid4().hex
    record(contact.workspace_id, job, "SENDING", f"{sequence.name} · Step {job.step + 1}")
    key = (job.sequence_id, job.contact_id)
    db.session.commit()
    return key, raw, thread, account, contact.workspace_id, job.event_token, pressure.token


def finish_sequences():
    unfinished = select(Enrollment.contact_id).where(
        Enrollment.sequence_id == Sequence.id,
        Enrollment.status.in_(["Pending", "Sending", "Paused"]),
    ).exists()
    Sequence.query.filter(Sequence.status.in_(["Active", "Paused"]), ~unfinished).update(
        {Sequence.status: "Completed", Sequence.revision: Sequence.revision + 1}, synchronize_session=False
    )
    db.session.commit()


def dispatch(reply_blocked=None):
    if not current_app.config.get("SMTP_HOST") and not any(a.outgoing_service for a in SendingAccount.available()):
        return
    from .inbox import sync_replies
    blocked = sync_replies() if reply_blocked is None else list(reply_blocked)
    for _ in range(100):
        day = today()
        reservation = reserve(day, blocked)
        if reservation is None:
            break
        if type(reservation) is int:
            blocked.append(reservation)
            continue
        if not reservation:
            continue
        key, raw, thread, account, workspace, token, pressure_token = reservation
        try:
            telemetry.begin(workspace, token, account.address, db.session.get(Enrollment, key).address,
                            account, db.session.get(Sequence, key[0]).name)
            deliver_via(raw, account, send_smtp)
            SaturationService.complete(pressure_token, True)
            telemetry.finish(token)
        except Exception as exc:
            db.session.rollback()
            SaturationService.complete(pressure_token, False)
            telemetry.finish(token, exc)
            current_app.logger.warning("Drip campaign %s failed (%s)", key[0], type(exc).__name__)
            db.session.rollback()
            failed = db.session.get(Enrollment, key, with_for_update=True)
            if failed and failed.status == "Sending":
                failed.status = "Failed"
                failed.finished_at = utc_now()
                failed.last_error = type(exc).__name__
                record(workspace, failed, "FAILED", failed.last_error)
            db.session.commit()
            continue
        job = db.session.get(Enrollment, key)
        if not job or job.status != "Sending" or job.event_token != token:
            continue
        sequence = db.session.get(Sequence, job.sequence_id)
        db.session.add(ContactActivity(
            contact_id=job.contact_id, type="email_sent", source="Drip Campaign",
            description=f"{sequence.name} · Day {sequence.steps[job.step]['day']}",
            metadata_json={"email": sequence.name, "event_id": f"drip:{sequence.id}:{job.contact_id}:{job.step}"}
        ))
        if account.mail_settings and account.mail_settings.get("imap_host"):
            history = (job.thread or {}).get("sent_ids", [])
            thread["sent_ids"] = [*history, thread["id"]]
        job.thread = thread
        job.finished_at = utc_now()
        record(workspace, job, "SENT", f"{sequence.name} · Step {job.step + 1}")
        job.step += 1
        if job.step == len(sequence.steps):
            job.status = "Completed"
        else:
            gap = sequence.steps[job.step]["day"] - sequence.steps[job.step - 1]["day"]
            job.due = day + timedelta(days=gap)
            job.status = "Pending"
            job.scheduled_at = None
            job.queued_at = utc_now()
            job.started_at = job.finished_at = None
            job.attempts = 0
            job.event_token = None
            record(workspace, job, "DRIP", f"Step {job.step + 1} due {job.due}")
        db.session.commit()
        from app.queue_data import notify
        notify(workspace)
    finish_sequences()
