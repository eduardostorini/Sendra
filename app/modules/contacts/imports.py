import csv
import io
import json
import re
from collections import Counter
from pathlib import Path
from itertools import islice
from datetime import date, datetime, timezone

from flask import current_app
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.extensions import db, workspace_key
from app.modules.segments.filters import IMPORT_FIELDS, attribute_value
from app.modules.segments.models import Membership, Segment, SegmentAttributes
from .models import Contact, ContactActivity, ContactImport, GlobalSuppression
from .services import ALLOWED_FIELDS
from .custom_fields import definitions, field_key
from .validators import normalize_email


ALIASES = {
    "nome": "first_name", "sobrenome": "last_name", "e_mail": "email",
    "celular": "mobile_phone", "telefone": "phone", "empresa": "company_name",
    "cargo": "job_title", "cidade": "city", "estado": "state", "pais": "country",
    "position": "job_title", "locality": "city", "site": "website",
    "domain": "company_domain", "company": "company_name", "email_address": "email",
    "nome_completo": "full_name", "name": "full_name", "firstname": "first_name",
    "lastname": "last_name", "emailaddress": "email",
}


FIELDS = sorted((ALLOWED_FIELDS - {"subscription_status", "consent_date", "consent_source"}) | {"full_name"} | set(IMPORT_FIELDS))


def suggest(key):
    key = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", key.strip()).lower()
    key = re.sub(r"[\s-]+", "_", key)
    field = ALIASES.get(key, key)
    return field if field in FIELDS else ""


def read_rows(raw, extension, header=True):
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = raw.decode("cp1252")
    if extension == "json":
        rows = json.loads(content)
        if isinstance(rows, dict):
            rows = rows.get("contacts", [rows])
        if not isinstance(rows, list):
            raise ValueError("Expected an array of contacts.")
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError("Expected contact objects.")
        keys = list(dict.fromkeys(key for row in rows for key in row))
        return keys, ([row.get(key) for key in keys] for row in rows)
    first = content.partition("\n")[0]
    if first.lower().startswith("sep=") and len(first.strip()) == 5:
        delimiter = first.strip()[-1]
        content = content.partition("\n")[2]
    else:
        delimiter = "\t" if extension in {"tsv", "txt"} else max(",;\t|", key=first.count)
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=delimiter, strict=True)
    first_row = next(reader, [])
    if header:
        return first_row, reader
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=delimiter, strict=True)
    return [""] * len(first_row), reader


def preview(raw, extension, header):
    columns, rows = read_rows(raw, extension, header)
    if not columns or len(columns) > 1000:
        raise ValueError("Choose a file with 1 to 1,000 columns.")
    samples = list(islice(rows, 3))
    custom = definitions()
    names = {field_key(label): key for key, label in custom.items()}
    suggestions = []
    for i, column in enumerate(columns):
        field = suggest(column) or names.get(field_key(column), "")
        suggestions.append(field if field not in suggestions else "")
    return dict(columns=columns, suggestions=suggestions, fields=FIELDS + list(custom), labels=custom,
                samples=[[str(value or "")[:100] for value in row[:len(columns)]] for row in samples])


def prepare_row(row, custom=()):
    if not isinstance(row, dict) or None in row:
        raise ValueError("Invalid row.")
    data = {}
    overflow = []
    for field, value in row.items():
        if field == "full_name" and value:
            data["full_name"] = str(value).strip()
            continue
        if (field not in FIELDS and field not in custom) or value is None or value == "":
            continue
        value = str(value).strip()
        if field in custom and (len(value) > 2000 or "\x00" in value):
            raise ValueError(f"Field too long: {field}.")
        if field in IMPORT_FIELDS or field in custom:
            data.setdefault("_attributes", {})[field] = attribute_value(field, value)
            continue
        column = Contact.__table__.columns[field]
        if column.type.python_type is date:
            value = date.fromisoformat(value)
        elif column.type.python_type is datetime:
            value = datetime.fromisoformat(value)
        elif field == "favorite":
            value = value.lower() in {"1", "true", "yes", "on"}
        elif getattr(column.type, "length", None) and len(value) > column.type.length:
            if field in {"email", "first_name", "last_name"}:
                raise ValueError(f"Field too long: {field}.")
            overflow.append(f"{field.replace('_', ' ').title()}: {value}")
            continue
        data[field] = value
    if overflow:
        data["notes"] = "\n".join(filter(None, [data.get("notes"), *overflow]))
    full = data.pop("full_name", "")
    if full and not data.get("first_name"):
        first, _, last = full.partition(" ")
        data["first_name"] = first
        if last:
            data.setdefault("last_name", last)
    data["email"] = normalize_email(data.get("email"))
    data["first_name"] = data.get("first_name") or ""
    if len(data["first_name"]) > 120 or len(data.get("last_name", "")) > 120:
        raise ValueError("Name too long.")
    return data


