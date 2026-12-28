import json
from copy import deepcopy
from io import BytesIO

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy.orm.exc import StaleDataError
from werkzeug.utils import secure_filename

from app.extensions import db, workspace_key
from ..contacts.models import Contact, GlobalSuppression
from ..contacts.validators import normalize_email
from ..drip.models import SendingAccount
from ..segments.models import SegmentAttributes
from .catalog import BLOCKS, TEMPLATES
from .delivery import available_lists, send_list, send_test
from .message import (FONTS, MAX_BYTES, MAX_FILES, SAMPLE, TOKENS, campaign_fields, clean_design, clean_headers,
                      clean_text, delivery_options, message_file, personalize, recipient_values, render_body)
from .models import EmailAttachment, EmailDraft

emails_bp = Blueprint("emails", __name__, url_prefix="/s/emails", template_folder="templates")
SETTINGS = ("internal_name", "subject", "preheader", "from_name", "from_address", "reply_to",
            "bcc", "use_owner", "include_unsubscribed", "headers", "design")


def drafts():
    return EmailDraft.query.filter_by(workspace_id=workspace_key(), is_campaign=request.blueprint == "campaigns")


def get_draft(key):
    return drafts().filter_by(id=key).first_or_404()


def get_recipient(key):
    if not key:
        return None, {}
    contact = Contact.query.filter_by(workspace_id=workspace_key(), id=key, deleted_at=None).first_or_404()
    extra = db.session.get(SegmentAttributes, key)
    return contact, extra.attributes if extra else {}


def files(draft):
    return [dict(id=item.id, name=item.filename, size=item.size,
                 url=url_for(".attachment", key=draft.id, file_id=item.id))
            for item in draft.attachments]


@emails_bp.get("")
def library():
    term = request.args.get("q", "").strip()[:180]
    query = drafts()
    if term:
        query = query.filter(db.or_(EmailDraft.internal_name.icontains(term, autoescape=True),
                                   EmailDraft.subject.icontains(term, autoescape=True)))
    page = db.paginate(query.order_by(EmailDraft.updated_at.desc(), EmailDraft.id.desc()).statement,
                       per_page=20, error_out=False)
    previews = {key: render_body(value["design"], value["preheader"], SAMPLE)
                for key, value in TEMPLATES.items() if key != "blank"}
    return render_template("emails/library.html", title=request.blueprint.title(), active=request.blueprint, templates=TEMPLATES,
                           previews=previews, page=page, term=term)


@emails_bp.get("/new")
@emails_bp.get("/<int:key>")
def editor(key=None):
    accounts = SendingAccount.available()
    draft = get_draft(key) if key else None
    starter = TEMPLATES.get(request.args.get("template", "blank"))
    if not draft and not starter:
        abort(404)
    if draft:
        data = {key: getattr(draft, key) for key in SETTINGS}
        data.update(revision=draft.revision, attachments=files(draft))
    else:
        data = dict(from_name="", from_address="", reply_to="", bcc="", use_owner=False,
                    include_unsubscribed=False, headers=[], attachments=[], revision=0, **starter)
    if not data["from_address"] and accounts:
        data["from_address"] = accounts[0].address
        data["from_name"] = data["from_name"] or accounts[0].sender
    return render_template("emails/editor.html", title="Campaign builder" if request.blueprint == "campaigns" else "Email builder",
                           accounts=accounts,
                           active=request.blueprint, data=data,
                           draft=draft, blocks={kind: dict(kind=kind, **props) for kind, props in BLOCKS.items()},
                           fonts=FONTS, tokens=TOKENS, custom_fields=campaign_fields(),
                           lists=available_lists().all() if request.blueprint == "campaigns" else [])


@emails_bp.post("/<int:key>/send-test")
def campaign_test(key):
    if request.blueprint != "campaigns":
        abort(404)
    draft = get_draft(key)
    if request.form.get("revision", type=int) != draft.revision:
        return jsonify(error="Campaign changed. Reload the editor."), 409
    try:
        address = normalize_email(request.form.get("email"))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    if GlobalSuppression.matches(address):
        return jsonify(error="This address or domain is blocked."), 400
    return send_test(draft, address)


@emails_bp.post("/<int:key>/send-list")
def campaign_send(key):
    if request.blueprint != "campaigns":
        abort(404)
    draft = drafts().filter_by(id=key).with_for_update().first_or_404()
    if request.form.get("revision", type=int) != draft.revision:
        return jsonify(error="Campaign changed. Reload the editor."), 409
    segment = available_lists().filter_by(id=request.form.get("segment", type=int)).first()
    if not segment:
        return jsonify(error="Select a ready list and try again."), 400
    return send_list(draft, segment, request.form.get("confirmation"))


