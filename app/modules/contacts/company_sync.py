"""Keep company names consistent between contacts from the same business domain."""

import re
from collections import Counter, defaultdict
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, update

from app.extensions import db
from .models import BackgroundJob, Contact, ContactPreference, utcnow


JOB_TYPE = "Company name sync"
DOMAIN_KEY = "ignored_company_domains"
DOMAIN_PATTERN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def parse_domains(text):
    domains = set()
    for item in re.split(r"[,;\s]+", text):
        if not item:
            continue
        if "@" in item:
            from .validators import normalize_email
            try:
                item = normalize_email(item).rsplit("@", 1)[1]
            except ValueError:
                raise ValueError(f"Invalid email address: {item[:80]}.") from None
        domain = item.lower().removesuffix(".")
        if len(domain) > 253 or not DOMAIN_PATTERN.fullmatch(domain):
            raise ValueError(f"Invalid domain: {item[:80]}. Enter domains such as gmail.com.")
        domains.add(domain)
    return frozenset(domains)


FREE_EMAIL_DOMAINS = parse_domains(Path(__file__).with_name("free_email_domains.txt").read_text(encoding="utf-8"))


def workspace_domains(key):
    row = ContactPreference.query.filter_by(workspace_id=key).first()
    if row and DOMAIN_KEY in (row.preferences or {}):
        return frozenset(row.preferences[DOMAIN_KEY])
    return FREE_EMAIL_DOMAINS


def ignored_company_domain(domain, domains=FREE_EMAIL_DOMAINS):
    """Check exact DNS labels, independent of the number of configured providers."""
    domain = (domain or "").strip().lower().rstrip(".")
    while "." in domain:
        if domain in domains:
            return True
        domain = domain.partition(".")[2]
    return False


def _clean_name(value):
    return " ".join((value or "").split())


def _contact_domain(email, company_domain, website):
    """Prefer explicit business data, then fall back to the contact email."""
    domain = Contact(email=email or "sync@invalid.test", company_domain=company_domain,
                     website=website).business_domain.lower()
    if domain:
        return domain
    _, separator, email_domain = (email or "").strip().lower().rpartition("@")
    return email_domain.rstrip(".") if separator and "." in email_domain else ""


def _publish(key, started, status, processed, total, updated=0):
    # One snapshot per workspace. Publish checkpoints outside the contact
    # transaction so readers see progress without releasing the worker lock.
    job_id = str(uuid5(NAMESPACE_URL, f"sendra:company-sync:{key}"))
    values = dict(status=status, progress=100 if status == "Completed" else min(99, processed * 100 // max(total, 1)),
                  metadata_json=dict(processed=processed, total=total, updated=updated, timestamp=utcnow().isoformat()),
                  created_at=started)
    table = BackgroundJob.__table__
    if db.engine.dialect.name == "postgresql" and status != "Completed":
        with db.engine.begin() as connection:
            result = connection.execute(table.update().where(table.c.id == job_id).values(**values))
            if not result.rowcount:
                connection.execute(table.insert().values(id=job_id, workspace_id=key, type=JOB_TYPE, **values))
    else:
        db.session.merge(BackgroundJob(id=job_id, workspace_id=key, type=JOB_TYPE, **values))
        db.session.flush()


def synchronize_company_names():
    """Reconcile each workspace under the caller's transaction lock."""
    counts = db.session.execute(select(Contact.workspace_id, db.func.count()).where(
        Contact.deleted_at.is_(None)).group_by(Contact.workspace_id)).all()
    changed = 0
    workspaces = set()
    for key, total in counts:
        started = utcnow()
        processed = 0

        def advance():
            nonlocal processed
            processed += 1
            if processed % 1000 == 0:
                _publish(key, started, "Running", processed, total)

        try:
            _publish(key, started, "Running", 0, total)
            updated = _sync_workspace(key, advance)
        except Exception:
            db.session.rollback()
            _publish(key, started, "Failed", processed, total)
            db.session.commit()
            raise
        if updated:
            changed += updated
            workspaces.add(key)
        _publish(key, started, "Completed", processed, processed, updated)
    db.session.commit()
    return changed, workspaces


def _sync_workspace(workspace_id, advance):
    ignored = workspace_domains(workspace_id)
    active = db.and_(Contact.workspace_id == workspace_id, Contact.deleted_at.is_(None))
    missing = db.or_(Contact.company_name.is_(None), db.func.trim(Contact.company_name) == "")
    sources = defaultdict(Counter)
    display_names = defaultdict(Counter)
    rows = db.session.execute(select(
        Contact.email, Contact.company_name,
        Contact.company_domain, Contact.website
    ).where(active, ~missing)).yield_per(1000)

    for email, company_name, company_domain, website in rows:
        advance()
        name = _clean_name(company_name)
        if not name:
            continue
        domain = _contact_domain(email, company_domain, website)
        if not domain or ignored_company_domain(domain, ignored):
            continue
        normalized = name.casefold()
        sources[domain][normalized] += 1
        display_names[domain][normalized, name] += 1

    canonical = {}
    for key, counts in sources.items():
        # Frequency wins; alphabetical ordering makes equal-frequency runs stable.
        normalized = min(counts, key=lambda value: (-counts[value], value))
        variants = display_names[key]
        canonical[key] = min(
            (name for (variant, name) in variants if variant == normalized),
            key=lambda name: (-variants[normalized, name], name.casefold(), name),
        )

    changed = 0
    targets = db.session.execute(select(Contact.id, Contact.email, Contact.company_domain, Contact.website)
                                 .where(active, missing)).yield_per(500)
    now = utcnow()
    for contact in targets:
        advance()
        domain = _contact_domain(contact.email, contact.company_domain, contact.website)
        name = canonical.get(domain)
        if not name:
            continue
        # An UPDATE avoids retaining thousands of modified ORM objects on large imports.
        result = db.session.execute(update(Contact).where(
            Contact.id == contact.id, active, missing,
        ).values(company_name=name, updated_at=now))
        changed += result.rowcount
    return changed
