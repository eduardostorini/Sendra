from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from zoneinfo import ZoneInfo

from flask import current_app
from sqlalchemy import select

from app.extensions import db
from ..contacts.models import Contact, ContactActivity, GlobalSuppression
from ..contacts.validators import normalize_email
from ..emails.message import clean_text, personalize, recipient_values
from ..segments.models import SegmentAttributes
from ..points.tasks import send_smtp
from ..segments.models import Membership, Segment
from .models import DripSettings, Enrollment, SendingAccount, Sequence


def today():
    return datetime.now(ZoneInfo(DripSettings.timezone_name())).date()


def recipients(segment_id):
    suppressed = GlobalSuppression.suppresses_contact()
    return (select(Contact.id, Contact.email)
            .join(Membership, Membership.contact_id == Contact.id)
            .join(Segment, Segment.id == Membership.segment_id)
            .where(Segment.id == segment_id, Segment.workspace_id == Contact.workspace_id,
                   Contact.deleted_at.is_(None),
                   Contact.email_status.notin_(["Invalid", "Bounced"]),
                   Contact.subscription_status.notin_(["Blocked", "Blacklisted", "Unsubscribed", "Manually Unsubscribed"]),
                   ~suppressed))


def compose(account, step, contact):
    raw, _ = compose_with_thread(account, step, contact, None)
    return raw


def compose_with_thread(account, step, contact, previous):
    extra = db.session.get(SegmentAttributes, contact.id)
    values = recipient_values(contact, extra.attributes if extra else {})
    message = EmailMessage()
    message["From"] = formataddr((account.sender, account.address))
    message["To"] = normalize_email(contact.email)
    message_id = make_msgid(domain=account.address.rsplit("@", 1)[1])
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
    message.set_content(body)
    return message.as_bytes(), dict(id=message_id, subject=subject, references=references)


def reserve(day):
    # Serialize reservations across campaigns and workers, then release before SMTP.
    early = db.session.query(Enrollment, SendingAccount).select_from(Enrollment).join(
        Sequence, Enrollment.sequence_id == Sequence.id
    ).join(SendingAccount, SendingAccount.id == Sequence.account_id).filter(
        db.or_(SendingAccount.day.is_(None), SendingAccount.day != day, SendingAccount.used < SendingAccount.daily_limit),
        Sequence.status == "Active", Enrollment.status == "Pending", Enrollment.due <= day
    ).order_by(Enrollment.due, Enrollment.step.desc(), Enrollment.sequence_id, Enrollment.contact_id)
    row = early.with_for_update().first()
    if not row:
        db.session.rollback()
        return None
    job, account = row
    sequence = db.session.get(Sequence, job.sequence_id)
    contact = db.session.get(Contact, job.contact_id)
    eligible = db.session.scalar(recipients(sequence.list_id).where(Contact.id == job.contact_id))
    if not eligible or not contact or contact.email != job.address:
        job.status = "Skipped"
        db.session.commit()
        return False
    try:
        raw, thread = compose_with_thread(account, sequence.steps[job.step], contact, job.thread)
    except ValueError:
        job.status = "Failed"
        db.session.commit()
        return False
    account.used = account.used + 1 if account.day == day else 1
    account.day = day
    job.status = "Sending"
    key = (job.sequence_id, job.contact_id)
    db.session.commit()
    return key, raw, thread


def finish_sequences():
    unfinished = select(Enrollment.contact_id).where(
        Enrollment.sequence_id == Sequence.id,
        Enrollment.status.in_(["Pending", "Sending"]),
    ).exists()
    Sequence.query.filter(Sequence.status.in_(["Active", "Paused"]), ~unfinished).update(
        {Sequence.status: "Completed", Sequence.revision: Sequence.revision + 1}, synchronize_session=False
    )
    db.session.commit()


def dispatch():
    if not current_app.config.get("SMTP_HOST"):
        return
    for _ in range(100):
        day = today()
        reservation = reserve(day)
        if reservation is None:
            break
        if not reservation:
            continue
        key, raw, thread = reservation
        try:
            send_smtp(raw)
        except Exception as exc:
            current_app.logger.warning("Drip campaign %s failed (%s)", key[0], type(exc).__name__)
            db.session.rollback()
            Enrollment.query.filter_by(sequence_id=key[0], contact_id=key[1]).update({"status": "Failed"})
            db.session.commit()
            continue
        job = db.session.get(Enrollment, key)
        if not job:
            continue
        sequence = db.session.get(Sequence, job.sequence_id)
        db.session.add(ContactActivity(
            contact_id=job.contact_id, type="email_sent", source="Drip Campaign",
            description=f"{sequence.name} · Day {sequence.steps[job.step]['day']}",
            metadata_json={"email": sequence.name, "event_id": f"drip:{sequence.id}:{job.contact_id}:{job.step}"}
        ))
        job.thread = thread
        job.step += 1
        if job.step == len(sequence.steps):
            job.status = "Completed"
        else:
            gap = sequence.steps[job.step]["day"] - sequence.steps[job.step - 1]["day"]
            job.due = day + timedelta(days=gap)
            job.status = "Pending"
        db.session.commit()
    finish_sequences()
