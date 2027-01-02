"""Quarter-hour enrollment and durable, once-per-contact workflow execution."""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from celery import shared_task
from flask import current_app
from sqlalchemy import select

from app.extensions import db
from ..contacts.models import Contact, ContactActivity, ContactNote, GlobalSuppression, Tag, utcnow
from ..deals.models import Deal, Pipeline, Stage
from ..deals.routes import change_stage, event
from ..drip.models import DripSettings
from ..emails.message import message_file
from app.saturation import SaturationService
from ..deliverability import telemetry
from email import policy
from email.parser import BytesParser
from ..emails.models import EmailDraft
from ..forms.models import PublishedForm
from ..points.scoring import ADJUST, balance, number
from ..points.tasks import send_smtp
from ..segments.filters import matching_contacts
from ..segments.models import Membership, Segment, SegmentAttributes
from .routes import Automation, AutomationRun, property_rules


BRANCHES = {"filter", "condition", "member", "tagged", "score", "submitted", "visited", "clicked", "opened"}
FIELDS = {"first_name", "last_name", "company_name", "job_title", "country", "city", "state",
          "industry", "department", "phone", "lead_source", "lifecycle_status"}
SIZES = {
    "list": 1, "form": 1, "properties": 2, "filter": 2, "delay": 2, "date": 1, "end": 0, "condition": 3,
    "member": 1, "tagged": 1, "score": 1, "submitted": 3, "visited": 3, "clicked": 3, "opened": 3,
    "join": 1, "leave": 1, "addTag": 1, "removeTag": 1, "points": 1, "note": 1, "update": 2,
    "unsubscribe": 0, "create": 3, "move": 1, "send": 1, "notify": 2,
}


def resource(model, key, workspace):
    if not str(key).isdecimal() or not 0 < int(key) < 2**31:
        raise ValueError("Select a valid resource in this workspace.")
    query = model.query.filter(model.id == int(key))
    if model is Stage:
        query = query.join(Pipeline).filter(Pipeline.workspace_id == workspace)
    else:
        query = query.filter(model.workspace_id == workspace)
    item = query.first()
    if not item or (model is PublishedForm and not item.active) or (model is EmailDraft and not item.is_campaign):
        raise ValueError("Select an available resource in this workspace.")
    return item


def period(values):
    amount, unit = values[-2:]
    if unit not in ("Minutes", "Hours", "Days", "Weeks") or not amount.isdecimal() or not 1 <= int(amount) <= 10000:
        raise ValueError("Enter a valid wait duration.")
    return timedelta(**{unit.lower(): int(amount)})


def field_key(name):
    key = name.strip().lower().replace(" ", "_")
    if key not in FIELDS | {"email", "email_status", "subscription_status"}:
        raise ValueError("Unknown contact field: " + name[:60])
    return key


def filtered_contacts(values, workspace):
    rules = property_rules(values)
    # Use the dynamic list query directly, without creating or refreshing a list.
    return matching_contacts(Segment(workspace_id=workspace, match=values[0], rules=rules))


