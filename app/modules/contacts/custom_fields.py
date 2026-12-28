"""Workspace field definitions. Contact values share the existing attributes JSON."""
import re
import unicodedata

from flask import flash, redirect, request, url_for
from sqlalchemy.exc import IntegrityError

from app.extensions import db, workspace_key
from ..segments.filters import IMPORT_FIELDS, NUMBERS, attribute_value
from ..segments.models import SegmentAttributes
from .models import Contact


class CustomField(db.Model):
    __tablename__ = "contact_custom_fields"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), db.ForeignKey("workspaces.id", ondelete="CASCADE"),
                             nullable=False, default=workspace_key)
    key = db.Column(db.String(64), nullable=False)
    label = db.Column(db.String(100), nullable=False)
    __table_args__ = (db.UniqueConstraint("workspace_id", "key", name="uq_custom_field_key"),)


def field_key(label):
    ascii_name = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    return re.sub("[^a-z0-9]+", "_", ascii_name.lower()).strip("_")


def definitions(workspace_id=None):
    return dict(db.session.query(CustomField.key, CustomField.label).filter_by(
        workspace_id=workspace_id or workspace_key()).order_by(CustomField.label).all())


def populated_attributes():
    """Count contact attributes without loading entire JSON documents into Python."""
    expand = db.func.json_each_text if db.engine.dialect.name == "postgresql" else db.func.json_each
    pairs = expand(SegmentAttributes.attributes).table_valued("key", "value")
    query = (db.session.query(pairs.c.key, db.func.count()).select_from(SegmentAttributes)
            .join(Contact, Contact.id == SegmentAttributes.contact_id).join(pairs, db.true())
            .filter(Contact.workspace_id == workspace_key(), Contact.deleted_at.is_(None),
                    db.func.trim(pairs.c.value) != "").group_by(pairs.c.key))
    return query, pairs


def attribute_stats():
    query, pairs = populated_attributes()
    numeric = db.case((pairs.c.key.in_(NUMBERS & IMPORT_FIELDS.keys()), db.cast(pairs.c.value, db.Numeric)))
    return query.add_columns(db.func.sum(numeric)).all()


def field_directory():
    fields = definitions()
    query, _ = populated_attributes()
    counts = dict(query.all())
    for key in sorted(counts.keys() & IMPORT_FIELDS.keys()):
        fields.setdefault(key, IMPORT_FIELDS[key])
    return fields, counts


def create_custom_field():
    from .imports import ALIASES, FIELDS
    from ..emails.message import TOKEN_FIELDS

    label = request.form.get("label", "").strip()
    key = field_key(label)
    if not label or len(label) > 100 or any(ord(char) < 32 for char in label):
        flash("Enter a field name up to 100 characters.", "error")
    elif not re.fullmatch("[a-z][a-z0-9_]{0,63}", key):
        flash("Use a name that starts with a letter and generates a key of up to 64 characters.", "error")
    elif (key in FIELDS or key in ALIASES or key in TOKEN_FIELDS or key in Contact.__table__.columns
          or key in {"owner_email", "owner_name", "owner_address", "constructor", "prototype"}):
        flash("This name is reserved for an existing contact field. Choose another name.", "error")
    else:
        try:
            db.session.add(CustomField(label=label, key=key))
            db.session.commit()
            flash(f"Field added. Use {{{key}}} in campaigns.", "success")
        except IntegrityError:
            db.session.rollback()
            flash("This field already exists in this workspace.", "error")
    return redirect(url_for("settings", section="custom-fields"), code=303)


def contact_fields(contact):
    fields = definitions()
    row = db.session.get(SegmentAttributes, contact.id) if contact else None
    values = row.attributes if row else {}
    for key in values:
        if key in IMPORT_FIELDS:
            fields.setdefault(key, IMPORT_FIELDS[key])
    return dict(custom_fields=fields, custom_values=values)


def save_attributes(contact, data):
    if not any(key.startswith("custom.") for key in data):
        return []
    labels = definitions(contact.workspace_id)
    row = db.session.get(SegmentAttributes, contact.id, with_for_update=True)
    values = dict(row.attributes) if row else {}
    changed = []
    for key in labels.keys() | (values.keys() & IMPORT_FIELDS.keys()):
        name = "custom." + key
        if name not in data:
            continue
        value = data[name].strip()
        if len(value) > 2000 or "\x00" in value:
            raise ValueError("Custom field values must be at most 2,000 characters.")
        if value == str(values.get(key, "")):
            continue
        if value:
            values[key] = attribute_value(key, value)
        else:
            values.pop(key, None)
        changed.append(key)
    if changed:
        if row:
            row.attributes = values
        else:
            db.session.add(SegmentAttributes(contact_id=contact.id, attributes=values))
    return changed
