from hmac import compare_digest

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import func, select
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import csrf, db, workspace_key

from ..contacts.models import Contact, ContactActivity, Tag
from ..contacts.validators import normalize_email
from ..emails.models import EmailDraft
from ..segments.models import Segment, SegmentAttributes
from .models import PointEntry, PointRule, PointRun, PointTrigger
from .scoring import (
    ACTIONS,
    ADJUST,
    ALIASES,
    EXTERNAL,
    TRIGGERS,
    balance,
    number,
    rule_values,
)
from .tasks import configured, dispatch

points_bp = Blueprint("points", __name__, url_prefix="/s/points", template_folder="templates")


points_bp.add_app_template_filter(number, "point_value")


def contact_balance(contact_id):
    row = db.session.get(SegmentAttributes, contact_id)
    return number(balance(row.attributes if row else {}))


def contact_points(contact):
    row = db.session.get(SegmentAttributes, contact.id)
    attributes = row.attributes if row else {}
    return {
        "score": number(balance(attributes)),
        "actions": ACTIONS,
        "adjust": ADJUST,
        "campaigns": attributes.get("campaign", ""),
    }


def targets():
    return {
        "lead.changelists": [
            (str(x.id), x.name)
            for x in Segment.query.filter_by(workspace_id=workspace_key(), revision=0).order_by(Segment.name)
        ],
        "lead.changetags": [
            (str(x.id), x.name) for x in Tag.query.filter_by(workspace_id=workspace_key()).order_by(Tag.name)
        ],
        "email.send": [
            (str(x.id), x.internal_name)
            for x in EmailDraft.query.filter_by(workspace_id=workspace_key(), is_campaign=False)
            .with_entities(EmailDraft.id, EmailDraft.internal_name)
            .order_by(EmailDraft.internal_name)
        ],
    }


def page(template, **kwargs):
    return render_template(
        "points/" + template,
        title="Points",
        active="points",
        actions=ACTIONS,
        adjust=ADJUST,
        types=TRIGGERS,
        configured=configured,
        number=number,
        **kwargs,
    )


@points_bp.get("")
def index():
    tab = request.args.get("tab", "actions")
    if tab not in {"actions", "triggers", "history", "runs"}:
        abort(404)
    summary = db.session.execute(
        select(func.count(PointEntry.activity_id), func.count(func.distinct(PointEntry.contact_id)))
        .join(Contact, Contact.id == PointEntry.contact_id)
        .where(Contact.workspace_id == workspace_key(), Contact.deleted_at.is_(None))
    ).one()
    triggers = (
        PointTrigger.query.filter(PointTrigger.action.in_(TRIGGERS))
        .order_by(PointTrigger.threshold, PointTrigger.id)
        .all()
    )
    term = request.args.get("q", "").strip()[:180]
    key = request.args.get("contact", "")
    history = None
    if tab in ("history", "runs"):
        model = PointEntry if tab == "history" else PointRun
        query = (
            select(model, Contact.email)
            .join(Contact, model.contact_id == Contact.id)
            .where(Contact.workspace_id == workspace_key(), Contact.deleted_at.is_(None))
        )
        if tab == "history":
            query = query.add_columns(ContactActivity.description).join(
                ContactActivity, PointEntry.activity_id == ContactActivity.id
            )
        if key:
            query = query.where(Contact.id == key)
        if term:
            query = query.where(Contact.email.icontains(term, autoescape=True))
        history = db.session.execute(
            query.order_by(
                model.created_at.desc(), model.activity_id.desc() if tab == "history" else model.id.desc()
            )
            .limit(51)
            .offset((max(1, request.args.get("page", 1, type=int)) - 1) * 50)
        ).all()
    return page(
        "index.html",
        tab=tab,
        summary=summary,
        rules=rule_values(db.session),
        triggers=triggers,
        history=history,
        term=term,
        key=key,
        page_num=max(1, request.args.get("page", 1, type=int)),
        choices=targets() if tab == "triggers" else {},
    )


@points_bp.post("/actions")
def update_rules():
    try:
        for key, (_, _, default) in ACTIONS.items():
            if "reset" in request.form:
                points, enabled = default, True
            else:
                points = request.form.get(key, type=int)
                enabled = key in request.form.getlist("active")
                if points is None or not -10000 <= points <= 10000:
                    raise ValueError("Use whole numbers between −10,000 and 10,000.")
            db.session.merge(PointRule(kind=key, points=points, enabled=enabled))
        db.session.commit()
        flash("Scoring rules saved. Changes apply to new activity.", "success")
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "error")
    return redirect(url_for("points.index"), 303)


def read_trigger(item, action):
    data = request.form
    if action not in TRIGGERS:
        raise ValueError("Choose a trigger action.")
    name = data.get("name", "").strip()
    threshold = data.get("threshold", type=int)
    if not name or len(name) > 120 or threshold is None or not -1000000 <= threshold <= 1000000:
        raise ValueError("Enter a name and a threshold between −1,000,000 and 1,000,000.")
    operation = data.get("operation", "add")
    if operation not in ("add", "remove"):
        raise ValueError("Choose Add or Remove.")
    target = data.get("target", "").strip()
    recipient = ""
    if action == "plugin.leadpush":
        target = "Workspace webhook"
    elif action == "lead.changetags" and data.get("new_tag", "").strip():
        name_tag = data["new_tag"].strip()
        if operation != "add" or len(name_tag) > 80:
            raise ValueError("Use Add and a tag name up to 80 characters.")
        tag = Tag.query.filter_by(workspace_id=workspace_key(), name=name_tag).first()
        if not tag:
            tag = Tag(workspace_id=workspace_key(), name=name_tag)
            db.session.add(tag)
            db.session.flush()
        target = str(tag.id)
    elif action == "campaign.changecampaign":
        if not target or len(target) > 120 or "," in target:
            raise ValueError("Enter one campaign name without commas.")
    else:
        options = targets()
        if target not in dict(options["email.send" if action == "email.send_to_user" else action]):
            raise ValueError("Choose an available destination.")
        if action.startswith("email."):
            draft = db.session.get(EmailDraft, int(target))
            if not draft.subject or not draft.from_address:
                raise ValueError("Add a subject and From address to this email first.")
            if action == "email.send_to_user":
                recipient = normalize_email(data.get("recipient", ""))
    item.name, item.threshold, item.action = name, threshold, action
    item.target, item.operation, item.recipient = target, operation, recipient
    item.enabled = data.get("enabled") == "on"


