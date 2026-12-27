from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import lazyload, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import db
from app.modules.contacts.models import Contact, ContactNote, utcnow
from app.modules.segments.models import Membership, Segment, SegmentAttributes
from .models import Deal, DealEvent, Pipeline, Stage, deal_contacts

deals_bp = Blueprint("deals", __name__, url_prefix="/s/deals", template_folder="templates")
WORKSPACE = "default"
CURRENCIES = ("USD", "BRL", "EUR", "GBP", "CAD", "AUD", "MXN")
OUTCOMES = ("open", "won", "lost")


def pipelines():
    return Pipeline.query.filter_by(workspace_id=WORKSPACE).order_by(Pipeline.id)


def get_pipeline(key, lock=False):
    query = pipelines().filter(Pipeline.id == key)
    return (query.with_for_update() if lock else query).first_or_404()


def get_deal(key, lock=False):
    query = Deal.query.join(Stage).join(Pipeline).filter(Pipeline.workspace_id == WORKSPACE, Deal.id == key)
    return (query.with_for_update(of=Deal) if lock else query).first_or_404()


def active_contacts():
    return Contact.query.filter_by(workspace_id=WORKSPACE, deleted_at=None)


def contact_deals(contact):
    if contact.workspace_id != WORKSPACE or contact.deleted_at:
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
                    Contact.workspace_id == WORKSPACE, Contact.deleted_at.is_(None),
                    or_(Contact.email.ilike(pattern), Contact.company_name.ilike(pattern),
                        Contact.first_name.ilike(pattern), Contact.last_name.ilike(pattern))
                ))
            ))
        rows = query.order_by(Deal.updated_at.desc(), Deal.id.desc()).all()
        for deal in rows:
            columns[deal.stage_id].append(deal)
            amounts[deal.stage_id] += deal.amount
            totals[deal.stage.outcome] += deal.amount
    return render_deals("board.html", choices=choices, pipeline=pipeline, columns=columns,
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
        if pipeline_id and currency != pipeline.currency and Deal.query.join(Stage).filter(Stage.pipeline_id == pipeline_id).first():
            raise ValueError("Currency is fixed once a pipeline has deals.")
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
    owner = form.get("owner", "").strip()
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
    return redirect(url_for("deals.detail", deal_id=deal.id), 303)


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
    ).where(Membership.contact_id.in_(people), Segment.workspace_id == WORKSPACE).order_by(Segment.name)):
        segments.setdefault(contact_id, []).append(name)
    return render_deals("detail.html", deal=deal, pipeline=deal.stage.pipeline, people=people.values(),
                        history=history, extra=extra, segments=segments, contact_fields=Contact.__table__.columns)

