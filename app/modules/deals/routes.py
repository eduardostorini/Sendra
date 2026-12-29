from collections import defaultdict
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import lazyload, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import db, workspace_key
from app.modules.contacts.custom_fields import contact_fields as contact_form_fields
from app.modules.contacts.services import LIFECYCLE_STATUSES, save_contact
from app.modules.contacts.models import Contact, ContactNote, utcnow
from app.modules.segments.models import Membership, Segment, SegmentAttributes
from .models import Deal, DealEvent, DealTask, Pipeline, Stage, deal_contacts

deals_bp = Blueprint("deals", __name__, url_prefix="/s/deals", template_folder="templates")
CURRENCIES = ("USD", "BRL", "EUR", "GBP", "CAD", "AUD", "MXN")
OUTCOMES = ("open", "won", "lost")


def pipelines():
    return Pipeline.query.filter_by(workspace_id=workspace_key()).order_by(Pipeline.id)


def get_pipeline(key, lock=False):
    query = pipelines().filter(Pipeline.id == key)
    return (query.with_for_update() if lock else query).first_or_404()


def get_deal(key, lock=False):
    query = Deal.query.join(Stage).join(Pipeline).filter(Pipeline.workspace_id == workspace_key(), Deal.id == key)
    return (query.with_for_update(of=Deal) if lock else query).first_or_404()


def active_contacts():
    return Contact.query.filter_by(workspace_id=workspace_key(), deleted_at=None)


def contact_deals(contact):
    if contact.workspace_id != workspace_key() or contact.deleted_at:
        return []
    return Deal.query.join(Stage).join(Pipeline).join(deal_contacts, Deal.id == deal_contacts.c.deal_id).filter(
        Pipeline.workspace_id == contact.workspace_id, deal_contacts.c.contact_id == contact.id
    ).order_by(Deal.updated_at.desc()).all()


def render_deals(template, **values):
    return render_template("deals/" + template, title="Deals", active="deals", currencies=CURRENCIES, **values)


@deals_bp.app_template_filter("deal_amount")
def deal_amount(value, currency):
    return f"{currency} {value:,.2f}"


@deals_bp.get("")
def board():
    choices = pipelines().all()
    pipeline = get_pipeline(request.args.get("pipeline", type=int)) if "pipeline" in request.args else next(iter(choices), None)
    term = request.args.get("q", "").strip()[:180]
    columns = defaultdict(list)
    amounts = defaultdict(Decimal)
    totals = {key: Decimal(0) for key in OUTCOMES}
    rows = []
    if pipeline:
        query = Deal.query.join(Stage).filter(Stage.pipeline_id == pipeline.id).options(
            selectinload(Deal.contacts).lazyload(Contact.tags)
        )
        if term:
            pattern = "%" + term + "%"
            query = query.filter(or_(Deal.name.ilike(pattern), Deal.owner.ilike(pattern),
                Deal.contacts.any(db.and_(
                    Contact.workspace_id == workspace_key(), Contact.deleted_at.is_(None),
                    or_(Contact.email.ilike(pattern), Contact.company_name.ilike(pattern),
                        Contact.first_name.ilike(pattern), Contact.last_name.ilike(pattern))
                ))
            ))
        rows = query.order_by(Deal.updated_at.desc(), Deal.id.desc()).all()
        for deal in rows:
            columns[deal.stage_id].append(deal)
            amounts[deal.stage_id] += deal.amount
            totals[deal.stage.outcome] += deal.amount
    from app.settings import browser_time
    pending = {}
    if rows:
        pending = {key: (count, due) for key, count, due in db.session.execute(
            select(DealTask.deal_id, func.count(), func.min(DealTask.due_date))
            .where(DealTask.deal_id.in_([row.id for row in rows]), DealTask.completed_at.is_(None))
            .group_by(DealTask.deal_id))}
    return render_deals("board.html", pending=pending, today=browser_time(utcnow()).date(),
                        choices=choices, pipeline=pipeline, columns=columns,
                        amounts=amounts, totals=totals, term=term, count=len(rows))


