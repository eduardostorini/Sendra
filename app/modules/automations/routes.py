from graphlib import CycleError, TopologicalSorter
from math import isfinite

from flask import Blueprint, jsonify, render_template, request
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import db, workspace_key
from ..contacts.models import Tag
from ..deals.models import Pipeline, Stage
from ..emails.models import EmailDraft
from ..forms.models import PublishedForm
from ..contacts.models import utcnow
from ..segments.models import Segment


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
    return render_template("automations/editor.html", active="automations", title="Automations",
                           sources=sources, drafts=workflows().order_by(Automation.id.desc()).all())


@automations_bp.get("/<int:key>")
def read(key):
    item = workflows().filter_by(id=key).first_or_404()
    return jsonify(id=item.id, revision=item.revision, name=item.name, graph=item.graph, **state(item))


def state(item):
    counts = dict(db.session.query(AutomationRun.status, db.func.count()).filter_by(
        automation_id=item.id).group_by(AutomationRun.status).all())
    return dict(enabled=item.enabled, checked=item.checked_at.isoformat() if item.checked_at else None,
                completed=counts.get("Done", 0), waiting=counts.get("Waiting", 0),
                failed=counts.get("Failed", 0) + counts.get("Sending", 0))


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
        if (node["id"] == 1) != (node["kind"] in ("start", "list", "form")):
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
        if item.enabled and (enabled or graph != item.graph):
            return jsonify(error="Pause the automation before editing."), 409
        if graph != item.graph and AutomationRun.query.filter_by(automation_id=item.id, status="Waiting").first():
            return jsonify(error="Resume the saved flow to finish waiting contacts, or save a new automation."), 409
        item.revision += 1
    if enabled:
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
