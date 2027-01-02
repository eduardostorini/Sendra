import csv, hashlib, io, json
from datetime import datetime, timezone
from flask import Blueprint, abort, Response, flash, jsonify, redirect, render_template, request, url_for
from app.modules.directory_export import stream_csv
from sqlalchemy.exc import IntegrityError
from app.extensions import db, workspace_key
from app.settings import browser_time
from app.modules.segments.routes import lists as workspace_segments, manual_lists
from app.modules.segments.models import Membership, Segment
from .import_options import CONTACT_TYPES, can_reuse, import_options
from .imports import FIELDS, fail_import, preview, reserve_import, upload_path
from .custom_fields import contact_fields, definitions
from .tasks import process_import, validate_contact_email
from .email_validation import finish_check, last_check, pending
from kombu.exceptions import OperationalError
from .models import Contact, ContactActivity, ContactImport, ContactNote, GlobalSuppression
from app.modules.deals.routes import contact_deals, task_dates
from app.modules.deals.models import DealTask
from .models import ContactTask, utcnow
from app.modules.companies.routes import company_key_for
from .services import LIFECYCLE_STATUSES, contact_base, contact_columns, contact_page, contact_query, metrics, save_contact, soft_delete
from app.modules.tables import query_link, suggestions
from .validators import safe_csv_value


contacts_bp = Blueprint("contacts", __name__, url_prefix="/s/contacts", template_folder="templates")


@contacts_bp.context_processor
def lifecycle_options():
    return {"lifecycle_statuses": LIFECYCLE_STATUSES}


@contacts_bp.get("")
def list_contacts():
    if request.args.get("tab") == "imports": return import_history()
    pagination = contact_page(request.args)
    contact_lists = {}
    email_locations = {}
    if pagination.items:
        latest = db.select(db.func.max(ContactActivity.id)).where(
            ContactActivity.contact_id.in_([contact.id for contact in pagination.items]),
            ContactActivity.type.in_(("tracking_open", "tracking_click")),
        ).group_by(ContactActivity.contact_id)
        email_locations = {event.contact_id: event for event in ContactActivity.query.filter(
            ContactActivity.id.in_(latest))}
        memberships = db.select(Membership.contact_id, Segment.id, Segment.name).join(
            Segment, Segment.id == Membership.segment_id
        ).where(
            Segment.workspace_id == workspace_key(),
            Membership.contact_id.in_([contact.id for contact in pagination.items]),
        ).order_by(Segment.name, Segment.id)
        for contact_id, segment_id, name in db.session.execute(memberships):
            contact_lists.setdefault(contact_id, []).append((segment_id, name))
    template = "contacts/_table.html" if request.headers.get("HX-Request") else "contacts/list.html"
    return render_template(template, contacts=pagination.items, pagination=pagination,
                           metrics=metrics(), active="contacts", link=query_link, contact_lists=contact_lists, email_locations=email_locations,
                           segment_options=workspace_segments().with_entities(Segment.id, Segment.name).order_by(Segment.name).all())


@contacts_bp.get("/suggestions")
def contact_suggestions():
    return suggestions(contact_base(request.args).statement, contact_columns())


@contacts_bp.route("/new", methods=["GET", "POST"])
def create():
    if request.method == "POST":
        try:
            contact = save_contact(request.form.to_dict())
            if contact.subscription_status == "Blacklisted":
                flash("Contact saved as Blacklisted. Email delivery is blocked.", "success")
            else:
                flash("Contact created successfully.", "success")
            if request.form.get("save_another"): return redirect(url_for("contacts.create"))
            return redirect(url_for("contacts.detail", contact_id=contact.id))
        except (ValueError, IntegrityError) as exc:
            db.session.rollback(); flash(str(exc), "error")
    return render_template("contacts/form.html", contact=None, active="contacts", **contact_fields(None))