def stage_rows(pipeline):
    ids = request.form.getlist("stage_id")
    names = request.form.getlist("stage_name")
    outcomes = request.form.getlist("outcome")
    if not 1 <= len(names) <= 40 or len(ids) != len(names) or len(names) != len(outcomes):
        raise ValueError("Provide between 1 and 40 stages.")
    existing = {str(stage.id): stage for stage in pipeline.stages}
    seen = set()
    stages = []
    for key, name, outcome in zip(ids, names, outcomes):
        name = name.strip()
        if not name or len(name) > 90 or name.casefold() in seen or outcome not in OUTCOMES:
            raise ValueError("Give every stage a unique name and a valid outcome.")
        seen.add(name.casefold())
        if key and key not in existing:
            raise ValueError("Check the selected stages and retry.")
        stages.append((existing.pop(key) if key else Stage(), name, outcome))
    for removed in existing.values():
        if Deal.query.filter_by(stage_id=removed.id).first():
            raise ValueError("Move the deals out of a stage before removing it.")
    return stages, existing.values()


@deals_bp.post("/pipelines")
@deals_bp.post("/pipelines/<int:pipeline_id>")
def save_pipeline(pipeline_id=None):
    pipeline = get_pipeline(pipeline_id, lock=True) if pipeline_id else Pipeline()
    fallback = url_for("deals.board", pipeline=pipeline_id or request.form.get("current", type=int))
    try:
        name = request.form.get("name", "").strip()
        currency = request.form.get("currency", "USD")
        if not name or len(name) > 100 or currency not in CURRENCIES:
            raise ValueError("Provide a pipeline name and a supported currency.")
        if pipeline_id and request.form.get("revision", type=int) != pipeline.revision:
            raise ValueError("Pipeline changed. Refresh before editing.")
        stages, removed = stage_rows(pipeline)
        pipeline.name, pipeline.currency = name, currency
        if pipeline_id:
            pipeline.revision += 1
            # Free the final positions before swapping two stages.
            for stage in pipeline.stages:
                if stage.id:
                    stage.position = -stage.id
            for stage in removed:
                db.session.delete(stage)
            db.session.flush()
        else:
            db.session.add(pipeline)
        for index, (stage, label, outcome) in enumerate(stages):
            stage.pipeline = pipeline
            stage.name, stage.position, stage.outcome = label, index, outcome
            db.session.add(stage)
        db.session.commit()
        return redirect(url_for("deals.board", pipeline=pipeline.id), 303)
    except (ValueError, IntegrityError) as error:
        db.session.rollback()
        flash(str(error) if isinstance(error, ValueError) else "Check the pipeline name and stage order.", "error")
        return redirect(fallback, 303)


@deals_bp.route("/<int:deal_id>/contacts/<contact_id>/edit", methods=["GET", "POST"])
def edit_contact(deal_id, contact_id):
    writing = request.method == "POST"
    deal = get_deal(deal_id, lock=writing)
    query = active_contacts().join(deal_contacts, deal_contacts.c.contact_id == Contact.id).filter(
        deal_contacts.c.deal_id == deal.id, Contact.id == contact_id)
    contact = (query.with_for_update(of=Contact) if writing else query).first_or_404()
    if not writing:
        html = render_template("contacts/_edit_fields.html", contact=contact, deal_contact=True,
                               lifecycle_statuses=LIFECYCLE_STATUSES, **contact_form_fields(contact))
        return jsonify(html=html)

    allowed = {
        "first_name", "last_name", "email", "secondary_email", "phone", "mobile_phone",
        "company_name", "job_title", "department", "industry", "website", "company_domain",
        "address", "city", "state", "country", "postal_code", "timezone", "linkedin",
        "instagram", "facebook", "twitter", "lifecycle_status", "email_status", "lead_source",
        "subscription_status", "notes",
    }
    data = {key: value for key, value in request.form.items() if key in allowed or key.startswith("custom.")}
    data.setdefault("email", contact.email)
    for key in data.keys() & allowed:
        limit = Contact.__table__.c[key].type.length
        if limit and len(data[key]) > limit:
            return jsonify(message=f"Use at most {limit} characters for {key.replace('_', ' ')}."), 400
    try:
        save_contact(data, contact, source="Deals")
    except ValueError as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 400
    except IntegrityError:
        db.session.rollback()
        return jsonify(message="Could not save the contact. Check the email address."), 409
    flash("Contact updated successfully.", "success")
    return jsonify(url=url_for(".detail", deal_id=deal.id, _anchor="person-" + contact_id))


@deals_bp.get("/contacts")
def search_contacts():
    term = request.args.get("q", "").strip()[:180]
    if not term:
        return jsonify([])
    pattern = "%" + term + "%"
    query = active_contacts().filter(or_(
        Contact.email.ilike(pattern), Contact.first_name.ilike(pattern), Contact.last_name.ilike(pattern),
        Contact.company_name.ilike(pattern), (Contact.first_name + " " + func.coalesce(Contact.last_name,"")).ilike(pattern)
    )).options(lazyload(Contact.tags)).order_by(Contact.email).limit(15)
    return jsonify([dict(id=c.id, name=c.full_name, email=c.email, company=c.company_name) for c in query])


