import hashlib
import uuid

from celery import shared_task
from flask import current_app, jsonify
from sqlalchemy import select

from app.extensions import db, workspace_key
from ..contacts.models import Contact, ContactActivity, GlobalSuppression
from ..contacts.custom_fields import definitions
from ..points.tasks import send_smtp
from ..segments.models import Membership, Segment, SegmentAttributes
from .message import message_file
from .models import CampaignDelivery, EmailDraft


def available_lists():
    return Segment.query.filter_by(workspace_id=workspace_key(), status="Ready").order_by(Segment.name)


def audience(draft, segment):
    suppressed = GlobalSuppression.suppresses_contact()
    query = select(Contact.id, Contact.email).join(
        Membership, Membership.contact_id == Contact.id
    ).where(
        Membership.segment_id == segment.id,
        Contact.workspace_id == draft.workspace_id,
        Contact.deleted_at.is_(None),
        Contact.email_status.notin_(["Invalid", "Bounced"]),
        Contact.subscription_status.notin_(["Blocked", "Blacklisted"]),
        ~suppressed,
        ~select(CampaignDelivery.contact_id).where(
            CampaignDelivery.campaign_id == draft.id,
            CampaignDelivery.contact_id == Contact.id,
            CampaignDelivery.status != "Failed",
        ).exists(),
    )
    if not draft.include_unsubscribed:
        query = query.where(Contact.subscription_status.notin_(["Unsubscribed", "Manually Unsubscribed"]))
    return db.session.execute(query.order_by(Contact.id)).all()


def send_test(draft, address):
    if not draft.subject or not draft.from_address:
        return jsonify(error="Enter a subject and From address before sending."), 400
    if not current_app.config.get("SMTP_HOST"):
        return jsonify(error="Configure SMTP_HOST on the web server to send a test email."), 503
    try:
        raw = message_file(draft, user_address=address)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    db.session.rollback()
    try:
        send_smtp(raw)
    except Exception as error:
        current_app.logger.warning("Test email failed (%s)", type(error).__name__)
        return jsonify(error="Could not send the test email. Check SMTP settings and the address."), 502
    return jsonify(sent=address)


def send_list(draft, segment, confirmation):
    recipients = audience(draft, segment)
    signature = hashlib.sha256(str((draft.id, draft.revision, segment.id, recipients)).encode()).hexdigest()
    problems = []
    if not recipients:
        problems.append("No eligible contacts left in this list.")
    if not draft.subject or not draft.from_address:
        problems.append("Enter a subject and From address before sending.")
    if not current_app.config.get("SMTP_HOST"):
        problems.append("Configure SMTP_HOST on the web server and worker to send email.")
    problem = " ".join(problems)
    if confirmation is None:
        return jsonify(count=len(recipients), confirmation=signature, problem=problem)
    if problem:
        return jsonify(error=problem), 400
    if confirmation != signature:
        return jsonify(error="The recipient list changed. Review the count again."), 409

    batch = str(uuid.uuid4())
    CampaignDelivery.query.filter_by(campaign_id=draft.id, status="Failed").filter(
        CampaignDelivery.contact_id.in_([key for key, _ in recipients])
    ).delete()
    db.session.execute(db.insert(CampaignDelivery), [
        dict(campaign_id=draft.id, contact_id=key, address=email, revision=draft.revision,
             segment_id=segment.id, status="Queued", batch=batch)
        for key, email in recipients
    ])
    db.session.commit()
    try:
        deliver_list.delay(batch)
    except Exception:
        CampaignDelivery.query.filter_by(batch=batch, status="Queued").update({"status": "Failed"})
        db.session.commit()
        return jsonify(error="Could not queue delivery. Check Redis and reopen the list."), 503
    return jsonify(queued=len(recipients)), 202


@shared_task(ignore_result=True)
def deliver_list(batch):
    keys = db.session.execute(select(CampaignDelivery.campaign_id, CampaignDelivery.contact_id)
                              .where(CampaignDelivery.batch == batch, CampaignDelivery.status == "Queued")).all()
    workspace_fields = {}
    for campaign_id, contact_id in keys:
        job = CampaignDelivery.query.filter_by(campaign_id=campaign_id, contact_id=contact_id,
                                                batch=batch, status="Queued").with_for_update().first()
        if not job:
            db.session.rollback()
            continue
        job.status = "Sending"
        db.session.commit()
        try:
            draft = db.session.get(EmailDraft, campaign_id)
            contact = db.session.get(Contact, contact_id)
            if not draft or not draft.is_campaign or draft.revision != job.revision:
                raise ValueError("Campaign changed")
            if (not contact or contact.deleted_at or contact.workspace_id != draft.workspace_id
                    or contact.email != job.address or not db.session.get(Membership, (job.segment_id, contact_id))):
                raise ValueError("Recipient changed")
            extra = db.session.get(SegmentAttributes, contact_id)
            if draft.workspace_id not in workspace_fields:
                workspace_fields[draft.workspace_id] = definitions(draft.workspace_id)
            send_smtp(message_file(draft, contact, extra.attributes if extra else {},
                                   custom_keys=workspace_fields[draft.workspace_id]))
        except Exception as error:
            db.session.rollback()
            current_app.logger.warning("Campaign %s delivery failed (%s)", campaign_id, type(error).__name__)
            CampaignDelivery.query.filter_by(batch=batch, contact_id=contact_id).update({"status": "Failed"})
        else:
            job.status = "Sent"
            db.session.add(ContactActivity(contact_id=contact_id, type="email_sent", source="Campaigns",
                description=f"Campaign sent: {draft.internal_name}",
                metadata_json={"email": draft.internal_name, "event_id": f"campaign:{campaign_id}:{contact_id}"}))
        db.session.commit()