@contacts_bp.get("/<contact_id>")
def detail(contact_id):
    contact = db.get_or_404(Contact, contact_id)
    notes = ContactNote.query.filter_by(contact_id=contact.id).order_by(
        ContactNote.id.desc()
    ).paginate(page=max(1, request.args.get("notes_page", 1, type=int)), per_page=10, error_out=False)
    check = last_check(contact.id)
    segments = workspace_segments().outerjoin(Membership, db.and_(
        Segment.id == Membership.segment_id, Membership.contact_id == contact.id
    )).add_columns(Membership.contact_id).order_by(Segment.name).all()
    memberships = [item for item, member in segments if member]
    available = [item for item, member in segments if not member and not item.dynamic]
    if check and check.metadata_json.get("state") == "Superseded":
        check = None
    from ..points.routes import contact_points
    today = browser_time(utcnow()).date()
    tasks = ContactTask.query.filter_by(contact_id=contact.id).order_by(
        ContactTask.completed_at.is_not(None), ContactTask.due_date, ContactTask.id).all()
    deals = contact_deals(contact)
    deal_tasks = dict(db.session.execute(db.select(DealTask.deal_id, db.func.count())
        .where(DealTask.deal_id.in_([deal.id for deal in deals]), DealTask.completed_at.is_(None))
        .group_by(DealTask.deal_id)).all()) if deals else {}
    return render_template("contacts/detail.html", contact=contact, point_info=contact_points(contact), active="contacts",
                           check=check, checking=pending(check), company_key=company_key_for(contact),
                           memberships=memberships, available=available, notes=notes, related_deals=deals,
                           tasks=tasks, today=today, due_options=task_dates(today), deal_tasks=deal_tasks,
                           **contact_fields(contact))


@contacts_bp.post("/<contact_id>/tasks")
@contacts_bp.post("/<contact_id>/tasks/<int:task_id>")
def contact_task(contact_id, task_id=None):
    contact = Contact.query.filter_by(id=contact_id, workspace_id=workspace_key(),
                                      deleted_at=None).with_for_update().first_or_404()
    target = url_for(".detail", contact_id=contact.id, _anchor="contact-tasks")
    if task_id is None:
        task = ContactTask(contact_id=contact.id)
        action = "create"
    else:
        task = ContactTask.query.filter_by(id=task_id, contact_id=contact.id).first_or_404()
        action = request.form.get("action")
    if action == "edit" or task_id is None:
        body = request.form.get("body", "").strip()
        allowed = {day.isoformat(): day for _, day in task_dates(browser_time(utcnow()).date())}
        if task.due_date:
            allowed[task.due_date.isoformat()] = task.due_date
        due = allowed.get(request.form.get("due_date"))
        if not body or len(body) > 10000 or not due:
            flash("Enter a task and select a valid due date.", "error")
            return redirect(target, 303)
        task.body, task.due_date = body, due
        db.session.add(task)
    elif action == "delete":
        db.session.delete(task)
    elif action in ("complete", "reopen"):
        if bool(task.completed_at) == (action == "complete"):
            return redirect(target, 303)
        task.completed_at = utcnow() if action == "complete" else None
    else:
        abort(400)
    contact.updated_at = utcnow()
    db.session.commit()
    return redirect(target, 303)


@contacts_bp.post("/<contact_id>/segments")
def add_to_segments(contact_id):
    contact = db.get_or_404(Contact, contact_id, with_for_update=True)
    target = url_for("contacts.detail", contact_id=contact.id)
    if contact.deleted_at:
        flash("Restore this contact first.", "error")
        return redirect(target, 303)
    try:
        ids = {int(value) for value in request.form.getlist("segment_ids")}
    except ValueError:
        return "Invalid segment.", 400
    if not ids:
        flash("Select at least one list.", "error")
        return redirect(target, 303)
    selected = workspace_segments().filter(Segment.id.in_(ids)).order_by(Segment.id).with_for_update().all()
    if len(selected) != len(ids) or any(item.dynamic for item in selected):
        return "Choose manual lists from this workspace.", 400
    existing = set(db.session.scalars(db.select(Membership.segment_id).where(
        Membership.contact_id == contact.id, Membership.segment_id.in_(ids)
    )))
    for key in ids - existing:
        db.session.add(Membership(segment_id=key, contact_id=contact.id))
    db.session.commit()
    flash("Contact added to selected lists." if ids - existing else "Contact already on selected lists.", "success")
    return redirect(target, 303)


