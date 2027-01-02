import hashlib
import json
from datetime import timedelta
from app.queue_data import now, record, QueueEvent
import uuid

from app.saturation import SaturationService, apply_queue_decision
from ..deliverability import telemetry

from celery import shared_task
from flask import Response, current_app, jsonify, request, stream_with_context
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.extensions import db, workspace_key
from ..contacts.models import Contact, ContactActivity, GlobalSuppression
from ..contacts.custom_fields import definitions
from ..points.tasks import send_smtp
from ..segments.models import Membership, Segment, SegmentAttributes
from .message import message_file
from .mailbox import configured, deliver_via, find_account
from .models import CampaignPace, CampaignDelivery, EmailDraft, SendGroup


def available_lists():
    return Segment.query.filter_by(workspace_id=workspace_key(), status="Ready").order_by(Segment.name)


# Segment IDs are positive. Zero records an explicit workspace-wide send.
WORKSPACE_SEND = 0


def audience(draft, selection, group_id, exclusions=()):
    suppressed = GlobalSuppression.suppresses_contact()
    query = select(Contact.id, Contact.email)
    if selection:
        sources = select(Membership.contact_id, func.min(Membership.segment_id).label("source")).where(
            Membership.segment_id.in_(selection)).group_by(Membership.contact_id).subquery()
        query = query.join(sources, sources.c.contact_id == Contact.id).add_columns(sources.c.source)
    else:
        query = query.add_columns(db.literal(WORKSPACE_SEND))
    query = query.where(
        func.trim(Contact.email) != "",
        Contact.workspace_id == draft.workspace_id,
        Contact.deleted_at.is_(None),
        Contact.email.isnot(None), Contact.email_status.notin_(["Invalid", "Bounced"]),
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
    query = query.order_by(Contact.id)
    # Compare the address used at send time, even if its contact has since changed.
    reserved = select(CampaignDelivery.contact_id).where(
        CampaignDelivery.send_group_id == group_id,
        CampaignDelivery.status.notin_(("Failed", "Cancelled")),
        func.lower(func.trim(CampaignDelivery.address)) == func.lower(func.trim(Contact.email)),
    ).exists() if group_id else db.literal(False)
    recipients = []
    origins = {}
    seen = set(db.session.scalars(select(func.lower(func.trim(CampaignDelivery.address))).where(
        CampaignDelivery.campaign_id == draft.id, CampaignDelivery.status != "Failed")))
    excluded = set()
    if exclusions:
        addresses = select(Contact.email).join(Membership, Membership.contact_id == Contact.id).where(
            Membership.segment_id.in_(exclusions), Contact.workspace_id == draft.workspace_id,
            Contact.deleted_at.is_(None), Contact.email.isnot(None))
        excluded = {email.strip().lower() for email in db.session.scalars(addresses)}
    removed = set()
    skipped = 0
    for key, address, source, used in db.session.execute(query.add_columns(reserved)):
        normalized = address.strip().lower()
        if normalized in excluded:
            removed.add(normalized)
        elif used or normalized in seen:
            skipped += 1
        else:
            seen.add(normalized)
            origins[key] = source
            recipients.append((key, address))
    return recipients, skipped, origins, len(removed)


def send_test(draft, address):
    if not draft.subject or not draft.from_address:
        return jsonify(error="Enter a subject and From address before sending."), 400
    if not configured(find_account(draft.from_address)):
        return jsonify(error="Configure Postal API, Resend API, SendGrid API or SMTP_HOST on the web server to send a test email."), 503
    try:
        raw = message_file(draft, user_address=address)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    account = find_account(draft.from_address)
    try:
        deliver_via(raw, account, send_smtp)
    except Exception as error:
        current_app.logger.warning("Test email failed (%s)", type(error).__name__)
        return jsonify(error="Could not send the test email. Check SMTP settings and the address."), 502
    return jsonify(sent=address)


def empty_audience_message(draft, selection):
    if len(selection) != 1:
        return "No eligible contacts remain after exclusions and previous sends."
    # A delivery in another list also counts for this campaign.
    total, sent, pending = db.session.execute(select(
        func.count(),
        func.count().filter(CampaignDelivery.status == "Sent"),
        func.count().filter(CampaignDelivery.status.in_(("Queued", "Sending"))),
    ).select_from(Membership).join(Contact, Contact.id == Membership.contact_id).outerjoin(
        CampaignDelivery, db.and_(CampaignDelivery.contact_id == Contact.id,
                                  CampaignDelivery.campaign_id == draft.id)
    ).where(Membership.segment_id == selection[0], Contact.workspace_id == draft.workspace_id,
            Contact.deleted_at.is_(None))).one()
    if not total:
        return "This list has no active contacts. Add contacts or choose another list."
    details = f"Already sent: {sent}. Queued or sending: {pending}."
    if sent == total:
        return details + " To send again, duplicate the campaign and review the recipients."
    if total > sent + pending:
        details += f" Excluded by email status, subscription or suppression: {total - sent - pending}."
    return details


def send_list(draft, selection, confirmation, group_id=None, scheduled_at=None, pressure_plan="auto", exclusions=()):
    from app.saturation_views import simulate, simulation_steps
    rate = request.form.get("per_minute", "").strip()
    if rate and (len(rate)>4 or not rate.isascii() or not rate.isdigit() or not 1 <= int(rate) <= 1000):
        return jsonify(error="Enter 1 to 1,000 emails per minute or leave the field blank."), 400
    rate = int(rate) if rate else None
    recipients, skipped, origins, removed = audience(draft, selection, group_id, exclusions)
    source = selection[0] if len(selection) == 1 else None
    def signature(planned):
        payload = (draft.id, draft.revision, selection, exclusions, group_id, scheduled_at, pressure_plan, rate,
                   [(key, address, key in planned) for key, address in recipients])
        return hashlib.sha256(str(payload).encode()).hexdigest()

    problems = []
    if not recipients:
        if removed:
            problems.append("No recipients remain after exclusions.")
        elif skipped:
            problems.append("All eligible addresses are already reserved or sent.")
        else:
            problems.append(empty_audience_message(draft, selection))
    if not draft.subject or not draft.from_address:
        problems.append("Enter a subject and From address before sending.")
    if not configured(find_account(draft.from_address)):
        problems.append("Configure Postal API, Resend API, SendGrid API or SMTP_HOST on the web server and worker to send email.")
    problem = " ".join(problems)
    if confirmation is None:
        def review():
            yield dict(processed=0, total=len(recipients), planned=0)
            for step in simulation_steps(recipients, draft, source, scheduled_at, pressure_plan):
                if "result" not in step:
                    yield step
                    continue
                impact = step["result"]
                yield dict(impact=impact, count=len(recipients), planned=sum(impact["forecast"].values()),
                           confirmation=signature(step["planned_ids"]), problem=problem, group_skipped=skipped, list_excluded=removed)
        if request.form.get("live") == "1":
            lines = (json.dumps(step) + "\n" for step in review())
            return Response(stream_with_context(lines), mimetype="application/x-ndjson",
                            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})
        return jsonify(list(review())[-1])
    if problem:
        return jsonify(error=problem), 400

    try:
        planned = simulate(recipients, draft, source, scheduled_at, pressure_plan, enqueue=True)
        if confirmation != signature(planned):
            db.session.rollback()
            return jsonify(error="The recipient list changed. Review the count again."), 409
        recipients = [(key,email) for key,email in recipients if key in planned]
        if not recipients:
            db.session.rollback()
            return jsonify(error="No available recipients. Review saturation."), 409
        if group_id != draft.send_group_id:
            draft.send_group_id = group_id
            db.session.flush()
        batch = str(uuid.uuid4())
        if rate:
            db.session.add(CampaignPace(batch=batch, campaign_id=draft.id, per_minute=rate))
        CampaignDelivery.query.filter_by(campaign_id=draft.id, status="Failed").filter(
            CampaignDelivery.contact_id.in_([key for key, _ in recipients])
        ).delete()
        db.session.add(QueueEvent(workspace_id=draft.workspace_id, kind="campaign", campaign=draft.id,
                                  level="QUEUED", message=f"{len(recipients)} messages queued · {draft.internal_name}"))
        db.session.execute(db.insert(CampaignDelivery), [
            dict(campaign_id=draft.id, contact_id=key, address=email, revision=draft.revision,
                 segment_id=origins[key], send_group_id=group_id, status="Queued", batch=batch,
                 scheduled_at=planned[key])
            for key, email in recipients
        ])
        if group_id and skipped:
            db.session.execute(db.update(SendGroup).where(
                SendGroup.id == group_id, SendGroup.workspace_id == draft.workspace_id
            ).values(duplicates_avoided=SendGroup.duplicates_avoided + skipped))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(error="Recipients changed during queueing. Review the list and try again."), 409
    if scheduled_at:
        return jsonify(queued=len(recipients), batch=batch), 202
    try:
        deliver_list.delay(batch)
    except Exception:
        CampaignDelivery.query.filter_by(batch=batch, status="Queued").update({"status": "Failed"})
        db.session.commit()
        return jsonify(error="Could not queue delivery. Check Redis and reopen the list."), 503
    return jsonify(queued=len(recipients), batch=batch), 202