def validate_flow(graph, workspace):
    nodes = {node["id"]: node for node in graph["nodes"]}
    if nodes[1]["kind"] not in ("list", "form", "properties"):
        raise ValueError("Select a list, form or property trigger.")
    links = {(edge["from"], edge["port"]): edge["to"] for edge in graph["edges"]}
    reached = {1}
    for node in nodes.values():
        key, kind, values = node["id"], node["kind"], node["values"]
        if kind not in SIZES:
            raise ValueError(f"Block '{kind}' is available only in Test flow. Replace it before activation.")
        if len(values) != SIZES[kind] or not all(value.strip() for value in values):
            raise ValueError(f"Complete the settings for {kind}.")
        if kind in ("properties", "filter"):
            filtered_contacts(values, workspace)
        ports = {port for source, port in links if source == key}
        if kind in BRANCHES:
            if ports != {"Yes", "No"}:
                raise ValueError("Connect both decision paths.")
        elif ports - {"Next"} or (key == 1 and not ports) or (kind == "end" and ports):
            raise ValueError("Check the connections between blocks.")
        if kind in ("list", "join", "leave", "member"):
            segment = resource(Segment, values[0], workspace)
            if kind in ("join", "leave") and segment.dynamic:
                raise ValueError("Use a manual list for list changes.")
        if kind in ("form", "submitted"):
            resource(PublishedForm, values[0], workspace)
        if kind in ("tagged", "addTag", "removeTag"):
            resource(Tag, values[0], workspace)
        if kind in ("create", "move"):
            resource(Stage, values[1] if kind == "create" else values[0], workspace)
        if kind in ("send", "notify", "opened"):
            resource(EmailDraft, values[0], workspace)
        if kind in ("delay", "submitted", "visited", "opened", "clicked"):
            period(values)
        if kind == "date":
            datetime.fromisoformat(values[0])
        if kind == "update" and field_key(values[0]) not in FIELDS:
            raise ValueError("Choose an editable contact profile field.")
        if kind == "condition":
            field_key(values[0])
            if values[1] not in ("Equals", "Contains", "Greater than", "Less than"):
                raise ValueError("Select a comparison operator.")
        if kind in ("points", "score", "create"):
            try:
                amount = Decimal(values[-1])
                if not amount.is_finite() or abs(amount) >= 10**14 or (kind == "create" and
                        (amount < 0 or amount.as_tuple().exponent < -2 or len(values[0]) > 180)):
                    raise ValueError("Check the amount.")
            except InvalidOperation:
                raise ValueError("Enter a valid number.") from None
    pending = [1]
    while pending:
        source = pending.pop()
        for port in ("Next", "Yes", "No"):
            target = links.get((source, port))
            if target is not None and target not in reached:
                reached.add(target)
                pending.append(target)
    if len(reached) != len(nodes):
        raise ValueError("Connect every block before activation.")


def candidates(flow, start):
    if start["kind"] == "properties":
        return filtered_contacts(start["values"], flow.workspace_id)
    source = start["values"][0]
    query = select(Contact.id).where(Contact.workspace_id == flow.workspace_id, Contact.deleted_at.is_(None))
    if start["kind"] == "list":
        segment = resource(Segment, source, flow.workspace_id)
        if segment.status != "Ready":
            return None
        return query.join(Membership, Membership.contact_id == Contact.id).where(Membership.segment_id == int(source))
    resource(PublishedForm, source, flow.workspace_id)
    return query.where(select(ContactActivity.id).where(
        ContactActivity.contact_id == Contact.id, ContactActivity.type == "form_submitted",
        ContactActivity.created_at >= flow.activated_at,
        ContactActivity.metadata_json["form_id"].as_integer() == int(source)
    ).exists())


def decision(kind, values, contact, attributes, now):
    if kind == "filter":
        query = filtered_contacts(values, contact.workspace_id)
        return db.session.scalar(query.where(Contact.id == contact.id)) is not None
    value = values[0]
    if kind == "member":
        return db.session.get(Membership, (int(value), contact.id)) is not None
    if kind == "tagged":
        return any(tag.id == int(value) for tag in contact.tags)
    if kind == "score":
        return balance(attributes) >= Decimal(value)
    if kind == "condition":
        actual = str(getattr(contact, field_key(value)) or "").casefold()
        expected = values[2].casefold()
        if values[1] == "Equals":
            return actual == expected
        if values[1] == "Contains":
            return expected in actual
        try:
            return Decimal(actual) > Decimal(expected) if values[1] == "Greater than" else Decimal(actual) < Decimal(expected)
        except InvalidOperation:
            return False
    event_types = {"submitted": ("form_submitted",), "visited": ("page_visited",),
                   "clicked": ("email_clicked",), "opened": ("email_opened", "email_read")}[kind]
    details = ContactActivity.metadata_json
    match = details["url"].as_string() == value
    if kind == "submitted":
        match = details["form_id"].as_integer() == int(value)
    elif kind == "opened":
        match = details["email"].as_string() == resource(EmailDraft, value, contact.workspace_id).internal_name
    return db.session.scalar(select(ContactActivity.id).where(
        ContactActivity.contact_id == contact.id, ContactActivity.type.in_(event_types),
        ContactActivity.created_at >= now - period(values), match).limit(1)) is not None