@contacts_bp.post("/<contact_id>/lifecycle-status")
def update_lifecycle(contact_id):
    contact = db.get_or_404(Contact, contact_id, with_for_update=True)
    target = url_for("contacts.detail", contact_id=contact_id)
    as_json = request.accept_mimetypes.best == "application/json"
    status = request.form.get("lifecycle_status")
    previous = contact.lifecycle_status
    if contact.unsubscribed and status != "Inactive":
        message = "Unsubscribed contacts must remain inactive."
        if as_json:
            return jsonify(message=message), 400
        flash(message, "error")
        return redirect(target, 303)
    if status == "Subscriber" and GlobalSuppression.matches(contact.email):
        message = "This address is on the global blacklist and cannot be a subscriber."
        if as_json:
            return jsonify(message=message), 400
        flash(message, "error")
        return redirect(target, 303)
    if contact.deleted_at or status not in LIFECYCLE_STATUSES:
        message = "Restore this contact first." if contact.deleted_at else "Choose a valid lifecycle status."
        if as_json:
            return jsonify(message=message), 400
        flash(message, "error")
        return redirect(target, 303)

    result = {"status": status}
    if previous != status:
        contact.lifecycle_status = status
        event = ContactActivity(
            contact_id=contact.id, type="updated",
            description=f"Lifecycle status changed from {previous} to {status}",
            metadata_json={"fields": ["lifecycle_status"], "from": previous, "to": status}
        )
        db.session.add(event)
        db.session.flush()
        result["description"] = event.description
        result["timestamp"] = browser_time(event.created_at).strftime("%b %d, %Y at %H:%M")
        db.session.commit()
    if as_json:
        return jsonify(result)
    return redirect(target, 303)


@contacts_bp.post("/<contact_id>/notes")
def add_note(contact_id):
    contact = db.get_or_404(Contact, contact_id, with_for_update=True)
    body = request.form.get("body", "").strip()
    if contact.deleted_at:
        flash("Restore the contact before adding a note.", "error")
    elif not body or len(body) > 10000:
        flash("Enter a note between 1 and 10,000 characters.", "error")
    else:
        note = ContactNote(contact_id=contact.id, body=body)
        db.session.add(note)
        db.session.flush()
        note_id = note.id
        db.session.add(ContactActivity(
            contact_id=contact.id, type="note_added", description="Note added",
            metadata_json={"note_id": note_id}
        ))
        db.session.commit()
        return redirect(url_for("contacts.detail", contact_id=contact_id, _anchor=f"note-{note_id}"), 303)
    return redirect(url_for("contacts.detail", contact_id=contact_id, _anchor="notes"), 303)


@contacts_bp.post("/<contact_id>/validate-email")
def start_email_validation(contact_id):
    contact = db.get_or_404(Contact, contact_id, with_for_update=True)
    target = url_for("contacts.detail", contact_id=contact_id)
    if contact.email_status in ('Valid', 'Bounced') or not contact.email or contact.deleted_at or pending(last_check(contact_id)):
        return redirect(target)
    event = ContactActivity(contact_id=contact_id, type="email_validation", source="Sendra Worker",
                            description="Email validation requested", metadata_json={"state": "Checking"})
    db.session.add(event)
    db.session.flush()
    event_id = event.id
    db.session.commit()
    try:
        validate_contact_email.apply_async(args=(contact_id, event_id), expires=110, retry=False)
    except OperationalError:
        finish_check(contact_id, event_id, "Inconclusive", "Could not reach the queue. Please retry.")
    return redirect(target)


@contacts_bp.get("/<contact_id>/email-validation")
def email_validation_status(contact_id):
    contact = db.get_or_404(Contact, contact_id)
    return jsonify(checking=pending(last_check(contact.id)), status=contact.email_status)


@contacts_bp.route("/<contact_id>/edit", methods=["GET", "POST"])
def edit(contact_id):
    contact = db.get_or_404(Contact, contact_id)
    if request.method == "POST":
        try:
            save_contact(request.form.to_dict(), contact)
            if contact.subscription_status == "Blacklisted":
                flash("Contact saved as Blacklisted. Email delivery is blocked.", "success")
            else:
                flash("Contact updated successfully.", "success")
            return redirect(url_for("contacts.detail", contact_id=contact.id))
        except ValueError as exc: db.session.rollback(); flash(str(exc), "error")
    return render_template("contacts/form.html", contact=contact, active="contacts", **contact_fields(contact))


@contacts_bp.post("/<contact_id>/favorite")
def favorite(contact_id):
    c = db.get_or_404(Contact, contact_id); c.favorite = not c.favorite; db.session.add(ContactActivity(contact_id=c.id, type="favorite", description="Added to favorites" if c.favorite else "Removed from favorites")); db.session.commit()
    return redirect(request.referrer or url_for("contacts.list_contacts"))


@contacts_bp.post("/<contact_id>/delete")
def delete(contact_id):
    soft_delete(db.get_or_404(Contact, contact_id)); flash("Contact moved to trash.", "success"); return redirect(url_for("contacts.list_contacts"))


@contacts_bp.post("/<contact_id>/restore")
def restore(contact_id):
    c = db.get_or_404(Contact, contact_id); c.deleted_at = None; db.session.add(ContactActivity(contact_id=c.id, type="restored", description="Contact restored")); db.session.commit(); flash("Contact restored.", "success"); return redirect(url_for("contacts.detail", contact_id=c.id))