@points_bp.route("/triggers/events/new", methods=["GET", "POST"])
@points_bp.route("/triggers/<int:key>/edit", methods=["GET", "POST"])
def editor(key=None):
    item = db.get_or_404(PointTrigger, key) if key else None
    action = item.action if item else request.args.get("type", "")
    if action and action not in TRIGGERS:
        abort(400)
    if request.method == "POST":
        if not item and request.form.get("action", action) not in TRIGGERS:
            abort(400)
        try:
            if item and request.form.get("revision", type=int) != item.revision:
                raise StaleDataError()
            if not item:
                item = PointTrigger()
                action = request.form.get("action", action)
            read_trigger(item, action)
            db.session.add(item)
            db.session.commit()
            flash("Trigger saved.", "success")
            return redirect(url_for("points.index", tab="triggers"), 303)
        except StaleDataError:
            db.session.rollback()
            abort(409, "This trigger changed. Reload before editing.")
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "error")
            item = db.session.get(PointTrigger, key) if key else None
    return page("editor.html", item=item, action=action, choices=targets())


@points_bp.post("/triggers/<int:key>/<operation>")
def control(key, operation):
    item = db.get_or_404(PointTrigger, key, with_for_update=True)
    if item.revision != request.form.get("revision", type=int):
        abort(409)
    if operation == "toggle":
        item.enabled = not item.enabled
    elif operation == "delete":
        db.session.delete(item)
    else:
        abort(404)
    db.session.commit()
    return redirect(url_for("points.index", tab="triggers"), 303)


@points_bp.post("/runs/<int:key>/retry")
def retry(key):
    run = db.get_or_404(PointRun, key, with_for_update=True)
    trigger = db.session.get(PointTrigger, run.trigger_id) if run.trigger_id else None
    if (
        run.status not in ("Needs setup", "Failed")
        or run.action not in EXTERNAL
        or not trigger
        or not trigger.enabled
        or not configured(run.action)
    ):
        abort(409)
    run.status, run.detail = "Queued", ""
    db.session.commit()
    dispatch(key)
    return redirect(url_for("points.index", tab="runs"), 303)


def record(contact, data, source):
    kind = ALIASES.get(data.get("type"), data.get("type"))
    if kind not in ACTIONS and not (kind == ADJUST and source == "Points"):
        raise ValueError("Choose a valid scoring activity.")
    details = {}
    if kind == ADJUST:
        total = data.get("total", type=int)
        if total is None or abs(total) > 1000000:
            raise ValueError("Use a total between −1,000,000 and 1,000,000.")
        if data.get("previous") != contact_balance(contact.id):
            raise ValueError("The score changed. Refresh the profile before editing.")
        details["total"] = total
        description = f"Score set to {total}"
    else:
        description = ACTIONS[kind][1]
    if source == "Integration":
        event_id = data.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 160:
            raise ValueError("Supply an event_id up to 160 characters.")
        details["event_id"] = event_id.strip()
        if PointEntry.query.filter_by(
            contact_id=contact.id, kind=kind, event_key=details["event_id"]
        ).first():
            return False
    note = data.get("description", "")
    if not isinstance(note, str) or len(note) > 300:
        raise ValueError("Use a description up to 300 characters.")
    for field in ("email", "asset", "form", "url"):
        value = data.get(field)
        if isinstance(value, str) and len(value) <= 500:
            details[field] = value
    if note.strip():
        description += " · " + note.strip()
    db.session.add(
        ContactActivity(
            contact_id=contact.id, type=kind, source=source, description=description, metadata_json=details
        )
    )
    db.session.commit()
    return True


def active_contacts():
    return Contact.query.filter_by(workspace_id=workspace_key(), deleted_at=None).with_for_update()


@points_bp.post("/contacts/<contact_id>")
def update_contact(contact_id):
    contact = active_contacts().filter_by(id=contact_id).first_or_404()
    try:
        record(contact, request.form, "Points")
        flash("Contact points updated.", "success")
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "error")
    return redirect(url_for("contacts.detail", contact_id=contact_id), 303)


@points_bp.post("/events")
@csrf.exempt
def receive_event():
    token = current_app.config.get("POINTS_EVENT_TOKEN")
    if not token or not compare_digest(
        request.headers.get("Authorization", "").encode(), ("Bearer " + token).encode()
    ):
        abort(401)
    payload = request.get_json()
    if not isinstance(payload, dict) or not isinstance(payload.get("type"), str):
        abort(400)
    if not isinstance(payload.get("contact_id"), str):
        abort(400)
    contact = active_contacts().filter_by(id=payload.get("contact_id")).first_or_404()
    try:
        applied = record(contact, payload, "Integration")
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify(applied=applied, points=contact_balance(contact.id))
