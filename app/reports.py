"""Reports, scoped to the current workspace."""
import csv
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from io import StringIO

from flask import Response, render_template, request
from sqlalchemy import case, distinct, func, select

from .extensions import db, workspace_key
from .modules.contacts.validators import safe_csv_value
from .modules.deliverability.models import Outcome
from .modules.drip.models import DripMessage
from .modules.emails.models import CampaignDelivery
from .settings import browser_time, browser_timezone

from .modules.automations.routes import Automation, AutomationRun
from .modules.contacts.models import Contact, ContactActivity
from .modules.deals.models import Deal, Pipeline, Stage, deal_contacts
from .modules.website.models import PageView

REPORTS = {
    "overview": "Email overview", "automations": "Automations", "sales": "Sales engagement",
    "contact-trends": "Contact trends", "contact-performance": "Contact performance",
    "fields": "Field analysis", "locations": "Geolocated contacts",
    "campaigns": "Campaigns", "whatsapp": "WhatsApp", "site": "Website",
    "deals": "Deals", "revenue": "Marketing revenue", "ecommerce": "Ecommerce dashboard",
}
SNAPSHOTS = {"automations", "fields", "locations", "ecommerce"}


def report_data(view, workspace, start, end):
    active = (Contact.workspace_id == workspace, Contact.deleted_at.is_(None))
    count = func.count()

    def period(column):
        return column >= start.astimezone(timezone.utc), column < end.astimezone(timezone.utc)

    def table(description, headings, query):
        return description, headings.split("|"), query

    if view == "automations":
        return table("Current runs by workflow and status.", "Workflow|Enabled|Run status|Contacts",
                     select(Automation.name, Automation.enabled, func.coalesce(AutomationRun.status, "No runs"),
                            func.count(AutomationRun.contact_id)).outerjoin(AutomationRun)
                     .where(Automation.workspace_id == workspace)
                     .group_by(Automation.id, Automation.name, Automation.enabled, AutomationRun.status)
                     .order_by(Automation.name))
    if view == "contact-trends":
        date = func.date(Contact.created_at) if db.engine.dialect.name == "sqlite" else func.date(
            func.timezone(start.tzinfo.key, Contact.created_at))
        if db.engine.dialect.name == "sqlite":
            date = Contact.created_at
        counts = Counter()
        for stamp, n in db.session.execute(select(date, count).where(*active, *period(Contact.created_at)).group_by(date)):
            counts[browser_time(stamp).date() if isinstance(stamp, datetime) else stamp] += n
        total = db.session.scalar(select(count).select_from(Contact).where(*active, Contact.created_at < start.astimezone(timezone.utc)))
        rows = []
        for i in range((end.date() - start.date()).days):
            day = start.date() + timedelta(days=i)
            total += counts[day]
            rows.append((day, counts[day], total))
        return "Contacts by creation date. Deleted contacts are excluded throughout.", ["Date", "New contacts", "Cumulative"], rows
    if view == "fields":
        names = "email phone mobile_phone company_name job_title industry website city state country lead_source lifecycle_status subscription_status".split()
        columns = [func.count(func.nullif(func.trim(getattr(Contact, name)), "")) for name in names]
        total, *values = db.session.execute(select(count, *columns).where(*active)).one()
        rows = [(name.replace("_", " ").title(), n, total-n, rate(n, total)) for name, n in zip(names, values)]
        return f"Field coverage across {total:,} current contacts.", ["Field", "Filled", "Missing", "Coverage"], rows
    if view == "locations":
        groups = [func.coalesce(func.nullif(func.trim(col), ""), "Unknown") for col in (Contact.country, Contact.state, Contact.city)]
        return table("Locations from contact address fields.", "Country|State|City|Contacts",
                     select(*groups, count).where(*active).group_by(*groups).order_by(count.desc(), *groups))
    if view == "whatsapp":
        return table("Chat links recorded on contact profiles.", "Email|Contact ID|Link events",
                     select(Contact.email, Contact.id, count).join(ContactActivity)
                     .where(*active, ContactActivity.type == "whatsapp_link", *period(ContactActivity.created_at))
                     .group_by(Contact.id, Contact.email).order_by(count.desc(), Contact.id))
    if view == "site":
        return table("Traffic by page URL.", "Page|Views|Unique visitors|Identified contacts",
                     select(PageView.url, count, func.count(distinct(PageView.visitor_id)), func.count(distinct(PageView.contact_id)))
                     .where(PageView.workspace_id == workspace, *period(PageView.created_at))
                     .group_by(PageView.url).order_by(count.desc(), PageView.url))
    if view in ("deals", "revenue"):
        groups = [Pipeline.name, Stage.name, Stage.outcome, Pipeline.currency]
        note = "Deals created in this period by current stage."
        labels = "Pipeline|Stage|Outcome|Currency|Deals|Value"
        query = select().select_from(Deal).join(Stage).join(Pipeline).where(
            Pipeline.workspace_id == workspace, *period(Deal.created_at))
        if view == "revenue":
            source = func.coalesce(func.nullif(func.trim(Contact.lead_source), ""), "Unknown")
            origins = select(deal_contacts.c.deal_id, case(
                (func.count(distinct(source)) > 1, "Multiple sources"), else_=func.min(source)
            ).label("origin")).join(Contact).where(*active).group_by(deal_contacts.c.deal_id).subquery()
            query = query.outerjoin(origins, origins.c.deal_id == Deal.id).where(Stage.outcome == "won")
            groups = [func.coalesce(origins.c.origin, "Unattributed"), Pipeline.currency]
            labels = "Lead source|Currency|Won deals|Won value"
            note = "Currently won deals created in this period. Each deal counts once by linked contact source."
        return table(note, labels, query.add_columns(*groups, count, func.sum(Deal.amount))
                     .group_by(*groups).order_by(*groups))
    if view in ("sales", "contact-performance"):
        groups = [Contact.lifecycle_status] if view == "sales" else [Contact.email, Contact.id]
        labels = "Lifecycle stage" if view == "sales" else "Email|Contact ID"
        columns = [func.count(distinct(Contact.id)), count,
                   func.count().filter(func.coalesce(CampaignDelivery.opened, DripMessage.opened)),
                   func.count().filter(func.coalesce(CampaignDelivery.clicked, DripMessage.clicked)),
                   func.count().filter(CampaignDelivery.replied)]
        return table("Campaign and drip sends by send date. Interactions count recorded events per message.",
                     labels + ("|Contacts" if view == "sales" else "") + "|Sent|Opened|Clicked|Replied",
                     select(*groups, *(columns if view == "sales" else columns[1:])).select_from(Outcome)
                     .outerjoin(CampaignDelivery, CampaignDelivery.token == Outcome.token)
                     .outerjoin(DripMessage, DripMessage.token == Outcome.token)
                     .join(Contact, Contact.id == func.coalesce(CampaignDelivery.contact_id, DripMessage.contact_id))
                     .where(*active, Outcome.workspace_id == workspace, Outcome.state.in_(("sent", "accepted")),
                            Outcome.created >= start.astimezone(timezone.utc).replace(tzinfo=None),
                            Outcome.created < end.astimezone(timezone.utc).replace(tzinfo=None))
                     .group_by(*groups).order_by(columns[-1].desc(), columns[-2].desc(), count.desc(), *groups))
    return "Analyze a CSV export from your store in this browser.", [], []


