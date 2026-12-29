"""Classify primary addresses by their complete mailbox name, independently of deliverability."""
import re
from uuid import NAMESPACE_URL, uuid5

from celery import shared_task
from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import and_, case, func, select

from app.extensions import db, workspace_key
from .validators import normalize_email
from .models import BackgroundJob, Contact, ContactPreference, utcnow

bp = Blueprint("role_emails", __name__, url_prefix="/s/settings/background-jobs/role-based-emails")
JOB = "Role-Based Emails"
PREF = "role_email_aliases"
DEFAULTS = frozenset("""
abuse accounts accounting admin administracao administrador administrativo atendimento
billing business careers cobranca comercial compras contato contact
contabilidade contracts customerservice customer.service diretoria
enquiries events faturamento feedback financeiro finance geral hello help helpdesk
hr info inquiries jobs legal mail marketing media no-reply no_reply noreply notifications
office oi operations orders parceiros partnerships pedidos pessoal postmaster press
privacy recepcao recrutamento relacionamento reservas rh sac sales security secretaria
service suporte support team tecnico tesouraria trabalho vendas webmaster
""".split())


def aliases(key):
    pref = ContactPreference.query.filter_by(workspace_id=key).first()
    return frozenset((pref.preferences or {}).get(PREF, DEFAULTS)) if pref else DEFAULTS


def parse_aliases(raw):
    entries = set()
    for token in re.split(r"[,;\s]+", raw.strip().lower()):
        if not token:
            continue
        if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}@?", token):
            entries.add(token.removesuffix("@"))
        else:
            try:
                entries.add(normalize_email(token))
            except ValueError:
                raise ValueError(f"Invalid entry: {token[:80]}. Enter an email address or a mailbox prefix.") from None
    if not 1 <= len(entries) <= 10000:
        raise ValueError("Enter between 1 and 10,000 unique addresses or prefixes.")
    return sorted(entries)


def role_column(key):
    email = func.lower(func.trim(Contact.email))
    if db.engine.dialect.name == "postgresql":
        mailbox = func.split_part(func.split_part(email, "@", 1), "+", 1)
    else:
        local = func.substr(email, 1, func.instr(email, "@") - 1)
        mailbox = func.substr(local, 1, func.instr(local + db.literal("+"), "+") - 1)
    present = and_(email.like("_%@_%._%"), ~email.like("%@%@%"), ~email.like("% %"))
    entries = aliases(key)
    prefixes = sorted(x for x in entries if "@" not in x)
    addresses = sorted(x for x in entries if "@" in x)
    match = mailbox.in_(prefixes)
    if addresses:
        match = match | email.in_(addresses)
    return case((present, match), else_=None)


@bp.app_template_global()
def is_role_email(email):
    if not email:
        return False
    if not hasattr(g, "role_aliases"):
        g.role_aliases = aliases(workspace_key())
    address = email.strip().lower()
    local, _, domain = address.partition("@")
    return ("@" not in domain and " " not in address and "." in domain[1:-1]
            and (address in g.role_aliases or local.partition("+")[0] in g.role_aliases))


def job_id(key):
    return str(uuid5(NAMESPACE_URL, "sendra:role-emails:" + key))


@bp.app_template_global()
def role_summary():
    job = db.session.get(BackgroundJob, job_id(workspace_key()))
    return dict(status=job.status, **(job.metadata_json or {})) if job else dict(status="Waiting")


@bp.app_template_global()
def role_names():
    return sorted(aliases(workspace_key()))


def snapshot(key, status, **stats):
    db.session.merge(BackgroundJob(id=job_id(key), workspace_id=key, type=JOB, status=status,
                                  progress=100 if status == "Completed" else 0, created_at=utcnow(),
                                  metadata_json=dict(timestamp=utcnow().isoformat(), **stats)))
    db.session.commit()


@shared_task(ignore_result=True, queue="segments")
def scan_role_emails(key):
    try:
        snapshot(key, "Running")
        flag = role_column(key)
        total, matched = db.session.execute(select(func.count(flag), func.count().filter(flag.is_(True)))
            .select_from(Contact).where(Contact.workspace_id == key, Contact.deleted_at.is_(None))).one()
        snapshot(key, "Completed", total=total, matched=matched)
    except Exception:
        db.session.rollback()
        snapshot(key, "Failed")
        raise


@bp.get("")
def summary():
    return render_template("settings/role_emails.html")


@bp.post("")
def run():
    key = workspace_key()
    if "aliases" in request.form:
        try:
            names = parse_aliases(request.form["aliases"])
        except ValueError as exc:
            flash(str(exc), "error")
            return current_app.view_functions["settings"]("background-jobs"), 400
        pref = ContactPreference.query.filter_by(workspace_id=key).with_for_update().first()
        if pref is None:
            pref = ContactPreference(workspace_id=key)
            db.session.add(pref)
        pref.preferences = {**(pref.preferences or {}), PREF: names}
        db.session.commit()
    snapshot(key, "Queued")
    try:
        scan_role_emails.delay(key)
        flash("Role-Based Emails scan queued.", "success")
    except Exception:
        snapshot(key, "Failed")
        flash("Could not queue the scan. Please try again.", "error")
    return redirect(url_for("settings", section="background-jobs", _anchor="role-emails"), code=303)
