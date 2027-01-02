import base64
import hmac
import re
from collections import Counter, defaultdict

from flask import Blueprint, Response, abort, current_app, redirect, request

from app.extensions import csrf, db
from ..contacts.models import ContactActivity
from .event_location import event_location
from .models import CampaignDelivery


events = Blueprint("campaign_events", __name__, url_prefix="/campaign-events")
pixel = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


@events.get("/health")
def tracking_health():
    return Response("sendra-tracking-v1", mimetype="text/plain", headers={"Cache-Control": "no-store"})


@events.get("/<token>/open.gif")
@events.get("/<token>/<int:index>")
def track(token, index=None):
    from ..drip.models import DripMessage
    job = db.session.get(DripMessage, token) if len(token) == 32 else None
    if job:
        if not (job.track_opens if index is None else job.track_clicks):
            abort(404)
        source, key = "Drip", job.sequence_id
    else:
        job = CampaignDelivery.query.filter_by(token=token).first_or_404()
        if job.links is None or job.status not in ("Sending", "Sent"):
            abort(404)
        source, key = "Campaign", job.campaign_id
    if index is not None and index >= len(job.links):
        abort(404)
    if request.method == "HEAD":
        return Response(mimetype="image/gif") if index is None else redirect(job.links[index])
    if index is None:
        job.opened = True
        response = Response(pixel, mimetype="image/gif")
    else:
        job.clicked = True
        response = redirect(job.links[index])
    location = event_location()
    if location:
        db.session.add(ContactActivity(
            contact_id=job.contact_id, source=f"{source} #{key}",
            type="tracking_open" if index is None else "tracking_click",
            description="Email opened" if index is None else f"Email link clicked (link {index + 1})",
            metadata_json=location,
        ))
    db.session.commit()
    response.headers["Cache-Control"] = "no-store"
    return response


@events.route("/unsubscribe/<token>", methods=["GET", "POST"])
@csrf.exempt
def unsubscribe(token):
    from itsdangerous import BadSignature
    from .footer import unsubscribe_signer
    from ..contacts.models import Contact
    try:
        target = unsubscribe_signer().loads(token)
    except BadSignature:
        abort(404)
    if not target:
        return "Prévia de descadastro. Nenhum contato foi alterado."
    key, fingerprint = target
    contact = Contact.query.filter_by(id=key, deleted_at=None).first_or_404()
    import hashlib
    if not contact.email:
        return "", 404
    expected = hashlib.sha256((contact.id + contact.email).encode()).hexdigest()
    if not hmac.compare_digest(expected, fingerprint):
        abort(404)
    if request.method == "GET":
        return '<meta charset="utf-8"><form method="post"><button>Confirmar descadastro</button></form>'
    if contact.subscription_status not in ("Blocked", "Blacklisted", "Manually Unsubscribed"):
        contact.subscription_status = "Unsubscribed"
        db.session.commit()
    return "Descadastro confirmado."


@events.post("/feedback")
@csrf.exempt
def feedback():
    secret = current_app.config["CAMPAIGN_EVENT_TOKEN"]
    if not secret or not hmac.compare_digest(request.headers.get("Authorization", "").encode(),
                                            f"Bearer {secret}".encode()):
        abort(403)
    data = request.get_json()
    if not isinstance(data, dict) or data.get("event") not in ("reply", "bounce", "auto_reply"):
        abort(400)
    match = re.fullmatch(r"<?sendra-([0-9a-f]{32})@[^<>\s]+>?", str(data.get("message_id")))
    if not match:
        abort(400)
    job = CampaignDelivery.query.filter_by(token=match[1]).first_or_404()
    if job.status not in ("Sending", "Sent") or str(data.get("recipient", "")).strip().lower() != job.address.lower():
        abort(400)
    if data["event"] == "auto_reply":
        from ..contacts.engagement import record_auto_reply
        record_auto_reply(job.contact_id)
    elif data["event"] == "reply":
        if not job.replied:
            from app.saturation import feedback
            feedback(job.contact_id, "reply", f"campaign:{job.campaign_id}")
        job.replied = True
    else:
        job.bounced = True
    db.session.commit()
    return "", 204