def event(deal, kind, message):
    db.session.add(DealEvent(deal_id=deal.id, kind=kind, body=message))


def change_stage(deal, stage):
    if stage.id != deal.stage_id:
        event(deal, "moved", f"Moved from {deal.stage.name} to {stage.name}")
        deal.stage = stage


@deals_bp.post("/new")
@deals_bp.post("/<int:deal_id>/edit")
def save(deal_id=None):
    form = request.form
    pipeline = get_pipeline(form.get("pipeline_id", type=int), lock=True)
    deal = get_deal(deal_id, lock=True) if deal_id else None
    if deal and (deal.stage.pipeline_id != pipeline.id or form.get("revision", type=int) != deal.revision):
        abort(409, "Deal changed. Please reload before editing.")
    stage = Stage.query.filter_by(id=form.get("stage_id", type=int), pipeline_id=pipeline.id).first_or_404()
    name = form.get("name", "").strip()
    owner = form.get("owner", deal.owner if deal else "").strip()
    description = form.get("description", "").strip()
    ids = set(form.getlist("contact_ids"))
    try:
        amount = Decimal(form.get("amount", "").strip() or "0")
        if not amount.is_finite() or amount < 0 or amount >= 10**14 or amount.as_tuple().exponent < -2:
            raise ValueError()
        close_date = date.fromisoformat(form["close_date"]) if form.get("close_date") else None
        if not name or len(name) > 180 or len(owner) > 120 or len(description) > 10000:
            raise ValueError()
    except (ValueError, InvalidOperation):
        abort(400, "Check the deal name, amount, date and text lengths.")
    contacts = active_contacts().filter(Contact.id.in_(ids)).all() if ids else []
    if len(contacts) != len(ids):
        abort(400, "Select active contacts in this workspace.")
    if form.get("create_contact") == "1":
        fields = ("first_name", "last_name", "email", "phone", "company_name")
        data = {key: form.get("new_" + key, "").strip() for key in fields}
        if any(len(value) > Contact.__table__.c[key].type.length for key, value in data.items()):
            return jsonify(message="Check the length of the contact fields."), 400
        try:
            person = save_contact(data, source="Deals", commit=False)
        except ValueError as exc:
            db.session.rollback()
            return jsonify(message=str(exc)), 400
        except IntegrityError:
            db.session.rollback()
            return jsonify(message="Could not create the contact. Search for the email first."), 409
        contacts.append(person)
        ids.add(person.id)
    if not deal:
        deal = Deal(stage=stage, name=name)
        db.session.add(deal)
        db.session.flush()
        event(deal, "created", f"Deal created in {stage.name}")
    else:
        change_stage(deal, stage)
        event(deal, "edited", "Deal details updated")
    deal.name, deal.owner, deal.amount = name, owner, amount
    deal.description, deal.close_date = description, close_date
    deal.updated_at = utcnow()
    previous = {c.id for c in deal.people}
    for person in contacts:
        if person.id not in previous:
            event(deal, "linked", f"Linked {person.full_name}")
    for person in deal.people:
        if person.id not in ids:
            event(deal, "unlinked", f"Unlinked {person.full_name}")
    deal.contacts = contacts + [c for c in deal.contacts if c.deleted_at]
    try:
        db.session.commit()
    except StaleDataError:
        db.session.rollback()
        abort(409)
    target = url_for("deals.detail", deal_id=deal.id)
    if request.accept_mimetypes.best == "application/json":
        return jsonify(url=target)
    return redirect(target, 303)


@deals_bp.post("/<int:deal_id>/move")
def move(deal_id):
    deal = get_deal(deal_id, lock=True)
    if request.form.get("revision", type=int) != deal.revision:
        return jsonify(message="This deal changed. Refresh the board and try again."), 409
    stage = Stage.query.filter_by(id=request.form.get("stage_id", type=int),
                                  pipeline_id=deal.stage.pipeline_id).first_or_404()
    change_stage(deal, stage)
    try:
        db.session.commit()
    except StaleDataError:
        db.session.rollback()
        return jsonify(message="This deal changed. Refresh the board and try again."), 409
    if request.accept_mimetypes.best == "application/json":
        return jsonify(stage=deal.stage_id, revision=deal.revision)
    return redirect(url_for("deals.detail", deal_id=deal.id), 303)


