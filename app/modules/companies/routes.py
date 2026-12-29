from datetime import datetime, timedelta, timezone
from math import ceil
from itertools import chain

from flask import Blueprint, abort, jsonify, redirect, render_template, request
from sqlalchemy import case, func, select

from app.modules.directory_export import stream_csv
from app.extensions import db, workspace_key
from app.modules.contacts.models import Contact
from app.modules.tables import apply_filters, day_value, ordering, query_link, suggestions


companies_bp = Blueprint("companies", __name__, url_prefix="/s/companies", template_folder="templates")


def company_members(*criteria, workspace_id=None):
    # Use the registered domain before the website. Never group by personal email.
    source = func.lower(func.trim(func.coalesce(
        func.nullif(func.trim(Contact.company_domain), ""), Contact.website, ""
    )))
    if db.engine.dialect.name == "postgresql":
        host = func.regexp_replace(source, r"^(https?://|//)?(www\.)?", "")
        host = func.regexp_replace(host, r"[:/?#].*$", "")
        domain = case((host.op("~")(r"^[^@[:space:]/.]+(\.[^@[:space:]/.]+)+$"), host))
    else:
        db.session.connection().connection.driver_connection.create_function(
            "business_host", 1, lambda value: Contact(website=value).business_domain or None
        )
        domain = func.business_host(source)
    name = func.nullif(func.trim(Contact.company_name), "")
    base = select(
        Contact.id, name.label("name"), domain.label("domain"),
        func.nullif(func.trim(Contact.industry), "").label("industry"),
        func.nullif(func.trim(Contact.country), "").label("country"), Contact.created_at,
    ).where(Contact.workspace_id == (workspace_id or workspace_key()), Contact.deleted_at.is_(None), *criteria).cte("businesses")
    # A name without a website can join a known company only if its domain is unambiguous.
    by_name = func.coalesce(func.lower(base.c.name), base.c.id)
    first = func.min(base.c.domain).over(partition_by=by_name)
    last = func.max(base.c.domain).over(partition_by=by_name)
    resolved = func.coalesce(base.c.domain, case((first == last, first)))
    return select(base, func.coalesce("domain:" + resolved, "name:" + func.lower(base.c.name)).label("key")).where(
        base.c.name.is_not(None) | base.c.domain.is_not(None)
    ).cte("members")


def company_key_for(contact):
    if contact.deleted_at or not (contact.company_name or contact.business_domain):
        return None
    # Only namesakes can affect the domain resolution for this profile.
    name = func.lower(func.trim(Contact.company_name))
    same_name = name == func.lower(func.trim(contact.company_name)) if contact.company_name else Contact.id == contact.id
    members = company_members(same_name)
    return db.session.scalar(select(members.c.key).where(members.c.id == contact.id))


@companies_bp.post("/export/stream", endpoint="export_stream")
@companies_bp.get("")
@companies_bp.get("/suggestions", endpoint="company_suggestions")
def list_companies():
    args = request.args
    page = max(1, args.get("page", 1, type=int))
    size = args.get("per_page", 25, type=int)
    if size not in (25, 50, 100, 250, 500):
        size = 25

    members = company_members()
    c = members.c
    key = args.get("company")
    if key and request.method == "GET":
        query = Contact.query.join(members, Contact.id == c.id).filter(c.key == key)
        results = query.order_by(Contact.first_name, Contact.id).paginate(page=page, per_page=size, error_out=False)
        if not results.items:
            abort(404)
        return render_template("companies/members.html", active="companies", results=results,
                               link=query_link, back=query_link(company=None), company=results.items[0])

    groups = select(
        c.key, func.min(c.name).label("name"), func.max(c.domain).label("domain"),
        func.min(c.industry).label("industry"), func.min(c.country).label("country"),
        func.count().label("people"), func.min(c.created_at).label("created"),
    ).group_by(c.key).cte("companies")
    g = groups.c
    since = datetime.now(timezone.utc) - timedelta(days=30)
    filters = {"all": True, "recent": g.created >= since, "multiple": g.people > 1,
               "missing": g.domain.is_(None)}
    tab = args.get("tab", "all")
    if tab not in filters:
        tab = "all"
    query = select(groups, func.count().over().label("matches")).where(filters[tab])
    term = args.get("q", "").strip()
    if term:
        match = "%" + term + "%"
        query = query.where(g.name.ilike(match) | g.domain.ilike(match) |
                            g.industry.ilike(match) | g.country.ilike(match))
    columns = {"name": func.coalesce(g.name, g.domain), "domain": g.domain, "people": g.people,
               "industry": g.industry, "country": g.country, "created": day_value(g.created)}
    if request.endpoint == "companies.company_suggestions":
        return suggestions(query, columns)
    query = apply_filters(query, columns, args)
    columns["name"] = func.lower(columns["name"])
    columns["created"] = g.created
    order = ordering(args, columns, "people")
    query = query.order_by(order, g.key)
    if request.method == "POST":
        scope = request.form.get("scope")
        if scope == "selected":
            keys = request.form.getlist("company_ids")
            if not 1 <= len(keys) <= 500:
                return jsonify(error="Select companies to export."), 400
            query = query.where(g.key.in_(keys))
        elif scope != "filtered":
            return jsonify(error="Choose an export scope."), 400

        def load_rows():
            rows = iter(db.session.execute(query.execution_options(yield_per=500)))
            first = next(rows, None)
            if first is None:
                return 0, ()
            return first.matches, (
                (row.name or row.domain, row.domain, row.people, row.industry, row.country,
                 row.created.isoformat() if row.created else "")
                for row in chain((first,), rows)
            )

        return stream_csv(["company_name", "domain", "contacts", "industry", "country", "first_added"], load_rows)

    rows = db.session.execute(query.limit(size).offset((page - 1) * size)).all()
    if not rows and page > 1:
        return redirect(query_link())
    total = rows[0].matches if rows else 0
    metrics = db.session.execute(select(
        func.count().label("total"), func.count(g.domain).label("domains"),
        func.coalesce(func.sum(g.people), 0).label("contacts"),
        func.count().filter(g.people > 1).label("multiple"),
    )).one()
    return render_template("companies/list.html", active="companies", rows=rows, metrics=metrics,
                           tab=tab, term=term, size=size, page=page, total=total,
                           pages=ceil(total / size), link=query_link)
