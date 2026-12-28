import csv
import io
import json
import re
from itertools import islice
from time import monotonic

from email_validator import validate_email, EmailNotValidError
from flask import Response, current_app, flash, jsonify, request, stream_with_context
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.extensions import db
from .imports import preview, read_rows
from .models import GlobalSuppression
from .validators import normalize_email, safe_csv_value


# Keep candidate matching simple. The contact validator checks the full address.
ADDRESS = re.compile(r"""(?<![^\s@<>()\[\],;:"|])[^\s@<>()\[\],;:"|]+@[^\s@<>()\[\],;:"|]+""")


def extract(rows, indexes, domains, entries):
    invalid = duplicates = 0
    for row in rows:
        if not row:
            continue
        cells = row if indexes is None else (row[i] for i in indexes if i < len(row))
        found = False
        for cell in cells:
            text = str(cell or "").strip()
            if not text:
                continue
            if domains:
                try:
                    domain = validate_email("check@" + text.removeprefix("@").lower(),
                                            check_deliverability=False).domain
                except EmailNotValidError:
                    invalid += 1
                    continue
                candidates = [domain]
            else:
                candidates = (match.group().rstrip(".!?") for match in ADDRESS.finditer(text))
            for candidate in candidates:
                found = True
                try:
                    value = candidate if domains else normalize_email(candidate)
                except ValueError:
                    invalid += 1
                    continue
                if value in entries:
                    duplicates += 1
                else:
                    entries[value] = "domain" if domains else "email"
        if not found and not domains:
            invalid += 1
    return duplicates, invalid


def process_file(rows, indexes, domains, action, read_rows_again=None):
    streaming = read_rows_again is not None
    entries = {}
    duplicates = invalid = processed = 0
    if streaming:
        yield dict(stage="count", processed=0)
        total = 0
        last = monotonic()
        for total, _ in enumerate(rows, 1):
            if total % 500 == 0 and monotonic() - last >= 0.2:
                yield dict(stage="count", processed=total)
                last = monotonic()
        rows = read_rows_again()
        yield dict(stage="validate", processed=0, total=total, invalid=0, unique=0)
    while batch := list(islice(rows, 200)):
        repeated, bad = extract(batch, indexes, domains, entries)
        duplicates += repeated
        invalid += bad
        processed += len(batch)
        if streaming and (processed == total or monotonic() - last >= 0.15):
            yield dict(stage="validate", processed=processed, total=total, invalid=invalid, unique=len(entries))
            last = monotonic()
    if not entries:
        yield dict(message="No valid domains found." if domains else "No valid emails found.")
        return
    if action == "download":
        yield entries
        return

    insert = pg_insert if db.engine.dialect.name == "postgresql" else sqlite_insert
    statement = insert(GlobalSuppression).on_conflict_do_nothing(index_elements=["value"])
    records = (dict(value=value, kind=kind, reason="Blacklist import") for value, kind in entries.items())
    added = saved = 0
    if streaming:
        yield dict(stage="save", processed=0, total=len(entries))
    while batch := list(islice(records, 500)):
        inserted = db.session.execute(statement.values(batch).returning(GlobalSuppression.id))
        added += len(inserted.all())
        saved += len(batch)
        if streaming:
            yield dict(stage="save", processed=saved, total=len(entries), added=added)
    GlobalSuppression.sync_contacts()
    db.session.commit()
    duplicates += len(entries) - added
    yield dict(added=added, duplicates=duplicates, invalid=invalid)


def stream_import(events):
    try:
        for event in events:
            yield json.dumps(event) + "\n"
    except GeneratorExit:
        db.session.rollback()
        raise
    except (ValueError, csv.Error):
        db.session.rollback()
        yield json.dumps(dict(message="Check the file format, encoding and selected column.")) + "\n"
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Blacklist import failed")
        yield json.dumps(dict(message="Could not finish the blacklist import. Please retry.")) + "\n"


def import_blacklist():
    upload = request.files.get("file")
    action = request.form.get("action")
    if not upload or "." not in upload.filename or action not in {"preview", "import", "download"}:
        return jsonify(message="Choose a file and an action."), 400
    extension = upload.filename.rsplit(".", 1)[1].lower()
    if extension not in {"csv", "tsv", "txt", "json"}:
        return jsonify(message="Choose a CSV, TSV, TXT or JSON file."), 400
    raw = upload.read()
    header = request.form.get("header") == "yes"
    try:
        if action == "preview":
            info = preview(raw, extension, header)
            return jsonify(columns=info["columns"], samples=info["samples"],
                           email=next((i for i, field in enumerate(info["suggestions"]) if field == "email"), None))
        columns, rows = read_rows(raw, extension, header)
        sources = request.form.getlist("column") or ["all"]
        if request.form.get("mapping") == "selected" and sources == ["all"]:
            return jsonify(message="Select at least one column."), 400
        indexes = None if sources == ["all"] else list(dict.fromkeys(int(i) for i in sources))
        if not columns or len(columns) > 1000 or any(not 0 <= i < len(columns) for i in indexes or []):
            raise ValueError
        domains = request.form.get("kind") == "domain"
        if domains and (indexes is None or action == "download"):
            return jsonify(message="Choose a column for domains or switch to emails."), 400
        if action == "import" and request.accept_mimetypes.best == "application/x-ndjson":
            events = process_file(rows, indexes, domains, action, lambda: read_rows(raw, extension, header)[1])
            return Response(stream_with_context(stream_import(events)), mimetype="application/x-ndjson",
                            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        result = next(process_file(rows, indexes, domains, action))
        if "message" in result:
            return jsonify(result), 400
    except (ValueError, csv.Error):
        return jsonify(message="Check the file format, encoding and selected column."), 400
    if action == "download":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["email"])
        writer.writerows([safe_csv_value(address)] for address in result)
        return Response(output.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=emails.csv", "Cache-Control": "no-store"})

    flash("Blacklist import: {added} added, {duplicates} duplicates, {invalid} invalid.".format(**result), "success")
    return jsonify(result)