def populate(draft, data):
    for key, limit in (("internal_name", 180), ("subject", 255), ("from_name", 180), ("preheader", 255)):
        setattr(draft, key, clean_text(data.get(key, ""), limit))
    if not draft.internal_name:
        raise ValueError("Enter an internal name.")
    for key in ("from_address", "reply_to"):
        value = clean_text(data.get(key, ""), 320)
        setattr(draft, key, normalize_email(value) if value else "")
    bcc = clean_text(data.get("bcc", ""), 2000)
    addresses = [normalize_email(value) for value in bcc.replace(";", ",").split(",") if value.strip()]
    draft.bcc = ", ".join(dict.fromkeys(addresses))
    draft.use_owner = data.get("use_owner") is True
    draft.include_unsubscribed = data.get("include_unsubscribed") is True
    draft.headers = clean_headers(data.get("headers", []))
    draft.design = clean_design(data.get("design"))


def update_files(draft):
    removed = set(request.form.getlist("remove"))
    draft.attachments = [item for item in draft.attachments if str(item.id) not in removed]
    size = sum(item.size for item in draft.attachments)
    for upload in request.files.getlist("attachments"):
        if not upload.filename:
            continue
        filename = clean_text(upload.filename.replace("\\", "/").split("/")[-1])
        if not filename or filename in (".", ".."):
            raise ValueError("Invalid attachment name.")
        content = upload.read(MAX_BYTES - size + 1)
        size += len(content)
        if size > MAX_BYTES or len(draft.attachments) >= MAX_FILES:
            raise ValueError("Attach up to 10 files totaling 20 MB.")
        draft.attachments.append(EmailAttachment(filename=filename, size=len(content), content=content))


@emails_bp.post("/save")
@emails_bp.post("/<int:key>/save")
def save(key=None):
    draft = get_draft(key) if key else EmailDraft(workspace_id=workspace_key(), is_campaign=request.blueprint == "campaigns")
    try:
        payload = request.files.get("message")
        data = json.load(payload.stream) if payload else json.loads(request.form.get("message", ""))
        if not isinstance(data, dict):
            raise ValueError("Invalid email data.")
        if key and data.get("revision") != draft.revision:
            raise StaleDataError()
        populate(draft, data)
        update_files(draft)
        if key:
            draft.revision += 1
        db.session.add(draft)
        db.session.commit()
    except StaleDataError:
        db.session.rollback()
        return jsonify(error="This email was edited in another tab. Reload before saving."), 409
    except ValueError as error:
        db.session.rollback()
        return jsonify(error=str(error)), 400
    return jsonify(url=url_for(".editor", key=draft.id), save=url_for(".save", key=draft.id),
                   revision=draft.revision, attachments=files(draft),
                   export=url_for(".export", key=draft.id, kind="html"))


@emails_bp.post("/preview")
def preview():
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    contact, attributes = get_recipient(data.get("contact"))
    values = recipient_values(contact, attributes)
    try:
        design = clean_design(data.get("design"))
        preheader = clean_text(data.get("preheader", ""))
        subject = clean_text(data.get("subject", ""))
        sender = ""
        problem = ""
        if contact and not data.get("editing"):
            draft = EmailDraft()
            try:
                populate(draft, data)
                sender = " ".join(filter(None, delivery_options(draft, contact, attributes)))
            except ValueError as error:
                problem = str(error)
        return jsonify(html=render_body(design, preheader, values, editing=data.get("editing") is True),
                       subject=personalize(subject, values), preheader=personalize(preheader, values),
                       sender=sender, problem=problem)
    except ValueError as error:
        return jsonify(error=str(error)), 400


@emails_bp.get("/<int:key>/file/<int:file_id>")
def attachment(key, file_id):
    draft = get_draft(key)
    item = EmailAttachment.query.filter_by(draft_id=draft.id, id=file_id).first_or_404()
    return send_file(BytesIO(item.content), mimetype="application/octet-stream",
                     download_name=item.filename, as_attachment=True)


@emails_bp.get("/<int:key>/export/<kind>")
def export(key, kind):
    draft = get_draft(key)
    contact, attributes = get_recipient(request.args.get("contact"))
    try:
        if kind == "html":
            values = recipient_values(contact, attributes)
            content = render_body(draft.design, draft.preheader, values).encode()
        elif kind == "eml":
            content = message_file(draft, contact, attributes)
        else:
            abort(404)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    name = secure_filename(draft.internal_name) or "email"
    return send_file(BytesIO(content), mimetype="application/octet-stream",
                     download_name=f"{name}.{kind}", as_attachment=True)


@emails_bp.post("/<int:key>/duplicate")
def duplicate(key):
    original = get_draft(key)
    copy = EmailDraft(workspace_id=original.workspace_id, is_campaign=original.is_campaign,
                      **{field: deepcopy(getattr(original, field)) for field in SETTINGS})
    copy.internal_name = original.internal_name[:173] + " (copy)"
    copy.attachments = [EmailAttachment(filename=a.filename, size=a.size, content=a.content) for a in original.attachments]
    db.session.add(copy)
    db.session.commit()
    return redirect(url_for(".editor", key=copy.id), 303)


@emails_bp.post("/<int:key>/delete")
def delete(key):
    draft = get_draft(key)
    if request.form.get("revision", type=int) != draft.revision:
        abort(409)
    db.session.delete(draft)
    db.session.commit()
    flash("Draft deleted.", "success")
    return redirect(url_for(".library"), 303)