def apply_contact_type(record, emails, contact_type):
    # A duplicate row may suppress delivery, but must never reactivate a contact.
    if contact_type not in {"bounced", "blocked", "unsubscribed"}:
        return
    query = db.update(Contact).where(
        Contact.workspace_id == record.workspace_id, Contact.deleted_at.is_(None),
        Contact.email.in_(list(emails))
    )
    if contact_type == "bounced":
        query = query.where(Contact.email_status != "Bounced").values(email_status="Bounced")
    elif contact_type == "blocked":
        query = query.where(Contact.subscription_status.in_(["Subscribed", "Unknown"])).values(subscription_status="Blocked")
    else:
        query = query.where(Contact.subscription_status.in_(["Subscribed", "Unknown"])).values(subscription_status="Unsubscribed")
    changed = db.session.scalars(query.returning(Contact.id)).all()
    if changed:
        db.session.execute(db.insert(ContactActivity), [
            dict(contact_id=key, type="updated", description="Import status: " + contact_type.title(),
                 source="Import", metadata_json={"import_id": record.id})
            for key in changed
        ])
        record.updated += len(changed)
    if contact_type == "bounced":
        for email in emails:
            GlobalSuppression.add_email(email, "Bounce import")


def insert_batch(record, batch):
    insert = pg_insert if db.engine.dialect.name == "postgresql" else sqlite_insert
    extras = {}
    contact_type = record.settings.get("contact_type", "keep")
    allowed = []
    for row in batch:
        if contact_type != "bounced" and GlobalSuppression.matches(row["email"]):
            record.blacklisted += 1
            continue
        if contact_type == "bounced":
            row["email_status"] = "Bounced"
        elif contact_type in {"subscribed", "unsubscribed", "blocked"}:
            row["subscription_status"] = contact_type.title()
        row["workspace_id"] = record.workspace_id
        extras.setdefault(row["email"], row.pop("_attributes", {}))
        allowed.append(row)
    batch = allowed
    if not batch:
        return
    statement = insert(Contact).on_conflict_do_nothing(
        index_elements=["workspace_id", "email"]
    ).returning(Contact.id, Contact.email)
    created = db.session.execute(statement, batch).all()
    ids = [key for key, email in created]
    apply_contact_type(record, extras, contact_type)
    attributes = [{"contact_id": key, "attributes": extras[email]} for key, email in created if extras[email]]
    if attributes:
        db.session.execute(db.insert(SegmentAttributes), attributes)
    segment_id = record.settings.get("segment_id")
    if segment_id:
        members = db.select(db.literal(segment_id), Contact.id).where(
            Contact.workspace_id == record.workspace_id, Contact.deleted_at.is_(None),
            Contact.email.in_(list(extras))
        )
        result = db.session.execute(insert(Membership).from_select(
            ["segment_id", "contact_id"], members
        ).on_conflict_do_nothing(index_elements=["segment_id", "contact_id"]).returning(Membership.contact_id))
        record.linked += len(result.all())
    if ids:
        db.session.execute(db.insert(ContactActivity), [
            dict(contact_id=key, type="created", description="Contact created",
                 source="Import", metadata_json={"import_id": record.id, "contact_type": contact_type})
            for key in ids
        ])
    record.imported += len(ids)
    record.duplicates += len(batch) - len(ids)


def reserve_import(file_name, size, digest, allow_reuse=False):
    # A transaction lock is released automatically if the worker exits.
    if db.engine.dialect.name == "postgresql":
        key = int.from_bytes(bytes.fromhex(digest[:16]), "big", signed=True)
        if not db.session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}):
            return None, "This file is currently being imported."

    previous = ContactImport.query.filter_by(workspace_id=workspace_key(), file_hash=digest)
    if not allow_reuse and previous.filter(ContactImport.status == "Completed",
                       (ContactImport.imported > 0) | (ContactImport.updated > 0)).first():
        return None, "This file has already been imported."

    now = datetime.now(timezone.utc)
    active = previous.filter(ContactImport.status.in_(["Pending", "Processing", "Mapping"])).first()
    if active and active.status == "Mapping":
        return active, None
    if active and active.settings.get("queued"):
        return active, "This file is currently being imported."
    previous.filter_by(status="Processing").update(dict(status="Failed", completed_at=now))
    record = ContactImport(file_name=file_name[:255], file_size=size,
                           file_hash=digest, status="Mapping")
    db.session.add(record)
    db.session.flush()
    return record, None