def action(kind, values, contact, attributes):
    workspace = contact.workspace_id
    if kind in ("join", "leave"):
        segment = resource(Segment, values[0], workspace)
        if segment.dynamic:
            raise ValueError("Cannot modify dynamic lists.")
        member = db.session.get(Membership, (segment.id, contact.id))
        if kind == "join" and not member:
            db.session.add(Membership(segment_id=segment.id, contact_id=contact.id))
        elif kind == "leave" and member:
            db.session.delete(member)
    elif kind in ("addTag", "removeTag"):
        tag = resource(Tag, values[0], workspace)
        if kind == "addTag" and tag not in contact.tags:
            contact.tags.append(tag)
        elif kind == "removeTag" and tag in contact.tags:
            contact.tags.remove(tag)
    elif kind == "note":
        db.session.add(ContactNote(contact_id=contact.id, body=values[0]))
    elif kind == "points":
        total = balance(attributes) + Decimal(values[0])
        db.session.add(ContactActivity(contact_id=contact.id, type=ADJUST, source="Automations",
            description="Contact points adjusted", metadata_json={"total": number(total)}))
    elif kind == "update":
        setattr(contact, field_key(values[0]), values[1])
    elif kind == "unsubscribe":
        if contact.subscription_status not in ("Blocked", "Blacklisted"):
            contact.subscription_status = "Manually Unsubscribed"
    elif kind == "create":
        stage = resource(Stage, values[1], workspace)
        deal = Deal(name=values[0], stage=stage, amount=Decimal(values[2]), contacts=[contact])
        db.session.add(deal)
        db.session.flush()
        event(deal, "created", f"Created by automation in {stage.name}")
    elif kind == "move":
        stage = resource(Stage, values[0], workspace)
        deals = Deal.query.join(Stage).filter(Stage.pipeline_id == stage.pipeline_id,
                                              Deal.contacts.any(Contact.id == contact.id)).all()
        if len(deals) != 1:
            raise ValueError("Expected one deal in this pipeline.")
        change_stage(deals[0], stage)
    else:
        raise ValueError("Unsupported block.")


def advance(flow, run, contact, nodes, links, now):
    while run.node_id is not None:
        node = nodes[run.node_id]
        kind, values = node["kind"], node["values"]
        port = "Next"
        if kind == "end":
            break
        if kind in ("delay", "date"):
            if kind == "delay":
                due = now + period(values)
            else:
                zone = ZoneInfo(DripSettings.timezone_name())
                due = datetime.fromisoformat(values[0]).replace(tzinfo=zone).astimezone(timezone.utc)
            target = links.get((run.node_id, port))
            if due > now and target is not None:
                run.node_id, run.due_at = target, due
                return
        elif kind in BRANCHES or kind in ("points", "send", "notify"):
            row = db.session.get(SegmentAttributes, contact.id)
            attrs = row.attributes if row else {}
            if kind in BRANCHES:
                port = "Yes" if decision(kind, values, contact, attrs, now) else "No"
            elif kind == "points":
                action(kind, values, contact, attrs)
            else:
                draft = resource(EmailDraft, values[0], flow.workspace_id)
                if kind == "send" and (not contact.email or GlobalSuppression.matches(contact.email) or
                        contact.subscription_status in ("Unsubscribed", "Manually Unsubscribed")):
                    run.status = "Skipped"
                    return
                if kind=="send" and telemetry.paused(flow.workspace_id):
                    run.due_at = now + timedelta(minutes=15)
                    return
                raw = message_file(draft, contact, attrs, user_address=values[1] if kind == "notify" else None,
                                   automation=flow if kind == "send" else None)
                # Persist before SMTP so a redelivery cannot resend an uncertain delivery.
                run.status = "Sending"
                if kind=="send":
                    token = uuid.uuid4().hex
                    pressure = SaturationService(flow.workspace_id).reserve(contact,
                        f"automation:{flow.id}:{contact.id}:{run.node_id}", campaign=f"automation:{flow.id}",
                        seller=draft.from_address, message_id=token, kind="followup")
                    if not pressure.allowed:
                        run.status = "Waiting" if pressure.action=="delay" else "Skipped"
                        run.due_at = pressure.due or now
                        return
                    message = BytesParser(policy=policy.default).parsebytes(raw)
                    domain = draft.from_address.rsplit("@",1)[-1]
                    message_id = f"<sendra-{token}@{domain}>"
                    if "Message-ID" in message:
                        message.replace_header("Message-ID",message_id)
                    else:
                        message["Message-ID"] = message_id
                    raw = message.as_bytes(policy=policy.SMTP)
                    telemetry.begin(flow.workspace_id, token, draft.from_address, contact.email, None, flow.name)
                db.session.commit()
                if kind=="send":
                    try:
                        send_smtp(raw)
                    except Exception as error:
                        db.session.rollback()
                        SaturationService.complete(pressure.token, False)
                        telemetry.finish(token,error)
                        raise
                    SaturationService.complete(pressure.token, True)
                    telemetry.finish(token)
                else:
                    send_smtp(raw)
                run.status = "Waiting"
                if kind == "send":
                    db.session.add(ContactActivity(contact_id=contact.id, type="email_sent", source="Automations",
                        description=f"Email sent: {draft.internal_name}", metadata_json={"email": draft.internal_name}))
        else:
            action(kind, values, contact, {})
        db.session.flush()
        target = links.get((run.node_id, port))
        if target is None:
            break
        run.node_id = target
    run.status = "Done"


