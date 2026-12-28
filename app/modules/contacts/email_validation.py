"""DNS routing checks for a single contact. No SMTP probes are sent."""

from datetime import timedelta
from ipaddress import ip_address

import dns.exception
import dns.resolver
from email_validator import EmailNotValidError, validate_email

from app.extensions import db
from .models import Contact, ContactActivity, GlobalSuppression, utcnow


CHECK_TIMEOUT = timedelta(minutes=2)
QUEUE_TIMEOUT = timedelta(hours=24)


def check_route(email):
    try:
        address = validate_email(email, check_deliverability=False)
    except EmailNotValidError:
        return "Bounced", "Invalid email syntax."

    resolver = dns.resolver.Resolver()
    resolver.lifetime = 4
    domain = address.ascii_domain + "."
    try:
        records = resolver.resolve(domain, "MX")
    except dns.resolver.NXDOMAIN:
        return "Bounced", "The email domain does not exist."
    except dns.resolver.NoAnswer:
        # Without explicit MX records, SMTP can use the domain's own address.
        for kind in ("A", "AAAA"):
            try:
                addresses = resolver.resolve(domain, kind)
            except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
                continue
            if any(ip_address(item.address).is_global for item in addresses):
                return "Valid", f"No explicit MX. DNS provides an implicit mail route via {kind}."
        return "Bounced", "No MX or usable address records for mail delivery."

    hosts = [record for record in records if str(record.exchange) != "."]
    if not hosts:
        return "Bounced", "Null MX: this domain explicitly declines email."
    return "Valid", f"DNS found {len(hosts)} mail exchanger(s)."


def last_check(contact_id):
    return ContactActivity.query.filter_by(
        contact_id=contact_id, type="email_validation"
    ).order_by(ContactActivity.id.desc()).first()


def pending(event):
    if not event:
        return False
    state = event.metadata_json.get("state")
    age = utcnow().replace(tzinfo=None) - event.created_at.replace(tzinfo=None)
    return (state == "Queued" and age < QUEUE_TIMEOUT) or (state == "Checking" and age < CHECK_TIMEOUT)


def finish_check(contact_id, event_id, status, reason):
    contact = db.session.get(Contact, contact_id, with_for_update=True, populate_existing=True)
    if not contact or contact.deleted_at:
        return
    event = last_check(contact_id)
    if not event or event.id != event_id or not pending(event):
        return
    if event.metadata_json.get("email", contact.email) != contact.email:
        event.metadata_json = {"state": "Superseded"}
        db.session.commit()
        return
    if status in ("Valid", "Bounced"):
        contact.email_status = status
    if status == "Bounced":
        GlobalSuppression.add_email(contact.email, "Email validation bounce")
    event.description = f"Email validation: {status}. {reason}"
    event.metadata_json = {"state": status, "reason": reason}
    event.created_at = utcnow()
    db.session.commit()
    return True

