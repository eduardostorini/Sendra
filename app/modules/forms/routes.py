from flask import Blueprint, abort, jsonify, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import db, workspace_key
from app.modules.companies.routes import company_members
from app.modules.segments.models import Segment
from .models import PublishedForm, FormSubmission
from .public import validate_definition


forms_bp = Blueprint("forms", __name__, url_prefix="/s/forms", template_folder="templates")


@forms_bp.get("", strict_slashes=False)
def editor():
    published = PublishedForm.query.order_by(PublishedForm.id.desc()).all()
    current = None
    if "form" in request.args:
        current = next((item for item in published if item.id == request.args.get("form", type=int)), None)
        if not current:
            abort(404)
    return render_template("forms/editor.html", title="Forms", active="forms", published=published,
                           current=current, workspace=workspace_key())


@forms_bp.post("/publish")
def publish():
    request.max_content_length = 256000
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify(error="Invalid or oversized form."), 400
    item = PublishedForm(workspace_id=workspace_key())
    if data.get("id") is not None:
        if type(data["id"]) is not int:
            abort(400)
        item = PublishedForm.query.filter_by(id=data["id"], workspace_id=workspace_key()).first_or_404()
        if data.get("revision") != item.revision:
            return jsonify(error="The published form changed. Reload before editing."), 409
    try:
        if data.get("unpublish") is True and item.id:
            item.active = False
        else:
            item.definition = validate_definition(data.get("definition"))
            item.active = True
        db.session.add(item)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        return jsonify(error=str(error)), 400
    except StaleDataError:
        db.session.rollback()
        return jsonify(error="The published form changed. Reload before editing."), 409
    return jsonify(id=item.id, revision=item.revision, active=item.active,
                   path=url_for("public_forms.show", token=item.token))


@forms_bp.get("/<int:form_id>/responses")
def responses(form_id):
    item = PublishedForm.query.filter_by(id=form_id, workspace_id=workspace_key()).first_or_404()
    entries = FormSubmission.query.filter_by(form_id=item.id).order_by(FormSubmission.created_at.desc()).paginate(
        page=max(1, request.args.get("page", 1, type=int)), per_page=30, error_out=False)
    return render_template("forms/responses.html", title="Form responses", active="forms", item=item, entries=entries)


@forms_bp.get("/lists")
def email_lists():
    query = select(Segment.id, Segment.name, Segment.rules).where(
        Segment.workspace_id == workspace_key(), Segment.status == "Ready"
    ).order_by(Segment.name)
    return [{"id": str(row.id), "name": row.name, "dynamic": bool(row.rules)} for row in db.session.execute(query)]


@forms_bp.get("/companies")
def lookup():
    term = request.args.get("q", "").strip()
    if not term:
        return []
    members = company_members()
    company = func.coalesce(members.c.name, members.c.domain).label("company")
    query = select(company).where(company.icontains(term, autoescape=True)).distinct().order_by(company).limit(20)
    return list(db.session.scalars(query))