@events.post("/postal/<int:account_id>/<secret>")
@csrf.exempt
def postal_event(account_id, secret):
    from ..contacts.models import Contact
    from ..drip.models import DripMessage, Enrollment, SendingAccount, Sequence
    from .models import EmailDraft

    account = db.session.get(SendingAccount, account_id)
    settings = account.mail_settings if account else {}
    if (not settings or settings.get("provider") != "postal" or not settings.get("postal_token")
            or not hmac.compare_digest(settings["postal_token"].encode(), secret.encode())):
        abort(403)
    if request.content_length and request.content_length > 262144:
        abort(413)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    event = data.get("event")
    if event not in ("MessageDeliveryFailed", "MessageBounced", "MessageSent"):
        return "", 200
    payload = data.get("payload", data)
    field = "original_message" if event == "MessageBounced" else "message"
    message = payload.get(field) if isinstance(payload, dict) else None
    if not isinstance(message, dict):
        abort(400)
    sender = str(message.get("from", "")).strip().lower()
    address = str(message.get("to", "")).strip().lower()
    match = re.fullmatch(r"<?sendra-(drip-)?([0-9a-f]{32})@[^<>\s]+>?", str(message.get("message_id")))
    if not match or sender != account.address.lower() or not address:
        return "", 200

    from ..deliverability.telemetry import postal_feedback
    if match[1]:
        delivery = db.session.get(DripMessage, match[2])
        if not delivery:
            return "", 200
        sequence = db.session.get(Sequence, delivery.sequence_id)
        job = db.session.get(Enrollment, (delivery.sequence_id, delivery.contact_id))
        if not sequence or sequence.account_id != account.id or not job or job.address.lower() != address:
            return "", 200
        postal_feedback(match[2], event, payload, message)
        if event != "MessageSent" and job.status == "Pending":
            job.status = "Failed"
    else:
        job = CampaignDelivery.query.filter_by(token=match[2]).first()
        if not job or job.status not in ("Sending", "Sent") or job.address.lower() != address:
            return "", 200
        draft = db.session.get(EmailDraft, job.campaign_id)
        if not draft or draft.from_address.lower() != sender:
            return "", 200
        postal_feedback(match[2], event, payload, message)
        if event != "MessageSent":
            job.bounced = True
    if event == "MessageSent":
        db.session.commit()
        return "", 200
    contact = db.session.get(Contact, job.contact_id)
    if contact and not contact.deleted_at and contact.email and contact.email.lower() == address:
        contact.email_status = "Bounced"
    db.session.commit()
    return "", 200


def campaign_metrics(items):
    run = CampaignDelivery
    totals = defaultdict(Counter)
    fields = (run.opened, run.clicked, run.replied, run.bounced)
    rows = db.session.query(run.campaign_id, run.status, db.func.count(),
                            *(db.func.count(field) for field in fields),
                            *(db.func.count().filter(field.is_(True)) for field in fields)
                            ).filter(run.campaign_id.in_([item.id for item in items])).group_by(run.campaign_id, run.status)
    for key, status, count, *values in rows:
        stats = totals[key]
        stats[status] = count
        stats["total"] += count
        if status == "Sent":
            for field, tracked, hits in zip(fields, values[:4], values[4:]):
                stats[field.key] = f"{hits / tracked:.1%}" if tracked else "—"
                stats[field.key + "_count"] = f"{hits} / {tracked}" if tracked else "No tracking data"
    for item in items:
        stats = totals[item.id]
        stats["pending"] = stats["Queued"] + stats["Paused"] + stats["Sending"]
        if item.cancelled:
            status = "Cancelled"
        elif stats["Paused"]:
            status = "Paused"
        elif stats["pending"]:
            status = "Sending"
        elif stats["Failed"]:
            status = "Partial" if stats["Sent"] else "Failed"
        else:
            status = "Sent" if stats["Sent"] else "Draft"
        stats["status"] = status
    return totals