def task_dates(today):
    choices = [(label, today + timedelta(days=days)) for label, days in (
        ("Today", 0), ("Tomorrow", 1), ("2 days", 2), ("3 days", 3), ("1 week", 7))]
    for offset in range(1, 7):
        year, month = divmod(today.year * 12 + today.month - 1 + offset, 12)
        day = min(today.day, monthrange(year, month + 1)[1])
        choices.append(("1 month" if offset == 1 else f"{offset} months", date(year, month + 1, day)))
    return choices


@deals_bp.post("/<int:deal_id>/tasks")
def add_task(deal_id):
    from app.settings import browser_time
    deal = get_deal(deal_id, lock=True)
    body = request.form.get("body", "").strip()
    choices = task_dates(browser_time(utcnow()).date())
    due = next((day for _, day in choices if day.isoformat() == request.form.get("due_date")), None)
    if not body or len(body) > 10000 or not due:
        flash("Enter a task and select a valid due date.", "error")
    else:
        db.session.add(DealTask(deal_id=deal.id, body=body, due_date=due))
        deal.updated_at = utcnow()
        db.session.commit()
    return redirect(url_for(".detail", deal_id=deal.id, _anchor="history"), 303)


@deals_bp.post("/<int:deal_id>/tasks/<int:task_id>")
def task_status(deal_id, task_id):
    deal = get_deal(deal_id, lock=True)
    task = DealTask.query.filter_by(deal_id=deal.id, id=task_id).first_or_404()
    action = request.form.get("action")
    if action == "delete":
        db.session.delete(task)
    elif action == "edit":
        from app.settings import browser_time
        body = request.form.get("body", "").strip()
        allowed = {day.isoformat(): day for _, day in task_dates(browser_time(utcnow()).date())}
        allowed[task.due_date.isoformat()] = task.due_date
        due = allowed.get(request.form.get("due_date"))
        if not body or len(body) > 10000 or not due:
            abort(400, "Enter a task and a valid due date.")
        task.body, task.due_date = body, due
    elif action in ("complete", "reopen"):
        if bool(task.completed_at) == (action == "complete"):
            return redirect(url_for(".detail", deal_id=deal.id, _anchor="history"), 303)
        task.completed_at = utcnow() if action == "complete" else None
    else:
        abort(400)
    deal.updated_at = utcnow()
    db.session.commit()
    return redirect(url_for(".detail", deal_id=deal.id, _anchor="history"), 303)


@deals_bp.post("/<int:deal_id>/notes")
def note(deal_id):
    deal = get_deal(deal_id, lock=True)
    body = request.form.get("body", "").strip()
    if not body or len(body) > 10000:
        flash("Enter a note between 1 and 10,000 characters.", "error")
    else:
        event(deal, "note", body)
        deal.updated_at = utcnow()
        db.session.commit()
    return redirect(url_for("deals.detail", deal_id=deal_id, _anchor="history"), 303)


@deals_bp.get("/<int:deal_id>")
def detail(deal_id):
    deal = get_deal(deal_id)
    people = {c.id: c for c in deal.people}
    history = [(event.created_at, event.kind, event.body, None) for event in
               DealEvent.query.filter_by(deal_id=deal.id).order_by(DealEvent.id.desc())]
    for note in ContactNote.query.filter(ContactNote.contact_id.in_(people)):
        history.append((note.created_at, "contact", note.body, people[note.contact_id]))
    for person in people.values():
        if person.notes:
            history.append((person.created_at, "internal", person.notes, person))
    history.sort(key=lambda item: item[0], reverse=True)
    extra = {row.contact_id: row.attributes for row in SegmentAttributes.query.filter(SegmentAttributes.contact_id.in_(people))}
    segments = {}
    for contact_id, name in db.session.execute(select(Membership.contact_id, Segment.name).join(
        Segment, Membership.segment_id == Segment.id
    ).where(Membership.contact_id.in_(people), Segment.workspace_id == workspace_key()).order_by(Segment.name)):
        segments.setdefault(contact_id, []).append(name)
    from app.settings import browser_time
    today = browser_time(utcnow()).date()
    tasks = DealTask.query.filter_by(deal_id=deal.id).order_by(
        DealTask.completed_at.is_not(None), DealTask.due_date, DealTask.id).all()
    return render_deals("detail.html", tasks=tasks, today=today, due_options=task_dates(today),
                        deal=deal, pipeline=deal.stage.pipeline, people=people.values(),
                        history=history, extra=extra, segments=segments, contact_fields=Contact.__table__.columns)