@shared_task(ignore_result=True)
def deliver_list(batch):
    keys = db.session.execute(select(CampaignDelivery.campaign_id, CampaignDelivery.contact_id).where(
        CampaignDelivery.batch == batch, CampaignDelivery.status == "Queued",
        db.or_(CampaignDelivery.scheduled_at.is_(None), CampaignDelivery.scheduled_at <= now())
    ).order_by(CampaignDelivery.contact_id).limit(500)).all()
    paced = bool(keys) and db.session.get(CampaignPace, batch) is not None
    workspace_fields = {}
    for campaign_id, contact_id in keys:
        draft = None
        job = CampaignDelivery.query.filter_by(campaign_id=campaign_id, contact_id=contact_id,
                                                batch=batch, status="Queued").filter(
            db.or_(CampaignDelivery.scheduled_at.is_(None), CampaignDelivery.scheduled_at <= now())
        ).with_for_update(skip_locked=True).first()
        if not job:
            db.session.rollback()
            continue
        if paced:
            # Serialize reservations even when Beat and a retry pick up the same batch.
            pace = db.session.get(CampaignPace, batch, with_for_update=True, populate_existing=True)
            stamp = now()
            if pace.next_at:
                wait = (pace.next_at.replace(tzinfo=stamp.tzinfo) if pace.next_at.tzinfo is None else pace.next_at) - stamp
                if wait.total_seconds() > 0:
                    db.session.rollback()
                    deliver_list.apply_async(args=[batch], countdown=wait.total_seconds())
                    return
            pace.next_at = stamp + timedelta(microseconds=(60000000 + pace.per_minute - 1) // pace.per_minute)
        job.started_at = now()
        job.status = "Sending"
        job.finished_at = None
        job.token = uuid.uuid4().hex
        if current_app.config["CAMPAIGN_EVENT_TOKEN"]:
            job.replied = job.bounced = False
        db.session.commit()
        pressure = None
        attempt = None
        try:
            draft = db.session.get(EmailDraft, campaign_id)
            if draft and telemetry.paused(draft.workspace_id):
                job.status = "Queued"
                job.scheduled_at = now() + timedelta(minutes=15)
                job.last_error = "Deliverability pause"
                record(draft.workspace_id, job, "RETRY", job.last_error)
                db.session.commit()
                return
            contact = db.session.get(Contact, contact_id)
            if not draft or not draft.is_campaign or draft.cancelled or draft.revision != job.revision:
                raise ValueError("Campaign changed")
            if (not contact or contact.deleted_at or contact.email_status in ("Bounced", "Invalid")
                    or contact.subscription_status in ("Blocked", "Blacklisted") or GlobalSuppression.matches(job.address) or contact.workspace_id != draft.workspace_id
                    or contact.email != job.address or (job.segment_id != WORKSPACE_SEND and
                    not db.session.get(Membership, (job.segment_id, contact_id)))):
                raise ValueError("Recipient changed")
            extra = db.session.get(SegmentAttributes, contact_id)
            if draft.workspace_id not in workspace_fields:
                workspace_fields[draft.workspace_id] = definitions(draft.workspace_id)
            if contact.subscription_status in ("Unsubscribed", "Manually Unsubscribed"):
                raise ValueError("Recipient unsubscribed")
            from ..drip.delivery import today
            account = find_account(draft.from_address)
            if account and (account.mail_settings or {}).get("provider") == "postal":
                job.bounced = False
            if account:
                day = today()
                db.session.refresh(account, with_for_update=True)
                if account.day == day and account.used >= account.daily_limit:
                    job.status = "Queued"
                    job.scheduled_at = now() + timedelta(minutes=15)
                    job.last_error = "Daily sending limit"
                    record(draft.workspace_id, job, "RETRY", job.last_error)
                    db.session.commit()
                    return
            service = SaturationService(draft.workspace_id)
            pressure = service.reserve(contact, f"campaign:{campaign_id}:{contact_id}:{batch}", job.scheduled_at,
                campaign=f"campaign:{campaign_id}", seller=draft.from_address, segment=job.segment_id, message_id=job.token)
            if apply_queue_decision(pressure, draft.workspace_id, job):
                db.session.commit()
                continue
            if account:
                account.used = account.used + 1 if account.day == day else 1
                account.day = day
            job.attempts += 1
            job.last_error = None
            record(draft.workspace_id, job, "SENDING", draft.internal_name)
            raw = message_file(draft, contact, extra.attributes if extra else {},
                               custom_keys=workspace_fields[draft.workspace_id], delivery=job)
            db.session.commit()
            attempt = job.token
            telemetry.begin(draft.workspace_id, attempt, draft.from_address, job.address, account, draft.internal_name)
            deliver_via(raw, account, send_smtp)
        except Exception as error:
            db.session.rollback()
            if pressure:
                SaturationService.complete(pressure.token, False)
            if attempt:
                telemetry.finish(attempt, error)
            current_app.logger.warning("Campaign %s delivery failed (%s)", campaign_id, type(error).__name__)
            job = CampaignDelivery.query.filter_by(batch=batch, contact_id=contact_id, status="Sending").with_for_update().first()
            if not job:
                db.session.rollback()
                continue
            job.status = "Failed"
            job.last_error = type(error).__name__
            if draft:
                record(draft.workspace_id, job, "FAILED", job.last_error)
        else:
            SaturationService.complete(pressure.token, True)
            telemetry.finish(attempt)
            job.status = "Sent"
            record(draft.workspace_id, job, "SENT", draft.internal_name)
            db.session.add(ContactActivity(contact_id=contact_id, type="email_sent", source="Campaigns",
                description=f"Campaign sent: {draft.internal_name}",
                metadata_json={"email": draft.internal_name, "event_id": f"campaign:{campaign_id}:{contact_id}"}))
        job.finished_at = now()
        db.session.commit()
        if draft:
            from app.queue_data import notify
            notify(draft.workspace_id)
    if len(keys) == 500:
        deliver_list.delay(batch)


@shared_task(ignore_result=True)
def dispatch_scheduled():
    # The database is authoritative, including after a broker outage.
    batches = db.session.scalars(select(CampaignDelivery.batch).where(
        CampaignDelivery.status == "Queued",
        db.or_(CampaignDelivery.scheduled_at.is_(None), CampaignDelivery.scheduled_at <= now())
    ).distinct().limit(1000)).all()
    db.session.rollback()
    from app.queue_data import broker
    client = broker()
    for batch in batches:
        if client.set("sendra:scheduled:" + batch, "1", nx=True, ex=55):
            deliver_list.delay(batch)
