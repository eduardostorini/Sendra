from calendar import monthrange
from datetime import datetime, timedelta, timezone
from itertools import accumulate

from flask import request
from sqlalchemy import func

from .extensions import db, workspace_key
from .modules.contacts.models import Contact
from .modules.deals.models import Deal, Stage
from .modules.website.models import PageView
from .settings import browser_time


def monthly_funnel(today, funnel):
    first = today.replace(day=1)
    try:
        month = datetime.strptime(request.args.get("month", ""), "%Y-%m").replace(tzinfo=today.tzinfo)
        if 1900 <= month.year and month <= first:
            first = month
    except ValueError:
        pass
    previous = (first - timedelta(days=1)).replace(day=1)
    length = monthrange(first.year, first.month)[1]
    last = min(first + timedelta(days=length), today + timedelta(days=1))
    start, end = previous.astimezone(timezone.utc), last.astimezone(timezone.utc)
    workspace = workspace_key()

    def series(query, stamp, visitor=False):
        query = query.filter(stamp >= start, stamp < end)
        if visitor:
            # Count each visitor on their first visit in each month.
            visits = query.with_entities(func.min(stamp).label("seen")).group_by(
                PageView.visitor_id, stamp >= first.astimezone(timezone.utc)).subquery()
            stamp = visits.c.seen
            query = db.session.query(stamp)
        counts = [0] * ((last - previous).days)
        if db.engine.dialect.name == "sqlite":
            for value, in query.with_entities(stamp):
                counts[(browser_time(value).date() - previous.date()).days] += 1
        else:
            day = func.date(func.timezone(today.tzinfo.key, stamp))
            for value, n in query.with_entities(day, func.count()).group_by(day):
                counts[(value - previous.date()).days] = n
        split = (first - previous).days
        return dict(current=list(accumulate(counts[split:])), prior=list(accumulate(counts[:split])))

    data = [
        series(PageView.query.filter_by(workspace_id=workspace), PageView.created_at, True),
        series(Contact.query.filter_by(workspace_id=workspace, deleted_at=None), Contact.created_at),
    ]
    deals = Deal.query.join(Stage).filter(Stage.pipeline_id == (funnel["pipeline"].id if funnel else None))
    data.extend([series(deals, Deal.created_at), series(deals.filter(Stage.outcome == "won"), Deal.created_at)])
    for item in data:
        prior = item["prior"][:len(item["current"])]
        item["prior"] = prior
        item["total"] = item["current"][-1]
        item["change"] = item["total"] - prior[-1]
    return dict(data=data, length=length, month=first, previous=previous, today=today)
