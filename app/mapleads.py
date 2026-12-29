"""Authenticated MapLeads gateway and CRM import."""
import hashlib
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from flask import Blueprint, Response, abort, g, render_template, request, url_for
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError

from .extensions import db
from .modules.contacts.models import Contact, MapLeadContact
from .modules.contacts.services import save_contact
from .modules.contacts.validators import normalize_email
from .modules.segments.models import Membership, Segment

bp = Blueprint("mapleads", __name__, url_prefix="/s/mapleads")


def workspace():
    return "ws_" + hashlib.sha256(g.workspace_id.encode()).hexdigest()[:40]


@bp.get("")
def page():
    return render_template("mapleads.html", active="mapleads", title="MapLeads", key=workspace())


def upstream(path, body=None):
    req = Request("http://map-api:18743/" + path, data=body, headers={
        "Host": "localhost", "X-Map-Workspace": workspace(), "Content-Type": "application/json"
    })
    try:
        return urlopen(req, timeout=60)
    except HTTPError as exc:
        return exc
    except (URLError, TimeoutError):
        abort(503)


@bp.route("/<key>/", defaults={"path": ""})
@bp.route("/<key>/<path:path>", methods=["GET", "POST"])
def gateway(key, path):
    if key != workspace():
        abort(403)
    body = None
    if request.method == "POST":
        if not request.is_json or not isinstance(request.json, dict):
            abort(400)
        if path == "api/sendra-options":
            return {"lists": [{"id": s.id, "name": s.name} for s in
                              Segment.query.order_by(Segment.name) if not s.dynamic]}
        if path == "api/sendra-save":
            try:
                return save(request.json)
            except IntegrityError:
                db.session.rollback()
                return {"error": "Conflito ao salvar. Atualize a lista e tente novamente."}, 409
        if not re.fullmatch("api/[a-z]+", path):
            abort(404)
        body = request.get_data()
    elif path and not re.fullmatch(r"status|(?:events|download)/[0-9]+|static/[\w./-]+", path):
        abort(404)
    if ".." in path:
        abort(404)
    db.session.remove()
    res = upstream(path, body)

    if path == "api/business" and res.code == 200:
        with res:
            row = json.load(res)
        identity = row.pop("map_identity", None)
        contacts = Contact.query.filter_by(workspace_id=g.workspace_id, deleted_at=None)
        link = db.session.get(MapLeadContact, (g.workspace_id, identity_key(identity))) if identity else None
        if link:
            contact = contacts.filter_by(id=link.contact_id).first()
        else:
            # Older imports predate the persistent MapLeads identity.
            email = primary(row)
            contact = contacts.filter(func.lower(Contact.email) == email).first() if email else None
        row["sendra_url"] = url_for("contacts.detail", contact_id=contact.id) if contact else None
        return row

    def chunks():
        with res:
            while chunk := res.read1(65536):
                yield chunk

    headers = {h: res.headers[h] for h in ("Content-Type", "Content-Disposition") if h in res.headers}
    headers["X-Accel-Buffering"] = "no"
    response = Response(chunks(), status=res.code, headers=headers)
    response.call_on_close(res.close)
    return response


def identity_key(value):
    return hashlib.sha256(value.encode()).hexdigest()


def primary(row):
    for field in ("email", "emails"):
        for value in re.split("[,;]", str(row.get(field) or "")):
            try:
                return normalize_email(value)
            except ValueError:
                continue


def save(data):
    if db.engine.dialect.name == "postgresql":
        db.session.execute(text("select pg_advisory_xact_lock(hashtext(:key))"),
                           {"key": "map-import:" + g.workspace_id})
    segment = None
    choice = data.get("list")
    if choice == "new":
        name = str(data.get("name") or "").strip()
        if not 1 <= len(name) <= 120:
            return {"error": "Informe o nome da lista."}, 400
        if Segment.query.filter(func.lower(Segment.name) == name.lower()).first():
            return {"error": "Essa lista já existe. Escolha a lista existente."}, 409
        segment = Segment(name=name)
        db.session.add(segment)
        db.session.flush()
    elif choice:
        if not str(choice).isdigit():
            abort(400)
        segment = Segment.query.filter_by(id=int(choice), workspace_id=g.workspace_id).first()
        if not segment or segment.dynamic:
            return {"error": "Selecione uma lista manual disponível."}, 400
    payload = {"filter": data.get("filter"), "name": "Sendra · " + (
        f"#{segment.id} {segment.name}" if segment else "Salvos")}
    with upstream("sendra", json.dumps(payload).encode()) as res:
        if res.code != 200:
            return Response(res.read(), res.code, content_type=res.headers["Content-Type"])
        rows = json.load(res)["rows"]
    created = missing = archived = added = 0
    seen = set()
    for row in rows:
        email = primary(row)
        identity = identity_key(row["identity"])
        link = db.session.get(MapLeadContact, (g.workspace_id, identity))
        contact = Contact.query.filter_by(id=link.contact_id, workspace_id=g.workspace_id).first() if link else None
        if not contact and email:
            contact = Contact.query.filter(func.lower(Contact.email) == email).first()
        if contact and contact.deleted_at:
            archived += 1
            continue
        if not contact:
            fields = {"company_name": ("title", 180), "phone": ("phone", 60),
                      "website": ("website", 500), "address": ("address", 255),
                      "city": ("city", 120), "industry": ("category", 120)}
            values = {field: str(row.get(key) or "")[:size] for field, (key, size) in fields.items()}
            contact = save_contact(dict(values, email=email, lead_source="MapLeads"),
                                   source="MapLeads", commit=False)
            created += 1
        if not link:
            db.session.add(MapLeadContact(identity=identity, contact_id=contact.id))
        if contact.id in seen:
            continue
        seen.add(contact.id)
        missing += int(not contact.email)
        if segment and not db.session.get(Membership, (segment.id, contact.id)):
            db.session.add(Membership(segment_id=segment.id, contact_id=contact.id))
            added += 1
    db.session.commit()
    return dict(total=len(rows), created=created, reused=len(seen)-created, missing=missing,
                archived=archived, added=added, duplicates=len(rows)-archived-len(seen))