@contacts_bp.post("/bulk")
def bulk():
    ids = request.form.getlist("contact_ids"); action = request.form.get("action")
    query = Contact.query.filter(Contact.id.in_(ids))
    if "segment_id" in request.form:
        segment = Segment.query.filter_by(
            id=request.form.get("segment_id", type=int), workspace_id=workspace_key()
        ).first_or_404()
        if action not in {"favorite", "unsubscribe"}:
            return "Unsupported segment action.", 400
        query = contact_base({}, segment=segment).filter(Contact.id.in_(ids))
    contacts = query.all()
    for c in contacts:
        if action == "delete": c.deleted_at = datetime.now(timezone.utc)
        elif action == "unsubscribe" and c.subscription_status != "Unsubscribed":
            c.subscription_status = "Unsubscribed"
            db.session.add(ContactActivity(contact_id=c.id, type="unsubscribed", description="Unsubscribed from email"))
        elif action == "favorite": c.favorite = True
    db.session.commit()
    flash(f"{len(contacts)} contacts updated.", "success"); return redirect(request.referrer or url_for("contacts.list_contacts"))


EXPORT_FIELDS = ["first_name", "last_name", "email", "phone", "company_name", "job_title",
                 "city", "country", "lifecycle_status", "email_status", "subscription_status", "lead_source"]


@contacts_bp.post("/export/stream")
def export_stream():
    query = contact_query(request.args)
    scope = request.form.get("scope")
    if scope == "selected":
        ids = request.form.getlist("contact_ids")
        if not 1 <= len(ids) <= 500:
            return jsonify(error="Select contacts to export."), 400
        query = query.filter(Contact.id.in_(ids))
    elif scope != "filtered":
        return jsonify(error="Choose an export scope."), 400
    query = query.with_entities(*(getattr(Contact, name) for name in EXPORT_FIELDS))

    def load_rows():
        return query.order_by(None).count(), query.yield_per(500)

    return stream_csv(EXPORT_FIELDS, load_rows)


@contacts_bp.get("/export/file")
def export_file():
    fmt = request.args.get("format", "csv")
    if fmt not in {"csv", "tsv", "json"}:
        abort(400)
    contacts = contact_query(request.args, include_deleted=False).yield_per(1000)
    fields = EXPORT_FIELDS
    if fmt == "json":
        return Response(json.dumps([{f: getattr(c, f) for f in fields} for c in contacts], default=str), mimetype="application/json", headers={"Content-Disposition": "attachment; filename=sendra-contacts.json"})
    output = io.StringIO(); writer = csv.writer(output, delimiter="\t" if fmt == "tsv" else ","); writer.writerow(fields)
    for c in contacts: writer.writerow([safe_csv_value(getattr(c, f)) for f in fields])
    return Response(output.getvalue(), mimetype="text/tab-separated-values" if fmt == "tsv" else "text/csv", headers={"Content-Disposition": f"attachment; filename=sendra-contacts.{fmt}"})


