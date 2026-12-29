"""Deliver external point actions after the triggering transaction commits."""

import json
import smtplib
import ssl
from email import policy
from email.parser import BytesParser
from http.client import HTTPSConnection
from urllib.parse import urlsplit

from celery import shared_task
from flask import current_app

from app.extensions import db
from app.saturation import SaturationService

from ..contacts.models import Contact, ContactActivity
from ..emails.message import message_file
from ..emails.models import EmailDraft
from ..segments.models import SegmentAttributes
from .models import PointRun, PointTrigger


def configured(action):
    config = current_app.config
    if action == "plugin.leadpush":
        return bool(config.get("POINTS_WEBHOOK_URL"))
    return bool(config.get("SMTP_HOST"))


def dispatch(job_id):
    try:
        deliver_trigger.apply_async(args=(job_id,), retry=False)
    except Exception:
        # The durable job is visible and can be submitted again from the run log.
        current_app.logger.exception("Point action %s could not reach the worker", job_id)
        mark_queue_failure(job_id)


def mark_queue_failure(job_id):
    # Called from after_commit, where the originating session cannot issue SQL.
    with db.engine.begin() as connection:
        connection.execute(
            db.update(PointRun)
            .where(PointRun.id == job_id, PointRun.status == "Queued")
            .values(status="Failed", detail="Queue unavailable. Retry from Points.")
        )


def push_contact(job, contact, attributes):
    config = current_app.config
    url = urlsplit(config["POINTS_WEBHOOK_URL"])
    if url.scheme != "https" or not url.hostname or url.username:
        raise ValueError("Set an HTTPS integration URL.")
    payload = {
        "id": contact.id,
        "email": contact.email,
        "first_name": contact.first_name,
        "last_name": contact.last_name,
        "company_name": contact.company_name,
        "points": attributes.get("points"),
        "trigger": job.name,
        "run_id": job.id,
    }
    headers = {"Content-Type": "application/json", "Idempotency-Key": f"sendra-points-{job.id}"}
    if config.get("POINTS_WEBHOOK_TOKEN"):
        headers["Authorization"] = "Bearer " + config["POINTS_WEBHOOK_TOKEN"]
    connection = HTTPSConnection(url.hostname, url.port, timeout=12)
    try:
        path = (url.path or "/") + ("?" + url.query if url.query else "")
        connection.request("POST", path, json.dumps(payload).encode(), headers)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise ValueError(f"Integration returned HTTP {response.status}.")
    finally:
        connection.close()


def deliver_mail(job, contact, attributes):
    draft = EmailDraft.query.filter_by(id=int(job.target), workspace_id=contact.workspace_id,
                                       is_campaign=False).first()
    if not draft:
        raise ValueError("The selected email no longer exists.")
    raw = message_file(draft, contact, attributes, user_address=job.recipient or None)
    if job.action != "email.send":
        send_smtp(raw)
        return draft.internal_name
    decision = SaturationService(contact.workspace_id).reserve(contact, f"points:{job.id}",
        campaign=f"points:{job.trigger_id}", seller=draft.from_address)
    if not decision.allowed:
        job.status, job.detail = "Skipped", decision.reason
        if decision.action == "delay":
            job.status = "Queued"
            db.session.commit()
            deliver_trigger.apply_async(args=(job.id,), eta=decision.due)
        return None
    db.session.commit()
    try:
        send_smtp(raw)
    except Exception:
        db.session.rollback()
        SaturationService.complete(decision.token, False)
        db.session.commit()
        raise
    SaturationService.complete(decision.token, True)
    return draft.internal_name


def send_smtp(raw):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    config = current_app.config
    security = config["SMTP_SECURITY"].lower()
    if security not in ("ssl", "starttls", "plain"):
        raise ValueError("Choose ssl, starttls or plain for SMTP_SECURITY.")
    server = smtplib.SMTP_SSL if security == "ssl" else smtplib.SMTP
    with server(config["SMTP_HOST"], int(config["SMTP_PORT"]), timeout=20) as smtp:
        if security == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if config["SMTP_USERNAME"]:
            smtp.login(config["SMTP_USERNAME"], config["SMTP_PASSWORD"])
        refused = smtp.send_message(message)
        if message["To"].addresses[0].addr_spec in refused:
            raise ValueError("SMTP rejected the recipient.")


@shared_task(ignore_result=True)
def deliver_trigger(job_id):
    claim = db.update(PointRun).where(PointRun.id == job_id, PointRun.status == "Queued")
    claimed = db.session.execute(claim.values(status="Sending"))
    db.session.commit()
    if not claimed.rowcount:
        return
    job = db.session.get(PointRun, job_id)
    contact = db.session.get(Contact, job.contact_id)
    try:
        trigger = db.session.get(PointTrigger, job.trigger_id) if job.trigger_id else None
        if not trigger or not trigger.enabled:
            raise ValueError("Trigger paused or deleted.")
        if not contact or contact.deleted_at:
            raise ValueError("Contact unavailable.")
        extra = db.session.get(SegmentAttributes, contact.id)
        attributes = extra.attributes if extra else {}
        if job.action == "plugin.leadpush":
            push_contact(job, contact, attributes)
            job.status, job.detail = "Delivered", "Integration accepted the contact."
        else:
            title = deliver_mail(job, contact, attributes)
            if title is None:
                db.session.commit()
                return
            job.status, job.detail = "Sent", title
            if job.action == "email.send":
                db.session.add(
                    ContactActivity(
                        contact_id=contact.id,
                        type="email_sent",
                        description=f"Email sent: {title}",
                        source="Points",
                        metadata_json={"email": title, "event_id": f"point-run:{job.id}"},
                    )
                )
    except Exception as error:  # noqa: BLE001 - Persist a terminal outcome for every delivery error.
        db.session.rollback()
        job = db.session.get(PointRun, job_id)
        job.status = "Failed"
        job.detail = (
            str(error)[:450]
            if isinstance(error, ValueError)
            else "Delivery failed. Check the worker and connection."
        )
        current_app.logger.warning("Point action %s failed (%s)", job_id, type(error).__name__)
    db.session.add(
        ContactActivity(
            contact_id=job.contact_id,
            type="point_trigger",
            source="Points",
            description=f"{job.name}: {job.status}. {job.detail}"[:500],
        )
    )
    db.session.commit()
