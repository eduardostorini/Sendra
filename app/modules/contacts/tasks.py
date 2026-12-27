import dns.exception
from celery import shared_task

from app.extensions import celery_app, db
from app.modules.segments.tasks import contacts_changed
from .email_validation import check_route, finish_check, last_check, pending
from .imports import fail_import, run_import, upload_path
from .models import Contact, ContactActivity, ContactImport, utcnow


@shared_task(bind=True, ignore_result=True, max_retries=2)
def validate_contact_email(self, contact_id, event_id):
    event = db.session.get(ContactActivity, event_id)
    contact = db.session.get(Contact, contact_id)
    if not contact or contact.deleted_at or not pending(event) or event.contact_id != contact_id:
        return
    email = contact.email
    # Do not keep a database connection open during DNS lookups.
    db.session.remove()
    try:
        status, reason = check_route(email)
    except (dns.exception.DNSException, OSError):
        if self.request.retries < self.max_retries:
            raise self.retry(countdown=3 * (self.request.retries + 1))
        status, reason = "Inconclusive", "DNS is temporarily unavailable. Try again later."
    finish_check(contact_id, event_id, status, reason)


@shared_task(bind=True, ignore_result=True, max_retries=2)
def validate_email_batch(self, event_ids):
    retry_ids = []
    changed = False
    for event_id in event_ids:
        event = db.session.get(ContactActivity, event_id)
        if not event:
            db.session.remove()
            continue
        contact_id = event.contact_id
        contact = db.session.get(Contact, contact_id, with_for_update=True)
        if not contact or contact.deleted_at or contact.workspace_id != "default":
            db.session.remove()
            continue
        db.session.refresh(event)
        if not pending(event) or event.metadata_json["state"] != "Queued":
            db.session.remove()
            continue
        if last_check(contact_id) != event or event.metadata_json.get("email") != contact.email:
            event.metadata_json = {"state": "Superseded"}
            db.session.commit()
            continue
        email = contact.email
        event.metadata_json = {"state": "Checking"}
        event.created_at = utcnow()
        db.session.commit()
        db.session.remove()
        try:
            status, reason = check_route(email)
        except (dns.exception.DNSException, OSError):
            if self.request.retries < self.max_retries:
                event = db.session.get(ContactActivity, event_id, with_for_update=True)
                if pending(event):
                    event.metadata_json = {"state": "Queued", "email": email}
                    db.session.commit()
                    retry_ids.append(event_id)
                db.session.remove()
                continue
            status, reason = "Inconclusive", "DNS is temporarily unavailable. Try again later."
        if finish_check(contact_id, event_id, status, reason, refresh=False):
            changed = True
        db.session.remove()
    if changed:
        contacts_changed()
    if retry_ids:
        raise self.retry(args=(retry_ids,), countdown=3 * (self.request.retries + 1))


@shared_task(ignore_result=True)
def process_import(job_id):
    record = db.session.get(ContactImport, job_id, with_for_update=True)
    if not record or record.status != "Pending":
        return
    path = upload_path(job_id)
    try:
        run_import(record, path.read_bytes())
    except Exception:
        fail_import(job_id)
        raise
    finally:
        path.unlink(missing_ok=True)


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def ping(self):
    return {"status": "ok", "worker": "sendra"}