def upload_path(job_id):
    return Path(current_app.config["UPLOAD_FOLDER"]) / f"{job_id}.upload"


def fail_import(job_id):
    db.session.rollback()
    record = db.session.get(ContactImport, job_id)
    if record.status in ("Mapping", "Processing", "Pending"):
        record.status = "Failed"
        record.completed_at = datetime.now(timezone.utc)
        record.settings = {**record.settings, "message": "Import interrupted. Please retry the upload."}
        db.session.commit()


def run_import(record, raw):
    record.status = "Processing"
    db.session.commit()
    extension = record.file_name.rsplit(".", 1)[-1].lower()
    reasons = Counter()
    batch = []
    try:
        record.linked = 0
        segment_id = record.settings.get("segment_id")
        contact_type = record.settings.get("contact_type", "keep")
        record.updated = 0
        record.blacklisted = 0
        mapping = record.settings["mapping"]
        custom = definitions(record.workspace_id)
        header = record.settings["header"]
        _, rows = read_rows(raw, extension, header)
        total = sum(1 for row in rows if row)
        _, rows = read_rows(raw, extension, header)
        record.total_records = total
        db.session.commit()
        # Keep progress visible separately from the atomic contact transaction.
        job_id = record.id
        db.session.expunge(record)
        with db.session.begin_nested():
            if segment_id:
                target = Segment.query.filter_by(id=segment_id, workspace_id=record.workspace_id, revision=0).with_for_update().first()
                if not target:
                    raise ValueError("Segment unavailable.")
            for processed, row in enumerate(filter(bool, rows), 1):
                try:
                    data = {key: value for key, value in zip(mapping, row) if key}
                    batch.append(prepare_row(data, custom))
                except ValueError as error:
                    reason = str(error)
                    if reason not in {"Email is required.", "Invalid row.", "Name too long."} and not reason.startswith("Field too long:"):
                        reason = "Invalid email or field format."
                    reasons[reason] += 1
                    record.invalid += 1
                if len(batch) == 500:
                    insert_batch(record, batch)
                    batch.clear()
                if processed % 100 == 0 and db.engine.dialect.name == "postgresql":
                    with db.engine.begin() as connection:
                        connection.execute(db.update(ContactImport).where(ContactImport.id == job_id).values(
                            settings={"queued": True, "segment_id": segment_id, "linked": record.linked,
                                      "contact_type": contact_type, "updated": record.updated,
                                      "processed": processed, "added": record.imported,
                                      "invalid": record.invalid, "duplicates": record.duplicates,
                                      "blacklisted": record.blacklisted}
                        ))
            if batch:
                insert_batch(record, batch)
    except (ValueError, csv.Error, db.exc.DataError, db.exc.IntegrityError):
        record.imported = record.updated = record.duplicates = record.linked = 0
        message = "Import failed. Check the file format, encoding and field values."
    else:
        message = (f"Import complete: {record.imported} contacts added, "
                   f"{record.duplicates} duplicates, {record.invalid} invalid, "
                   f"{record.blacklisted} avoided by the blacklist.")
        if not record.imported and not record.updated and not record.linked:
            message = f"No contacts added. {record.duplicates} duplicates, {record.invalid} invalid, {record.blacklisted} avoided by the blacklist."
    if segment_id:
        message += f" {record.linked} contacts added to the segment."
    if contact_type != "keep":
        message += f" {contact_type.title()} selected. {record.updated} existing contacts updated."
    if reasons:
        message += " " + " ".join(f"{reason} ({count})" for reason, count in reasons.most_common(3))
    record.settings = {"message": message, "contact_type": contact_type, "segment_id": segment_id, "linked": record.linked, "processed": record.total_records, "blacklisted": record.blacklisted}
    record.status = "Completed" if record.imported or record.updated or record.linked or record.blacklisted else "Failed"
    record.completed_at = datetime.now(timezone.utc)
    category = "success" if record.imported or record.updated or record.linked or record.blacklisted else "error"
    db.session.add(record)
    db.session.commit()
    return message, category
