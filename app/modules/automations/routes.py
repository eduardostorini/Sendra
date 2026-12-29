from graphlib import CycleError, TopologicalSorter
import json
from math import isfinite

from flask import Blueprint, jsonify, render_template, request
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import db, workspace_key
from ..contacts.models import Tag, utcnow
from ..deals.models import Pipeline, Stage
from ..emails.models import EmailDraft
from ..forms.models import PublishedForm
from ..segments.filters import GROUPS, LABELS, OPERATORS, kind
from ..segments.models import Segment
from ..segments.routes import manual_lists


automations_bp = Blueprint("automations", __name__, url_prefix="/s/automations", template_folder="templates")


class Automation(db.Model):
    __tablename__ = "automations"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key)
    name = db.Column(db.String(160), nullable=False)
    graph = db.Column(db.JSON, nullable=False)
    enabled = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    activated_at = db.Column(db.DateTime(timezone=True))
    checked_at = db.Column(db.DateTime(timezone=True))
    cancelled_at = db.Column(db.DateTime(timezone=True))
    revision = db.Column(db.Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": revision}


class AutomationRun(db.Model):
    __tablename__ = "automation_runs"
    automation_id = db.Column(db.Integer, db.ForeignKey("automations.id", ondelete="CASCADE"), primary_key=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    node_id = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(16), nullable=False)
    due_at = db.Column(db.DateTime(timezone=True), nullable=False)
    __table_args__ = (db.Index("ix_automation_due", "automation_id", "status", "due_at"),)


def workflows():
    return Automation.query.filter_by(workspace_id=workspace_key())


def options(query):
    return sorted([[str(key), label] for key, label in query], key=lambda item: item[1].casefold())


@automations_bp.get("", strict_slashes=False)
def editor():
    sources = {
        "form": options((item.id, item.definition["name"]) for item in
                        PublishedForm.query.filter_by(workspace_id=workspace_key(), active=True)),
        "list": options(db.session.query(Segment.id, Segment.name).filter_by(workspace_id=workspace_key(), status="Ready")),
        "tag": options(db.session.query(Tag.id, Tag.name).filter_by(workspace_id=workspace_key())),
        "stage": options(db.session.query(Stage.id, Stage.name).join(Pipeline).filter(Pipeline.workspace_id == workspace_key())),
        "campaign": options(db.session.query(EmailDraft.id, EmailDraft.internal_name)
                            .filter_by(workspace_id=workspace_key(), is_campaign=True)),
    }
    drafts = workflows().order_by(Automation.id.desc()).all()
    counts = {}
    if "draft" not in request.args and "new" not in request.args:
        totals = db.session.query(AutomationRun.automation_id, AutomationRun.status, db.func.count()).join(
            Automation).filter(Automation.workspace_id == workspace_key()).group_by(
                AutomationRun.automation_id, AutomationRun.status)
        for key, status, count in totals:
            counts.setdefault(key, {})[status] = count
    return render_template("automations/editor.html", active="automations", title="Automations",
                           groups=GROUPS, kinds={key: kind(key) for key in LABELS}, operators=OPERATORS,
                           names={str(item.id):item.name for item in manual_lists()},
                           sources=sources, drafts=drafts, counts=counts, state=state)


@automations_bp.get("/<int:key>")
def read(key):
    item = workflows().filter_by(id=key).first_or_404()
    return jsonify(id=item.id, revision=item.revision, name=item.name, graph=item.graph, **state(item))


def state(item, counts=None):
    if counts is None:
        counts = dict(db.session.query(AutomationRun.status, db.func.count()).filter_by(
            automation_id=item.id).group_by(AutomationRun.status).all())
    waiting = counts.get("Waiting", 0) + counts.get("Sending", 0)
    completed = counts.get("Done", 0)
    failed = counts.get("Failed", 0)
    return dict(enabled=item.enabled, cancelled=bool(item.cancelled_at),
                checked=item.checked_at.isoformat() if item.checked_at else None,
                contacts=sum(counts.values()), completed=completed, waiting=waiting, failed=failed)


def property_rules(values):
    if len(values) != 2 or values[0] not in ("all", "any"):
        raise ValueError("Choose a filter matching mode.")
    try:
        rules = json.loads(values[1])
    except (ValueError, RecursionError):
        raise ValueError("Invalid property filters.") from None
    if not isinstance(rules, list) or not 1 <= len(rules) <= 20:
        raise ValueError("Add 1 to 20 property filters.")
    for rule in rules:
        if not isinstance(rule, dict) or not all(isinstance(rule.get(k), str) for k in ("field", "operator", "value")):
            raise ValueError("Invalid property filter.")
        rule["value"] = rule["value"].strip()
    return rules


def valid_graph(graph):
    if not isinstance(graph, dict):
        return False
    nodes, edges = graph.get("nodes"), graph.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return False
    ids = set()
    for node in nodes:
        if not isinstance(node, dict) or type(node.get("id")) is not int or node["id"] in ids:
            return False
        if any(type(node.get(axis)) not in (int, float) or not isfinite(node[axis]) for axis in ("x", "y")):
            return False
        if node.get("kind") == "sms":
            return False
        if not isinstance(node.get("kind"), str) or not isinstance(node.get("values"), list):
            return False
        if not all(isinstance(value, str) for value in node["values"]):
            return False
        if (node["id"] == 1) != (node["kind"] in ("start", "list", "form", "properties")):
            return False
        if node["kind"] in ("properties", "filter") and node["values"]:
            try:
                property_rules(node["values"])
            except ValueError:
                return False
        ids.add(node["id"])
    ports = set()
    order = TopologicalSorter()
    for edge in edges:
        if not isinstance(edge, dict):
            return False
        source, target, port = edge.get("from"), edge.get("to"), edge.get("port")
        if type(source) is not int or type(target) is not int or source not in ids or target not in ids or target == 1:
            return False
        if port not in ("Next", "Yes", "No") or (source, port) in ports:
            return False
        order.add(target, source)
        ports.add((source, port))
    try:
        order.prepare()
    except CycleError:
        return False
    return 1 in ids


@automations_bp.post("/<int:key>/pause")
def pause(key):
    item = workflows().filter_by(id=key).with_for_update().first_or_404()
    if request.get_json().get("revision") != item.revision:
        return jsonify(error="Automation changed. Reload before pausing."), 409
    item.enabled = False
    db.session.commit()
    return jsonify(id=item.id, revision=item.revision, **state(item))


@automations_bp.post("/<int:key>/resume")
def resume(key):
    item = workflows().filter_by(id=key).with_for_update().first_or_404()
    data = request.get_json(silent=True) or {}
    if data.get("revision") != item.revision:
        return jsonify(error="Automation changed. Reload before resuming."), 409
    if item.cancelled_at:
        return jsonify(error="A cancelled automation cannot be resumed."), 409
    from .tasks import validate_flow
    try:
        validate_flow(item.graph, workspace_key())
    except ValueError as error:
        return jsonify(error=str(error)), 400
    item.enabled = True
    item.activated_at = utcnow()
    db.session.commit()
    return jsonify(id=item.id, revision=item.revision, **state(item))


@automations_bp.post("/<int:key>/rename")
def rename(key):
    item = workflows().filter_by(id=key).with_for_update().first_or_404()
    data = request.get_json(silent=True) or {}
    name = data.get("name")
    if data.get("revision") != item.revision:
        return jsonify(error="Automation changed. Reload before renaming."), 409
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 160:
        return jsonify(error="Enter a valid automation name."), 400
    item.name = name.strip()
    db.session.commit()
    return jsonify(id=item.id, revision=item.revision, name=item.name, **state(item))


@automations_bp.post("/<int:key>/cancel")
def cancel(key):
    item = workflows().filter_by(id=key).with_for_update().first_or_404()
    data = request.get_json(silent=True) or {}
    if data.get("revision") != item.revision:
        return jsonify(error="Automation changed. Reload before cancelling."), 409
    item.enabled = False
    item.cancelled_at = item.cancelled_at or utcnow()
    db.session.commit()
    return jsonify(id=item.id, revision=item.revision, **state(item))


@automations_bp.post("")
def save():
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"].strip():
        return jsonify(error="Enter an automation name."), 400
    graph = data.get("graph")
    if len(data["name"]) > 160 or not valid_graph(graph):
        return jsonify(error="Invalid automation."), 400
    item = Automation()
    enabled = data.get("enabled", False)
    if type(enabled) is not bool:
        return jsonify(error="Invalid activation setting."), 400
    if data.get("id") is not None:
        item = workflows().filter_by(id=data["id"]).with_for_update().first_or_404()
        if data.get("revision") != item.revision:
            return jsonify(error="Draft changed in another tab. Reload before saving."), 409
        if item.enabled:
            return jsonify(error="Pause the automation before editing."), 409
        if graph != item.graph and AutomationRun.query.filter_by(automation_id=item.id, status="Waiting").first():
            return jsonify(error="Resume the saved flow to finish waiting contacts, or save a new automation."), 409
        item.revision += 1
    if enabled:
        if item.cancelled_at:
            return jsonify(error="A cancelled automation cannot be activated."), 409
        from .tasks import validate_flow
        try:
            validate_flow(graph, workspace_key())
        except ValueError as error:
            db.session.rollback()
            return jsonify(error=str(error)), 400
        item.activated_at = utcnow()
    item.enabled = enabled
    item.name = data["name"].strip()
    item.graph = graph
    db.session.add(item)
    try:
        db.session.commit()
    except StaleDataError:
        db.session.rollback()
        return jsonify(error="Draft changed in another tab. Reload before saving."), 409
    return jsonify(id=item.id, revision=item.revision, **state(item))
