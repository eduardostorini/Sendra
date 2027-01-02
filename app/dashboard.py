from collections import Counter
from datetime import datetime, timedelta, timezone

from flask import render_template, request
from sqlalchemy import func

from .extensions import db, workspace_key
from .modules.contacts.custom_fields import attribute_stats, definitions
from .modules.contacts.models import Contact, ContactImport
from .modules.deals.models import Deal, Pipeline, Stage
from .modules.segments.filters import IMPORT_FIELDS
from .monthly_funnel import monthly_funnel
from .settings import browser_time, browser_timezone


def contact_summary(contacts):
    labels = {"linkedin": "LinkedIn", "twitter": "X / Twitter", "favorite": "Favorites"}
    fields = []
    for column in Contact.__table__.columns:
        if column.name in {"id", "workspace_id", "created_at", "updated_at", "deleted_at"}:
            continue
        if isinstance(column.type, db.String):
            count = func.count(func.nullif(func.trim(column), ""))
        elif column.name == "favorite":
            count = func.count().filter(column.is_(True))
        else:
            count = func.count(column)
        fields.append((labels.get(column.name, column.name.replace("_", " ").title()), count))

    counts = contacts.with_entities(*(expression for _, expression in fields)).one()
    rows = [(label, count, None) for (label, _), count in zip(fields, counts) if count]
    attributes = attribute_stats()
    if attributes:
        names = IMPORT_FIELDS | definitions()
        for key, count, amount in attributes:
            if key in names:
                label = names[key]
                if key.startswith("company_") and not label.startswith("Company "):
                    label = "Company " + label
                rows.append((label, count, amount))
    return sorted(rows, key=lambda row: (row[2] is None, -row[1], row[0]))


def top_contact_values(contacts, column):
    value = func.trim(column)
    key = func.lower(value)
    return (contacts.with_entities(func.min(value), func.count())
            .filter(value != "").group_by(key)
            .order_by(func.count().desc(), key).limit(5).all())


def deal_funnel():
    pipelines = Pipeline.query.filter_by(workspace_id=workspace_key()).order_by(Pipeline.id).all()
    if not pipelines:
        return None
    selected = request.args.get("pipeline", type=int)
    pipeline = next((item for item in pipelines if item.id == selected), pipelines[0])
    stages = (db.session.query(Stage.name, Stage.outcome, func.count(Deal.id).label("count_deals"),
                               func.coalesce(func.sum(Deal.amount), 0).label("amount"))
              .outerjoin(Deal, Deal.stage_id == Stage.id)
              .filter(Stage.pipeline_id == pipeline.id)
              .group_by(Stage.id, Stage.name, Stage.outcome, Stage.position)
              .order_by(Stage.position).all())
    peak = max((stage.amount for stage in stages), default=0)
    return dict(pipelines=pipelines, pipeline=pipeline, stages=stages, peak=peak,
                max_count=max((stage.count_deals for stage in stages), default=0))


def dashboard():
    days = request.args.get("days", 30, type=int)
    if days not in (1, 7, 30, 90):
        days = 30
    zone = browser_timezone()
    today = datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=days - 1)
    step = timedelta(hours=1) if days == 1 else timedelta(days=1)
    pattern = "%Y-%m-%d %H" if days == 1 else "%Y-%m-%d"
    contacts = Contact.query.filter(Contact.workspace_id == workspace_key(), Contact.deleted_at.is_(None))
    recent = contacts.filter(Contact.created_at >= start.astimezone(timezone.utc),
                             Contact.created_at < (today + timedelta(days=1)).astimezone(timezone.utc))
    if db.engine.dialect.name == "sqlite":
        # SQLite stores naive UTC timestamps and has no IANA time zone database.
        counts = Counter(browser_time(stamp).strftime(pattern)
                         for stamp, in recent.with_entities(Contact.created_at).yield_per(1000))
    else:
        bucket = func.to_char(func.timezone(zone.key, Contact.created_at),
                              "YYYY-MM-DD HH24" if days == 1 else "YYYY-MM-DD")
        counts = dict(recent.with_entities(bucket, func.count()).group_by(bucket).all())
    series = []
    for i in range(24 if days == 1 else days):
        moment = start + i * step
        series.append((moment.strftime("%H:00" if days == 1 else "%b %d"),
                       counts.get(moment.strftime(pattern), 0)))
    statuses = dict(contacts.with_entities(Contact.email_status, func.count()).group_by(Contact.email_status).all())
    total = sum(statuses.values())
    valid = statuses.get("Valid", 0)
    unchecked = statuses.get("Unverified", 0)
    quality = [("Valid", valid, "#16b394"), ("Unverified", unchecked, "#ff742e"),
               ("Other statuses", total - valid - unchecked, "#818cf8")]
    subscribed = contacts.filter_by(subscription_status="Subscribed").count()
    deals = (Deal.query.join(Stage).join(Pipeline).filter(
        Pipeline.workspace_id == workspace_key(), Stage.outcome == "open"
    ).with_entities(Pipeline.currency, func.count(Deal.id), func.sum(Deal.amount))
        .group_by(Pipeline.currency).all())
    domain = (func.substr(Contact.email, func.instr(Contact.email, "@") + 1)
              if db.engine.dialect.name == "sqlite" else func.split_part(Contact.email, "@", 2))
    rankings = [
        ("Top email domains", top_contact_values(contacts, func.lower(domain))),
        ("Top job titles", top_contact_values(contacts, Contact.job_title)),
        ("Top industries", top_contact_values(contacts, Contact.industry)),
    ]
    imports = ContactImport.query.order_by(ContactImport.created_at.desc()).limit(5).all()
    funnel = deal_funnel()
    return render_template("dashboard.html", monthly=monthly_funnel(today, funnel), title="Dashboard", active="dashboard",
                           total=total, subscribed=subscribed, quality=quality, deals=deals, funnel=funnel,
                           days=days, series=series, peak=max(n for _, n in series),
                           rankings=rankings, imports=imports, field_rows=contact_summary(contacts) if total else [])