@shared_task(ignore_result=True)
def check_automations():
    ids = db.session.scalars(select(Automation.id).where(Automation.enabled.is_(True))).all()
    for key in ids:
        run_automation.delay(key)


@shared_task(ignore_result=True)
def run_automation(key):
    now = utcnow()
    flow = Automation.query.filter_by(id=key, enabled=True).with_for_update().first()
    if not flow:
        return
    revision = flow.revision
    nodes = {node["id"]: node for node in flow.graph["nodes"]}
    links = {(edge["from"], edge["port"]): edge["to"] for edge in flow.graph["edges"]}
    try:
        query = candidates(flow, nodes[1])
    except ValueError:
        flow.enabled = False
        db.session.commit()
        current_app.logger.warning("Paused automation %s because the trigger is unavailable", key)
        return
    if query is not None:
        new = query.where(~select(AutomationRun.contact_id).where(
            AutomationRun.automation_id == key, AutomationRun.contact_id == Contact.id).exists())
        db.session.execute(db.insert(AutomationRun).from_select(
            ["automation_id", "contact_id", "node_id", "status", "due_at"],
            select(db.literal(key), new.subquery().c.id, db.literal(links[1, "Next"]),
                   db.literal("Waiting"), db.literal(now))))
    db.session.execute(db.update(Automation).where(Automation.id == key).values(checked_at=now))
    db.session.commit()
    while True:
        contacts = db.session.scalars(select(AutomationRun.contact_id).where(
            AutomationRun.automation_id == key, AutomationRun.status == "Waiting",
            AutomationRun.due_at <= now).order_by(AutomationRun.due_at).limit(200)).all()
        if not contacts:
            return
        for contact_id in contacts:
            try:
                flow = Automation.query.filter_by(id=key, enabled=True, revision=revision).with_for_update(read=True).first()
                if not flow:
                    return
                run = AutomationRun.query.filter_by(automation_id=key, contact_id=contact_id,
                    status="Waiting").filter(AutomationRun.due_at <= now).with_for_update().first()
                if not run:
                    db.session.rollback()
                    continue
                contact = Contact.query.filter_by(id=contact_id, workspace_id=flow.workspace_id,
                    deleted_at=None).first()
                if contact:
                    advance(flow, run, contact, nodes, links, utcnow())
                else:
                    run.status = "Skipped"
                db.session.commit()
            except Exception:
                db.session.rollback()
                current_app.logger.exception("Automation %s failed for contact %s", key, contact_id)
                AutomationRun.query.filter_by(automation_id=key, contact_id=contact_id).update({"status": "Failed"})
                db.session.commit()
