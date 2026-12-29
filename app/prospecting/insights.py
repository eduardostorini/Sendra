"""Aggregate in SQL, isolate by workspace and retain attribution to the user who initiated the action."""

from collections import Counter
from datetime import timedelta
from sqlalchemy import select, func

from app.extensions import db
from app.modules.contacts.models import Contact, utcnow
from app.modules.segments.models import Membership, Segment
from .models import Record, Run, Origin
from .service import meter, iso, rights


def overview_data(workspace, args, actor, cfg):
    days = max(1, min(365, args.get("days", 30, type=int)))
    since = utcnow() - timedelta(days=days - 1)
    since = since.replace(hour=0, minute=0, second=0, microsecond=0)
    owner = args.get("user", type=int)
    if "manage" not in rights(workspace, actor, cfg):
        owner = actor
    log = Record.query.filter(Record.workspace_id == workspace, Record.created >= since)
    jobs = Run.query.filter(Run.workspace_id == workspace, Run.created >= since)
    cohort = (
        select(Contact.id)
        .join(Origin, Origin.contact_id == Contact.id)
        .where(
            Origin.workspace_id == workspace,
            Origin.received >= since,
            Contact.deleted_at.is_(None),
            Contact.workspace_id == workspace,
        )
    )
    if owner is not None:
        log = log.filter(Record.user_id == owner)
        jobs = jobs.filter(Run.user_id == owner)
        cohort = cohort.where(Origin.seller == owner)
    stats = Counter()
    totals = log.with_entities(Record.action, func.sum(Record.count), func.sum(Record.cost)).group_by(
        Record.action
    )
    for name, n, charge in totals:
        stats["spent"] += charge or 0
        if name in ("search-person", "search-company", "enrich-person", "enrich-company"):
            stats[name] += n or 0
    for kind, operation, summary in jobs.with_entities(Run.kind, Run.operation, Run.summary).yield_per(250):
        if operation in ("search", "auto"):
            stats["people" if kind == "person" else "companies"] += summary.get("found", 0)
        else:
            for key in (
                "emails",
                "phones",
                "duplicate",
                "enriched",
                "updated",
                "created",
                "missing",
                "blocked",
                "conflict",
            ):
                stats[key] += summary.get(key, 0)
    stats["imported"] = stats["created"]
    stats["balance"] = cfg.account.get("remaining")
    stats["cost"] = round(stats["spent"] / stats["created"], 2) if stats["created"] else None
    attempts = stats["enrich-person"] + stats["enrich-company"]
    stats["rate"] = round(100 * stats["enriched"] / attempts, 1) if attempts else None
    stats["duplicate"] += stats["conflict"]
    series = {}
    axis = [str((since + timedelta(days=i)).date()) for i in range(days)]
    for field, metric in (("imports", func.sum(Record.count)), ("credits", func.sum(Record.cost))):
        q = log.filter_by(action="created") if field == "imports" else log
        date = func.date(Record.created)
        values = {str(day): int(n) for day, n in q.with_entities(date, metric).group_by(date)}
        series[field] = {day: values.get(day, 0) for day in axis}

    def breakdown(column):
        count = func.count()
        label = func.coalesce(func.nullif(column, ""), "Sem informação")
        return dict(
            db.session.execute(
                select(label, count)
                .where(Contact.id.in_(cohort))
                .group_by(label)
                .order_by(count.desc())
                .limit(12)
            ).all()
        )

    series.update(role=breakdown(Contact.job_title), location=breakdown(Contact.country))
    segments = (
        select(Segment.name, func.count())
        .join(Membership, Membership.segment_id == Segment.id)
        .where(Segment.workspace_id == workspace, Membership.contact_id.in_(cohort))
        .group_by(Segment.id, Segment.name)
        .order_by(func.count().desc())
        .limit(12)
    )
    series["lists"] = dict(db.session.execute(segments).all())
    size = Counter()
    employers = set()
    for entry in log.filter(
        Record.action.in_(("search-company", "search-person", "enrich-company", "enrich-person"))
    ).yield_per(250):
        for ref, total in entry.info.get("sizes", {}).items():
            if ref not in employers:
                size[total] += 1
                employers.add(ref)
    series["staff"] = dict(size)
    credits = log.filter(Record.cost > 0).order_by(Record.id.desc()).limit(100)
    rows = [
        dict(action=r.action, user=r.user_id, stamp=iso(r.created), count=r.count, cost=r.cost, run=r.run_id)
        for r in credits
    ]
    return dict(stats=stats, charts=series, rows=rows, account=meter(cfg))


def buckets(rows):
    from .service import digest

    output = {}
    for row in rows:
        size = row.get("staff")
        employer = row.get("org") or row.get("domain")
        if size and employer:
            band = str(size)[:40]
            if str(size).isnumeric():
                n = int(size)
                band = next(
                    (
                        name
                        for high, name in (
                            (10, "1–10"),
                            (50, "11–50"),
                            (200, "51–200"),
                            (500, "201–500"),
                            (1000, "501–1000"),
                        )
                        if n <= high
                    ),
                    "1001+",
                )
            output[digest(employer)[:20]] = band
    return output