def rate(hits, tracked):
    return f"{hits / tracked:.1%}" if tracked else "—"


# The metric index identifies the column visualized in each table.
METRIC = {"automations": 3, "sales": 2, "contact-performance": 2, "locations": 3,
          "whatsapp": 2, "site": 1, "deals": 4, "revenue": 2, "fields": 1}


def report_summary(view, rows):
    if view == "contact-trends":
        added = sum(row[1] for row in rows)
        return len(rows), 0, [("Current contacts", rows[-1][2]), ("Added", added),
                              ("Daily average", round(added / len(rows), 1)), ("Best day", max(r[1] for r in rows))]
    if view == "fields":
        total = rows[0][1] + rows[0][2]
        return len(rows), total, [("Contacts", total), ("Fields", len(rows)),
                                  ("Overall coverage", rate(sum(r[1] for r in rows), total * len(rows))),
                                  ("Missing values", sum(r[2] for r in rows))]
    if view == "ecommerce":
        return 0, 0, []
    data = rows.order_by(None).subquery()
    cols = list(data.c)
    metric = cols[METRIC[view]]
    count = func.count()

    def unique(index):
        return func.count(distinct(cols[index]))

    def total(index):
        return func.sum(cols[index])

    cards = {
        "automations": lambda: [("Workflows", unique(0)), ("Enabled", unique(0).filter(cols[1].is_(True))),
                        ("Runs", total(3))],
        "locations": lambda: [("Contacts", total(3)), ("Countries", unique(0).filter(cols[0] != "Unknown")),
                      ("Missing city", total(3).filter(cols[2] == "Unknown"))],
        "site": lambda: [("Page views", total(1)), ("URLs", count), ("Top page views", func.max(metric))],
        "whatsapp": lambda: [("Linked contacts", count), ("Link events", total(2)), ("Repeat links", count.filter(cols[2] > 1))],
        "sales": lambda: [("Contacts", total(1)), ("Sent", total(2)), ("Clicked", total(4)), ("Replied", total(5))],
        "contact-performance": lambda: [("Recipients", count), ("Opened", total(3)), ("Clicked", total(4)), ("Replied", total(5))],
        "deals": lambda: [("Deals", total(4)), ("Open", total(4).filter(cols[2] == "open")),
                  ("Won", total(4).filter(cols[2] == "won")), ("Lost", total(4).filter(cols[2] == "lost"))],
        "revenue": lambda: [("Won deals", total(2)), ("Sources", unique(0)), ("Currencies", unique(1))],
    }[view]()
    size, peak, *values = db.session.execute(select(count, func.max(metric), *(expr for _, expr in cards))
                                            .select_from(data)).one()
    return size, peak, [(item[0], value or 0) for item, value in zip(cards, values)]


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
    view = request.args.get("view", "overview")
    if view not in REPORTS:
        view = "overview"
    context = dict(view=view, catalog=REPORTS, days=days, first=first, today=today, zone=zone.key)
    if view not in ("overview", "campaigns"):
        note, headings, rows = report_data(view, workspace, start, end)
        paged = hasattr(rows, "limit")
        sort = request.args.get("sort", -1, type=int)
        descending = request.args.get("direction") == "desc"
        if paged and 0 <= sort < len(headings):
            col = list(rows.selected_columns)[sort]
            rows = rows.order_by(None).order_by(col.desc() if descending else col.asc(), *list(rows.selected_columns))
        if headings and request.args.get("export") == "csv":
            if hasattr(rows, "limit"):
                rows = db.session.execute(rows)
            output = StringIO()
            writer = csv.writer(output)
            writer.writerow(headings)
            for row in rows:
                writer.writerow(map(safe_csv_value, row))
            return Response(output.getvalue(), mimetype="text/csv", headers={
                "Content-Disposition": f"attachment; filename={view}-{today}.csv"})
        size, peak, cards = report_summary(view, rows)
        limit = 90 if view == "contact-trends" else 50
        page = max(1, min(request.args.get("page", 1, type=int), (size + limit - 1) // limit))
        offset = (page - 1) * limit
        results = db.session.execute(rows.limit(limit).offset(offset)).all() if paged else rows[offset:offset+limit]
        return render_template("report_detail.html", **context, title=REPORTS[view], active="reports",
                               dated=view not in SNAPSHOTS, note=note, headings=headings,
                               cards=cards, peak=peak, metric=METRIC.get(view), paged=paged, sort=sort,
                               descending=descending, rows=results, page=page, size=size, limit=limit)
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

    if view == "campaigns":
        query = query.where(CampaignDelivery.token.is_not(None))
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
    return render_template("reports.html", view=view, catalog=REPORTS, active="reports", title="Reports", days=days, domain=domain,
                           domains=domains, daily=daily, peak=max(1, max(c["attempts"] for c in daily.values())),
                           rows=rows, totals=totals, providers=providers.most_common(5), rate=rate,
                           zone=zone.key, first=first, today=today)
