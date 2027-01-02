from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import dns.exception
from celery import shared_task
from flask import current_app

from app.extensions import celery_app, db
from .email_validation import check_route, finish_check, last_check, pending
from .imports import fail_import, run_import, upload_path
from .models import Contact, ContactActivity, ContactImport, utcnow
from .company_sync import synchronize_company_names


@shared_task(bind=True, ignore_result=True, max_retries=2)
def validate_contact_email(self, contact_id, event_id):
    event = db.session.get(ContactActivity, event_id)
    contact = db.session.get(Contact, contact_id)
    if not contact or contact.deleted_at or not pending(event) or event.contact_id != contact_id:
        return
    if contact.email_status in ('Valid', 'Bounced'):
        event.metadata_json = {'state': contact.email_status}
        event.description = 'Existing email validation reused'
        db.session.commit()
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


def _claim_check(event_id):
    """Claim only the latest queued address and release its lock before DNS."""
    try:
        event = db.session.get(ContactActivity, event_id)
        if not event:
            return
        contact_id = event.contact_id
        contact = db.session.get(Contact, contact_id, with_for_update=True)
        if not contact or contact.deleted_at:
            return
        db.session.refresh(event)
        if not pending(event) or event.metadata_json["state"] != "Queued":
            return
        if last_check(contact_id) != event or event.metadata_json.get("email") != contact.email:
            event.metadata_json = {"state": "Superseded"}
            db.session.commit()
            return
        if contact.email_status in ('Valid', 'Bounced'):
            event.metadata_json = {'state': contact.email_status}
            event.description = 'Existing email validation reused'
            db.session.commit()
            return
        job = (contact_id, event_id, contact.email)
        event.metadata_json = {"state": "Checking", "email": contact.email}
        event.created_at = utcnow()
        db.session.commit()
        return job
    finally:
        db.session.remove()


def _lookups(event_ids):
    # Only DNS runs in threads. Claim jobs and persist results on the Celery
    # task thread, refilling slots without waiting for slow domains.
    limit = max(1, min(16, int(current_app.config.get("EMAIL_CHECK_THREADS", 8))))
    ids = iter(event_ids)
    running = {}
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="email-dns") as pool:
        while True:
            while len(running) < limit:
                try:
                    event_id = next(ids)
                except StopIteration:
                    break
                job = _claim_check(event_id)
                if job:
                    running[pool.submit(check_route, job[2])] = job
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                yield future, running.pop(future)


def _lookup_result(future, event_id, email, retry_ids):
    try:
        return future.result()
    except (dns.exception.DNSException, OSError):
        if retry_ids is None:
            return "Inconclusive", "DNS is temporarily unavailable. Try again later."
        event = db.session.get(ContactActivity, event_id, with_for_update=True)
        if pending(event) and event.metadata_json.get("state") == "Checking":
            event.metadata_json = {"state": "Queued", "email": email}
            event.created_at = utcnow()
            db.session.commit()
            retry_ids.append(event_id)
    except Exception as error:
        current_app.logger.warning("Email check %s failed (%s)", event_id, type(error).__name__)
        return "Inconclusive", "Could not check the mail route. Please retry."


@shared_task(bind=True, ignore_result=True, max_retries=2)
def validate_email_batch(self, event_ids):
    retry_ids = [] if self.request.retries < self.max_retries else None
    for future, (contact_id, event_id, email) in _lookups(event_ids):
        try:
            result = _lookup_result(future, event_id, email, retry_ids)
            if result is None:
                continue
            status, reason = result
            finish_check(contact_id, event_id, status, reason)
        finally:
            db.session.remove()
    if retry_ids:
        raise self.retry(args=(retry_ids,), countdown=3 * (self.request.retries + 1))


@shared_task(ignore_result=True)
def schedule_email_validation():
    """Find outstanding checks in each workspace, without a browser session."""
    from .validation_monitor import schedule_checks

    keys = db.session.scalars(db.select(Contact.workspace_id).where(
        Contact.deleted_at.is_(None)).distinct()).all()
    return sum(schedule_checks(key) for key in keys)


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


@shared_task(ignore_result=True)
def sync_company_names():
    """Periodic reconciliation of missing company names by business domain."""
    # Celery beat may enqueue another run while a very large database is still
    # being processed. A transaction lock makes overlapping runs no-ops.
    locked = True
    if db.engine.dialect.name == "postgresql":
        locked = db.session.scalar(db.text("select pg_try_advisory_xact_lock(73637291)"))
    if not locked:
        return {"status": "already-running", "updated": 0}
    try:
        changed, _ = synchronize_company_names()
    except Exception:
        db.session.rollback()
        raise
    return {"status": "ok", "updated": changed}


@celery_app.task(bind=True, autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def ping(self):
    return {"status": "ok", "worker": "sendra"}
