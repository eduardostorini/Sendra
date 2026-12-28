"""Audience choices shared by upload, preview, confirmation and Celery."""

from app.extensions import workspace_key
from app.modules.segments.models import Segment


CONTACT_TYPES = {
    "keep": "Keep existing · Unknown for new contacts",
    "subscribed": "Subscribed",
    "unsubscribed": "Unsubscribed",
    "bounced": "Bounced",
    "blocked": "Blocked",
}


def import_options(form, previous=None):
    previous = previous or {}
    status = form.get("contact_type", previous.get("contact_type", "keep"))
    if status not in CONTACT_TYPES:
        raise ValueError("Choose a valid contact type.")
    draft = "new" if previous.get("new_segment") else previous.get("segment_id") or ""
    target = str(form.get("segment_id", draft)).strip()
    name = ""
    if target == "new":
        name = form.get("new_segment", previous.get("new_segment", "")).strip()
        if not name or len(name) > 120:
            raise ValueError("Enter a segment name up to 120 characters.")
        if Segment.query.filter_by(workspace_id=workspace_key(), name=name).first():
            raise ValueError("This segment already exists. Select it or choose another name.")
        target = ""
    if target:
        if not target.isascii() or not target.isdigit() or len(target) > 9 or not Segment.query.filter_by(
            workspace_id=workspace_key(), id=int(target), revision=0
        ).first():
            raise ValueError("Choose an existing manual segment.")
    return {"segment_id": int(target) if target else None, "new_segment": name, "contact_type": status}


def can_reuse(options):
    return bool(options.get("segment_id") or options.get("new_segment") or
                options.get("contact_type") in {"bounced", "blocked", "unsubscribed"})

