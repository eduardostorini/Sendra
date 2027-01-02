import json
from uuid import uuid4
from copy import deepcopy
from io import BytesIO

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy.orm.exc import StaleDataError
from werkzeug.utils import secure_filename

from app.extensions import db, workspace_key
from ..contacts.models import Contact, GlobalSuppression
from ..contacts.validators import normalize_email
from ..drip.models import SendingAccount
from ..segments.models import Membership, Segment, SegmentAttributes
from .catalog import BLOCKS, TEMPLATES
from .delivery import available_lists, deliver_list, send_list, send_test
from .latest import latest_campaign
from .metrics import campaign_metrics
from .message import (FONTS, MAX_BYTES, MAX_FILES, SAMPLE, TOKENS, campaign_fields, clean_design, clean_headers,
                      clean_text, delivery_options, message_file, personalize, recipient_values, render_body)
from .groups import groups
from .models import CampaignDelivery, EmailAttachment, EmailDraft, SendGroup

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
                           previews=previews, page=page, term=term,
                           latest=latest_campaign(drafts()) if request.blueprint == "campaigns" else None,
                           metrics=campaign_metrics(page.items) if request.blueprint == "campaigns" else {})


RECIPIENT_FILTERS = {
    "all": ("All sent", None),
    "opened": ("Opened", CampaignDelivery.opened.is_(True)),
    "unopened": ("Not opened", CampaignDelivery.opened.is_(False)),
    "clicked": ("Clicked", CampaignDelivery.clicked.is_(True)),
    "replied": ("Replied", CampaignDelivery.replied.is_(True)),
}


@emails_bp.route("/<int:key>/recipients", methods=["GET", "POST"])
def recipients(key):
    event = request.args.get("event", "all")
    if request.blueprint != "campaigns" or event not in RECIPIENT_FILTERS:
        abort(404)
    draft = get_draft(key)
    label, condition = RECIPIENT_FILTERS[event]
    jobs = db.select(CampaignDelivery).join(Contact, Contact.id == CampaignDelivery.contact_id).where(
        CampaignDelivery.campaign_id == key, CampaignDelivery.status == "Sent",
        Contact.workspace_id == draft.workspace_id, Contact.deleted_at.is_(None))
    if condition is not None:
        jobs = jobs.where(condition)
    if request.method == "POST":
        segment = Segment(name=f"{draft.internal_name[:85]} · {label} · {uuid4().hex[:8]}",
                          description=f"Recipient snapshot from campaign #{key} ({label})")
        db.session.add(segment)
        db.session.flush()
        members = jobs.where(Contact.email == CampaignDelivery.address).with_only_columns(
            db.literal(segment.id), CampaignDelivery.contact_id)
        db.session.execute(Membership.__table__.insert().from_select(["segment_id", "contact_id"], members))
        if not Membership.query.filter_by(segment_id=segment.id).first():
            db.session.rollback()
            flash("No matching contacts with unchanged addresses.", "error")
            return redirect(url_for(".recipients", key=key, event=event), 303)
        segment_id = segment.id
        db.session.commit()
        return redirect(url_for(".editor", prospect_list=segment_id), 303)
    page = db.paginate(jobs.order_by(CampaignDelivery.address, CampaignDelivery.contact_id),
                       per_page=50, error_out=False)
    return render_template("emails/recipients.html", title="Recipients", active="campaigns",
                           draft=draft, filters=RECIPIENT_FILTERS, event=event, page=page)


def pending(draft):
    return CampaignDelivery.query.filter_by(campaign_id=draft.id).filter(
        CampaignDelivery.status.in_(["Queued", "Paused", "Sending"]))