@contacts_bp.route("/import", methods=["GET", "POST"])
def import_contacts():
    if request.method == "GET":
        # Only a specific history entry can resume an upload.
        job_id = request.args.get("job_id")
        job = None
        if job_id:
            job = ContactImport.query.filter_by(id=job_id, workspace_id=workspace_key()).first_or_404()
        return render_template("contacts/import.html", active="contacts", job=job, segments=manual_lists(),
                               types=CONTACT_TYPES, selected_segment_id=request.args.get("segment_id", type=int))

    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify(message="Choose a file to import."), 400
    extension = file.filename.rsplit(".", 1)[-1].lower()
    if extension not in {"csv", "tsv", "txt", "json"}:
        return jsonify(message="Choose a CSV, TSV, TXT or JSON file."), 400
    if file.mimetype not in {"text/plain", "text/csv", "text/tab-separated-values", "application/json",
                             "application/octet-stream", "application/vnd.ms-excel", "application/csv", ""}:
        return jsonify(message="Unsupported file type."), 415
    raw = file.read()
    if not raw or b"\x00" in raw or raw.startswith((b"PK\x03\x04", b"%PDF-", b"\x89PNG", b"\xff\xd8\xff")):
        return jsonify(message="Expected a text file."), 400
    digest = hashlib.sha256(raw).hexdigest()
    header = request.form.get("header") != "no"
    try:
        info = preview(raw, extension, header)
    except (ValueError, csv.Error):
        return jsonify(message="Cannot read this file. Check the encoding and delimiters."), 400
    try:
        options = import_options(request.form)
    except ValueError as error:
        return jsonify(message=str(error)), 400
    record, message = reserve_import(file.filename, len(raw), digest, can_reuse(options))
    if not record:
        return jsonify(message=message), 409
    if message:
        return jsonify(url=url_for("contacts.import_status", job_id=record.id)), 202
    path = upload_path(record.id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        record.settings = {**options, "header": header, "width": len(info["columns"])}
        record.status = "Mapping"
        db.session.commit()
    except OSError:
        db.session.rollback()
        path.unlink(missing_ok=True)
        return jsonify(message="Could not store the file. Please retry."), 503
    return jsonify(**info, options=record.settings, segment_id=record.settings.get('segment_id'), url=url_for("contacts.confirm_import", job_id=record.id))


@contacts_bp.get("/import/<uuid:job_id>/preview")
def import_preview(job_id):
    record = db.get_or_404(ContactImport, str(job_id))
    if record.status != "Mapping":
        return jsonify(url=url_for("contacts.import_status", job_id=record.id)), 202
    path = upload_path(record.id)
    if not path.exists():
        fail_import(record.id)
        return jsonify(message="Upload unavailable. Please choose the file again."), 404
    info = preview(path.read_bytes(), record.file_name.rsplit(".", 1)[-1].lower(), record.settings["header"])
    return jsonify(**info, options=record.settings, segment_id=record.settings.get('segment_id'), name=record.file_name, url=url_for("contacts.confirm_import", job_id=record.id))


@contacts_bp.post("/import/<uuid:job_id>/confirm")
def confirm_import(job_id):
    record = db.get_or_404(ContactImport, str(job_id), with_for_update=True)
    if record.status != "Mapping":
        return jsonify(message="This upload is no longer awaiting column selection."), 409
    path = upload_path(record.id)
    if request.form.get("cancel"):
        record.status = "Cancelled"
        record.completed_at = datetime.now(timezone.utc)
        db.session.commit()
        path.unlink(missing_ok=True)
        return jsonify(status="Cancelled")
    mapping = request.form.getlist("field")
    selected = [field for field in mapping if field]
    if (len(mapping) != record.settings["width"] or "email" not in selected
            or len(set(selected)) != len(selected) or not set(selected).issubset(set(FIELDS) | definitions().keys())):
        return jsonify(message="Map Email and choose each destination only once."), 400
    job = record.id
    try:
        options = import_options(request.form, record.settings)
    except ValueError as error:
        return jsonify(message=str(error)), 400
    if not can_reuse(options) and ContactImport.query.filter_by(
        workspace_id=workspace_key(), file_hash=record.file_hash, status="Completed"
    ).filter((ContactImport.imported > 0) | (ContactImport.updated > 0)).first():
        return jsonify(message="This file has already been imported. Select a manual segment or a suppression status to reuse it."), 409
    if options["new_segment"]:
        target = Segment(name=options["new_segment"], workspace_id=record.workspace_id)
        db.session.add(target)
        try:
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            return jsonify(message="A segment with this name already exists. Select it or choose another name."), 409
        options["segment_id"] = target.id
    record.status = "Pending"
    record.settings = dict(record.settings, mapping=mapping, queued=True, **options)
    db.session.commit()
    try:
        process_import.delay(job)
    except Exception:
        fail_import(job)
        path.unlink(missing_ok=True)
        return jsonify(message="Could not queue the import. Please retry."), 503
    return jsonify(url=url_for("contacts.import_status", job_id=job)), 202


@contacts_bp.get("/import/<uuid:job_id>/status")
def import_status(job_id):
    record = db.get_or_404(ContactImport, str(job_id))
    stats = record.settings
    return jsonify(name=record.file_name, status=record.status, total=record.total_records,
                   added=stats.get("added", record.imported), invalid=stats.get("invalid", record.invalid),
                   duplicates=stats.get("duplicates", record.duplicates), linked=stats.get("linked", 0),
                   blacklisted=stats.get("blacklisted", record.blacklisted),
                   contact_type=stats.get("contact_type", "keep"), updated=stats.get("updated", record.updated),
                   processed=stats.get("processed", 0), message=stats.get("message", ""))


def import_history():
    imports = ContactImport.query.order_by(ContactImport.created_at.desc()).all()
    targets = {item.id: item.name for item in manual_lists()}
    return render_template("contacts/import_history.html", imports=imports, active="contacts", targets=targets, types=CONTACT_TYPES)
