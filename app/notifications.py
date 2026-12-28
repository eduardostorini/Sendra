from datetime import timezone

from flask import jsonify, url_for

from .extensions import db, workspace_key
from .modules.contacts.models import BackgroundJob, ContactExport, ContactImport
from .modules.forms.models import FormSubmission, PublishedForm


LIMIT = 20


def notifications():
    """Recent workspace events. Never include form answers or exported contents."""
    key = workspace_key()
    items = []

    def add(kind, event_id, timestamp, title, detail, url, failed=False):
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        stamp = timestamp.astimezone(timezone.utc).isoformat()
        items.append(dict(id=f"{kind}:{event_id}:{stamp}", title=title, detail=detail,
                          url=url, timestamp=stamp, failed=failed))

    imports = ContactImport.query.filter(
        ContactImport.workspace_id == key, ContactImport.status.in_(("Completed", "Failed", "Pending", "Processing"))
    ).order_by(db.func.coalesce(ContactImport.completed_at, ContactImport.created_at).desc()).limit(LIMIT)
    for job in imports:
        options = job.settings or {}
        status = job.status
        if status == "Completed":
            detail = f"{job.imported:,} added · {job.updated:,} updated · {options.get('linked', 0):,} linked"
        elif status == "Failed":
            detail = options.get("message") or "Review the import details."
        else:
            status = "Queued" if status == "Pending" else status
            detail = f"{options.get('processed', 0):,} rows processed"
        add("import-" + status, job.id, job.completed_at or job.created_at,
            status + " · " + job.file_name, detail, url_for("contacts.import_contacts", job_id=job.id),
            status == "Failed")

    for export in ContactExport.query.filter_by(workspace_id=key).order_by(ContactExport.created_at.desc()).limit(LIMIT):
        add("export", export.id, export.created_at, "Contact export", f"{(export.format or 'File').upper()} · {export.status}",
            url_for("contacts.list_contacts"), export.status == "Failed")

    responses = (db.session.query(FormSubmission.id, FormSubmission.created_at, PublishedForm.id,
                                  PublishedForm.definition["name"].as_string())
                 .join(PublishedForm, PublishedForm.id == FormSubmission.form_id)
                 .filter(PublishedForm.workspace_id == key)
                 .order_by(FormSubmission.created_at.desc()).limit(LIMIT))
    for entry_id, created, form_id, name in responses:
        add("form", entry_id, created, "New form submission", name,
            url_for("forms.responses", form_id=form_id))

    jobs = BackgroundJob.query.filter_by(workspace_id=key).filter(
        BackgroundJob.status.in_(("Completed", "Failed"))).order_by(BackgroundJob.created_at.desc()).limit(LIMIT)
    for job in jobs:
        updated = (job.metadata_json or {}).get("updated", 0)
        failed = job.status == "Failed"
        if failed or updated:
            add("job", job.id, job.created_at, job.type, "Failed" if failed else f"{updated:,} company names filled",
                url_for("settings", section="background-jobs"), failed)

    items.sort(key=lambda item: item["timestamp"], reverse=True)
    response = jsonify(workspace=key, items=items[:LIMIT])
    response.cache_control.no_store = True
    return response