@emails_bp.post("/<int:key>/control/<action>")
def control(key, action):
    if request.blueprint != "campaigns" or action not in ("pause", "resume", "cancel"):
        abort(404)
    draft = drafts().filter_by(id=key).with_for_update().first_or_404()
    if draft.cancelled or request.form.get("revision", type=int) != draft.revision:
        abort(409)
    jobs = pending(draft)
    batches = []
    if action == "cancel":
        draft.cancelled = True
        jobs.filter(CampaignDelivery.status != "Sending").update({"status": "Cancelled"})
    elif action == "pause":
        if not jobs.filter_by(status="Queued").update({"status": "Paused"}):
            abort(409)
    else:
        paused = jobs.filter_by(status="Paused")
        batches = [row.batch for row in paused.with_entities(CampaignDelivery.batch).distinct()]
        if not batches:
            abort(409)
        paused.update({"status": "Queued"})
    from app.queue_data import QueueEvent
    db.session.add(QueueEvent(kind="campaign", campaign=key, level="ADMIN",
                              message=f"{draft.internal_name} · {action}"))
    db.session.commit()
    for batch in batches:
        try:
            deliver_list.delay(batch)
        except Exception:
            CampaignDelivery.query.filter_by(batch=batch, status="Queued").update({"status": "Paused"})
            db.session.commit()
            flash("Could not resume delivery. Check the queue and retry.", "error")
    return redirect(url_for(".library", q=request.form.get("q", ""), page=request.form.get("page", 1, type=int)), 303)


