"""Email activity by send date, scoped to the current workspace."""
import csv
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from io import StringIO

from flask import Response, render_template, request
from sqlalchemy import func, select

from .extensions import db, workspace_key
from .modules.contacts.validators import safe_csv_value
from .modules.deliverability.models import Outcome
from .modules.drip.models import DripMessage
from .modules.emails.models import CampaignDelivery
from .settings import browser_time, browser_timezone


def rate(hits, tracked):
    return f"{hits / tracked:.1%}" if tracked else "—"


def reports():
    days = request.args.get("days", 30, type=int)
    if days not in (7, 30, 90):
        days = 30
    zone = browser_timezone()
    today = datetime.now(zone).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first, datetime.min.time(), tzinfo=zone)
    end = start + timedelta(days=days)
    workspace = workspace_key()
    domains = db.session.scalars(select(Outcome.domain).where(
        Outcome.workspace_id == workspace
    ).distinct().order_by(Outcome.domain)).all()
    domain = request.args.get("domain", "")
    if domain and domain not in domains:
        domain = ""

    # Outcome.created is stored as naive UTC. Group by local day on PostgreSQL.
    sqlite = db.engine.dialect.name == "sqlite"
    day = Outcome.created if sqlite else func.date(func.timezone(zone.key, func.timezone("UTC", Outcome.created)))
    sent = Outcome.state.in_(("sent", "accepted"))
    fields = {
        "opened": func.coalesce(CampaignDelivery.opened, DripMessage.opened),
        "clicked": func.coalesce(CampaignDelivery.clicked, DripMessage.clicked),
        "replied": CampaignDelivery.replied,
    }
    metrics = [
        func.count().label("attempts"),
        func.count().filter(sent).label("sent"),
        func.count().filter(Outcome.state == "pending").label("pending"),
        func.count().filter(Outcome.state.in_(("hard", "soft", "rejected"))).label("failed"),
        func.count().filter(Outcome.complaint.is_(True)).label("complaints"),
    ]
    for key, column in fields.items():
        metrics.extend([func.count(column).filter(sent).label(key + "_tracked"),
                        func.count().filter(sent, column.is_(True)).label(key)])
    query = select(day, Outcome.campaign, Outcome.provider, *metrics).select_from(Outcome).outerjoin(
        CampaignDelivery, CampaignDelivery.token == Outcome.token
    ).outerjoin(DripMessage, DripMessage.token == Outcome.token).where(
        Outcome.workspace_id == workspace,
        Outcome.created >= start.astimezone(timezone.utc).replace(tzinfo=None),
        Outcome.created < end.astimezone(timezone.utc).replace(tzinfo=None),
    ).group_by(day, Outcome.campaign, Outcome.provider)
    if domain:
        query = query.where(Outcome.domain == domain)

    daily = {first + timedelta(days=i): Counter() for i in range(days)}
    campaigns, providers = defaultdict(Counter), Counter()
    totals = Counter()
    keys = [metric.key for metric in metrics]
    for timestamp, name, provider, *values in db.session.execute(query):
        date = browser_time(timestamp).date() if sqlite else timestamp
        counts = dict(zip(keys, values))
        daily[date].update(counts)
        campaigns[name].update(counts)
        providers[provider] += counts["attempts"]
        totals.update(counts)
    rows = sorted(campaigns.items(), key=lambda pair: (-pair[1]["attempts"], pair[0]))
    if request.args.get("export") == "csv":
        output = StringIO()
        writer = csv.writer(output)
        writer.writerow(["Campaign", "Attempts", "Sent", "Pending", "Failed", "Complaints",
                         "Opens", "Open tracked", "Clicks", "Click tracked", "Replies", "Reply tracked"])
        for name, stats in rows:
            writer.writerow([safe_csv_value(name), stats["attempts"], stats["sent"], stats["pending"],
                             stats["failed"], stats["complaints"],
                             *(stats[field] for key in fields for field in (key, key + "_tracked"))])
        return Response(output.getvalue(), mimetype="text/csv", headers={
            "Content-Disposition": f"attachment; filename=reports-{first}-{today}.csv"})
    return render_template("reports.html", active="reports", title="Reports", days=days, domain=domain,
                           domains=domains, daily=daily, peak=max(1, max(c["attempts"] for c in daily.values())),
                           rows=rows, totals=totals, providers=providers.most_common(5), rate=rate,
                           zone=zone.key, first=first, today=today)
