from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from flask import current_app, request, url_for
from sqlalchemy import func, inspect

from .extensions import db, workspace_key
from .modules.contacts.models import (BackgroundJob, Contact, ContactActivity, ContactExport,
                                      ContactImport, utcnow)
from .modules.contacts.company_sync import JOB_TYPE
from .modules.drip.models import DripSettings, SendingAccount, Sequence
from .modules.emails.models import EmailDraft
from .modules.points.models import PointRun
from .modules.segments.models import Segment


@lru_cache(maxsize=1)
def campaign_timezones():
    return sorted(zone for zone in available_timezones()
                  if zone == "UTC" or ("/" in zone and not zone.startswith(("posix/", "right/"))))


def browser_timezone():
    name = request.cookies.get("sendra_timezone") or request.cookies.get("sendra_detected_timezone")
    return ZoneInfo(name if name in campaign_timezones() else "UTC")


def browser_time(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(browser_timezone())


GROUPS = {
    "General": [
        ("platform-settings", "Platform Settings", "sliders-horizontal"),
        ("appearance", "Appearance", "palette"),
        ("localization", "Localization", "languages"),
    ],
    "Workspace": [
        ("workspaces", "Workspaces", "building"),
        ("users", "Users", "users"),
    ],
    "Data Management": [
        ("custom-fields", "Custom Fields", "list-plus"),
        ("data-management", "Data Management", "database"),
    ],
    "Automation": [
        ("background-jobs", "Background Jobs", "activity"),
    ],
    "Email": [
        ("blacklist", "Global Blacklist", "ban"),
        ("email-accounts", "Email Accounts", "mail"),
        ("smtp-settings", "SMTP Settings", "send"),
        ("sending-domains", "Sending Domains", "globe-2"),
        ("email-validation", "Email Validation", "mail-check"),
    ],
    "Integrations": [
        ("integrations", "Integrations", "blocks"),
        ("api-keys", "API Keys", "key-round"),
        ("webhooks", "Webhooks", "webhook"),
    ],
    "Security": [
        ("audit-logs", "Audit Logs", "file-search"),
    ],
}
PAGES = {key: (group, label, icon) for group, pages in GROUPS.items() for key, label, icon in pages}
PAGES.update({
    "cron-jobs": ("Automation", "Cron Jobs", "clock-3"),
    "queues": ("Automation", "Queues", "list-ordered"),
    "system-information": ("System", "System Information", "info"),
    "system-logs": ("System", "System Logs", "scroll-text"),
    "updates": ("System", "Updates", "refresh-cw"),
})


def company_sync_status():
    interval = current_app.config["CELERY"]["beat_schedule"]["sync-missing-company-names"]["schedule"]
    job = BackgroundJob.query.filter_by(workspace_id=workspace_key(), type=JOB_TYPE).first()
    if not job:
        return dict(status="Waiting for first run", progress=0, interval=interval)
    data = job.metadata_json
    timestamp = datetime.fromisoformat(data["timestamp"])
    age = (utcnow() - timestamp).total_seconds()
    status = job.status
    if status == "Running" and age > 120:
        status = "Progress stalled"
    elif status == "Completed" and age > interval * 2 + 30:
        status = "Next run overdue"
    return dict(status=status, progress=job.progress, interval=interval, **data)


def page_url(key):
    if key == "email-validation":
        return url_for("validation_monitor.dashboard")
    return url_for("settings", section=key)


def configured(value):
    return "Configured" if value else "Not configured"


def workspace_totals():
    # This overview intentionally counts across workspaces. Only grouped counts
    # leave the database, while normal ORM requests remain session-scoped.
    contacts = Contact.__table__.c
    campaigns = EmailDraft.__table__.c
    segments = Segment.__table__.c
    sequences = Sequence.__table__.c
    metrics = (
        db.select(contacts.workspace_id, db.literal("contacts"), func.count())
        .where(contacts.deleted_at.is_(None)).group_by(contacts.workspace_id),
        db.select(campaigns.workspace_id, db.literal("campaigns"), func.count())
        .where(campaigns.is_campaign.is_(True)).group_by(campaigns.workspace_id),
        db.select(segments.workspace_id, db.literal("segments"), func.count()).group_by(segments.workspace_id),
        db.select(segments.workspace_id, db.literal("drip"), func.count())
        .join_from(Segment.__table__, Sequence.__table__, segments.id == sequences.list_id)
        .group_by(segments.workspace_id),
    )
    totals = {}
    for key, metric, count in db.session.execute(db.union_all(*metrics)):
        totals.setdefault(key, {})[metric] = count
    return totals


def details(section):
    config = current_app.config
    contacts = Contact.query.filter_by(workspace_id=workspace_key(), deleted_at=None)
    smtp = configured(config.get("SMTP_HOST"))
    webhook = configured(config.get("POINTS_WEBHOOK_URL"))
    event_key = configured(config.get("POINTS_EVENT_TOKEN"))
    upload = f"{config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB"
    if section == "platform-settings":
        return "Platform defaults", [("Application", "Sendra"),
                                     ("Upload limit", upload), ("Email delivery", smtp)]
    if section == "appearance":
        return "Display preferences", []
    if section == "localization":
        return "Regional formats", [("Interface language", "English"), ("Daily quota reset", "00:00")]
    if section == "workspaces":
        return "Manage workspaces", []
    if section == "users":
        return "Account users", []
    if section == "custom-fields":
        return "Contact fields", []
    if section == "data-management":
        return "Workspace records", [("Active contacts", contacts.count()),
            ("Deleted contacts", Contact.query.filter(Contact.workspace_id==workspace_key(), Contact.deleted_at.isnot(None)).count()),
            ("Imports", ContactImport.query.filter_by(workspace_id=workspace_key()).count()),
            ("Exports", ContactExport.query.filter_by(workspace_id=workspace_key()).count())]
    if section == "email-accounts":
        return "Sending accounts", SendingAccount.available()
    if section == "blacklist":
        return "Suppressed emails and domains", []
    if section == "smtp-settings":
        return "Outgoing mail", [("SMTP host", config["SMTP_HOST"] or "Not configured"),
            ("Port", config["SMTP_PORT"]), ("Transport", config["SMTP_SECURITY"].upper()),
            ("Username", configured(config["SMTP_USERNAME"])), ("Password", configured(config["SMTP_PASSWORD"]))]
    if section == "sending-domains":
        addresses = db.session.query(EmailDraft.from_address).filter_by(workspace_id=workspace_key()).distinct()
        domains = {address.rsplit("@",1)[1].lower() for address, in addresses if "@" in address}
        for account in SendingAccount.available():
            domains.add(account.address.rsplit("@",1)[-1])
        return "Domains used by senders", [(domain,"From address") for domain in sorted(domains)]
    if section == "integrations":
        return "Connected services", [("SMTP", smtp), ("Points events", event_key), ("Points webhook", webhook)]
    if section == "api-keys":
        return "Integration credentials", [("Points event token", event_key),
                                             ("Webhook token", configured(config["POINTS_WEBHOOK_TOKEN"]))]
    if section == "webhooks":
        return "Points integration", [("Incoming events", "POST /s/points/events"),
                                       ("Bearer token", event_key), ("Outbound webhook", webhook)]
    if section == "cron-jobs":
        return "Drip campaign schedule", [("Check due messages", "Every minute"),
            ("Active sequences", Sequence.query.filter_by(status="Active").count()), ("Time zone", DripSettings.timezone_name())]
    if section == "background-jobs":
        jobs = BackgroundJob.query.filter_by(workspace_id=workspace_key()).filter(
            db.or_(BackgroundJob.type != JOB_TYPE, BackgroundJob.type.is_(None))
        ).order_by(BackgroundJob.created_at.desc()).limit(25)
        return "Recent workspace jobs", [(job.type, f"{job.status} · {job.progress}%") for job in jobs]
    if section == "queues":
        rows = db.session.query(BackgroundJob.status, func.count()).filter_by(workspace_id=workspace_key()).group_by(BackgroundJob.status)
        return "Jobs by status", [(status, count) for status, count in rows]
    if section == "system-information":
        return "Application runtime", [("Platform", "Sendra"), ("Database", db.engine.dialect.name),
                                       ("Request size limit", upload), ("Task broker", configured(config.get("REDIS_URL")))]
    if section == "system-logs":
        runs = PointRun.query.order_by(PointRun.created_at.desc()).limit(25)
        return "Latest points runs", [(f"{run.created_at:%Y-%m-%d %H:%M} · {run.action}", run.status) for run in runs]
    if section == "updates":
        return "Database migrations", [("Applied revision", db.session.scalar(db.text("SELECT version_num FROM alembic_version"))
                                       if inspect(db.engine).has_table("alembic_version") else "Unversioned")]
    if section == "audit-logs":
        rows = db.session.query(ContactActivity).join(Contact).filter(Contact.workspace_id==workspace_key()).order_by(
            ContactActivity.created_at.desc()).limit(30)
        return "Recent contact activity", [(f"{row.created_at:%Y-%m-%d %H:%M} · {row.type}", row.source) for row in rows]
    raise KeyError(section)