@emails_bp.get("/new")
@emails_bp.get("/<int:key>")
def editor(key=None):
    accounts = SendingAccount.available()
    draft = get_draft(key) if key else None
    locked = paused = False
    if draft and draft.is_campaign:
        statuses = {row.status for row in pending(draft).with_entities(CampaignDelivery.status).distinct()}
        paused = "Paused" in statuses
        locked = draft.cancelled or bool(statuses - {"Paused"})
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
        data["reply_to"] = data["reply_to"] or accounts[0].reply_to
    from app.settings import browser_timezone
    return render_template("emails/editor.html", campaign_zone=browser_timezone().key, title="Campaign builder" if request.blueprint == "campaigns" else "Email builder",
                           accounts=accounts, locked=locked, paused=paused,
                           active=request.blueprint, data=data,
                           draft=draft, blocks={kind: dict(kind=kind, **props) for kind, props in BLOCKS.items()},
                           fonts=FONTS, tokens=TOKENS, custom_fields=campaign_fields(),
                           send_groups=groups().order_by(SendGroup.name).all() if request.blueprint == "campaigns" else [],
                           group_locked=bool(draft and draft.send_group_id and CampaignDelivery.query.filter_by(
                               campaign_id=draft.id).first()),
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


@emails_bp.get("/<int:key>/progress")
def progress(key):
    if request.blueprint != "campaigns":
        abort(404)
    draft = get_draft(key)
    batch = request.args.get("batch")
    jobs = CampaignDelivery.query.filter_by(campaign_id=draft.id)
    if batch:
        jobs = jobs.filter_by(batch=batch)
    counts = dict(jobs.with_entities(CampaignDelivery.status, db.func.count()).group_by(
        CampaignDelivery.status
    ).all())
    if not counts:
        abort(404)
    if request.args.get("live"):
        # Match the worker's contact order and keep each refresh bounded.
        status = CampaignDelivery.status
        rows = jobs.with_entities(CampaignDelivery.address, status)
        upcoming = rows.filter(status.in_(("Sending", "Queued", "Paused"))).order_by(
            db.case((status == "Sending", 0), (status == "Queued", 1), else_=2),
            CampaignDelivery.contact_id
        ).limit(5).all()
        processed = rows.filter(status.in_(("Sent", "Failed", "Cancelled"))).order_by(
            CampaignDelivery.contact_id.desc()
        ).limit(8).all()
        response = jsonify(counts=counts, recipients=[dict(email=email, status=state)
                                                     for email, state in upcoming + processed])
    else:
        response = current_app.make_response(render_template(
            "emails/progress.html", title="Delivery progress", active="campaigns", draft=draft,
            status_url=url_for(".progress", key=key, batch=batch, live=1)
        ))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@emails_bp.post("/<int:key>/send-list")
def campaign_send(key):
    if request.blueprint != "campaigns":
        abort(404)
    query = drafts().filter_by(id=key)
    if "confirmation" in request.form:
        query = query.with_for_update()
    draft = query.first_or_404()
    if draft.cancelled or pending(draft).filter_by(status="Paused").first():
        return jsonify(error="This campaign is paused or cancelled."), 409
    if request.form.get("revision", type=int) != draft.revision:
        return jsonify(error="Campaign changed. Reload the editor."), 409
    def list_ids(field):
        values = request.form.getlist(field)
        if not all(x.isascii() and x.isdigit() and len(x) <= 9 for x in values):
            return None
        return tuple(sorted(set(map(int, values))))

    selection = list_ids("segment")
    exclusions = list_ids("exclude_segment")
    if selection is None or exclusions is None:
        return jsonify(error="Invalid list selection."), 400
    scope = request.form.get("scope", "lists")
    if scope != ("lists" if selection else "workspace"):
        return jsonify(error="Choose at least one list or select the entire workspace."), 400
    ids = set(selection).union(exclusions)
    if ids and (0 in ids or available_lists().filter(Segment.id.in_(ids)).count() != len(ids)):
        return jsonify(error="One of the lists is unavailable in this workspace. Review your selection."), 400
    if request.form.get("pressure_plan", "auto") not in ("auto", "delay", "available", "spread"):
        abort(400)
    group_id = draft.send_group_id
    if "send_group" in request.form:
        raw = request.form["send_group"]
        group_id = request.form.get("send_group", type=int) if raw else None
        if raw and (not group_id or not groups().filter_by(id=group_id).first()):
            return jsonify(error="Choose a valid Send Group."), 400
    if group_id != draft.send_group_id and draft.send_group_id and CampaignDelivery.query.filter_by(
            campaign_id=draft.id).first():
        return jsonify(error="This campaign already belongs to a Send Group. Reload the editor."), 409
    scheduled_at = None
    if request.form.get("schedule"):
        from app.send_status import parse_time
        from app.queue_data import now
        scheduled_at = parse_time(request.form["schedule"])
        if scheduled_at <= now():
            return jsonify(error="Select a future time."), 400
    return send_list(draft, selection, request.form.get("confirmation"), group_id, scheduled_at, request.form.get("pressure_plan","auto"), exclusions=exclusions)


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
    mode = data.get("utm_mode", data["design"].get("utm_mode"))
    if mode in ("on", "off"):
        draft.design["utm_mode"] = mode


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
    draft = drafts().filter_by(id=key).with_for_update().first_or_404() if key else EmailDraft(
        workspace_id=workspace_key(), is_campaign=request.blueprint == "campaigns")
    try:
        payload = request.files.get("message")
        data = json.load(payload.stream) if payload else json.loads(request.form.get("message", ""))
        if not isinstance(data, dict):
            raise ValueError("Invalid email data.")
        if key and data.get("revision") != draft.revision:
            raise StaleDataError()
        if key and draft.is_campaign:
            if draft.cancelled or pending(draft).filter(CampaignDelivery.status != "Paused").first():
                return jsonify(error="Pause queued deliveries and wait for in-flight messages before editing."), 409
        populate(draft, data)
        update_files(draft)
        if key:
            draft.revision += 1
            if draft.is_campaign:
                pending(draft).filter_by(status="Paused").update({"revision": draft.revision})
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
                      send_group_id=original.send_group_id,
                      **{field: deepcopy(getattr(original, field)) for field in SETTINGS})
    copy.internal_name = original.internal_name[:173] + " (copy)"
    copy.attachments = [EmailAttachment(filename=a.filename, size=a.size, content=a.content) for a in original.attachments]
    db.session.add(copy)
    db.session.commit()
    return redirect(url_for(".editor", key=copy.id), 303)


@emails_bp.post("/<int:key>/delete")
def delete(key):
    draft = drafts().filter_by(id=key).with_for_update().first_or_404()
    if draft.is_campaign and (draft.cancelled or CampaignDelivery.query.filter_by(campaign_id=key).first()):
        abort(409)
    if request.form.get("revision", type=int) != draft.revision:
        abort(409)
    db.session.delete(draft)
    db.session.commit()
    flash("Draft deleted.", "success")
    return redirect(url_for(".library"), 303)
