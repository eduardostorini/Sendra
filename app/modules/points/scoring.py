"""Apply scored CRM activities in the same transaction as the contact change."""

from decimal import Decimal, InvalidOperation

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from ..contacts.models import Contact, ContactActivity, Tag
from ..segments.models import Membership, Segment, SegmentAttributes
from .models import PointEntry, PointRule, PointRun, PointTrigger

# Unconfigured actions have usable defaults even in a newly created workspace.
ACTIONS = {
    "asset_downloaded": ("Asset actions", "Downloads an asset", 15),
    "email_sent": ("Email actions", "Is sent an email", 1),
    "email_read": ("Email actions", "Opens an email", 5),
    "email_clicked": ("Email actions", "Clicks an email link", 10),
    "unsubscribed": ("Email actions", "Unsubscribes from email", -25),
    "form_submitted": ("Form actions", "Submits a form", 25),
    "page_visited": ("Website actions", "Visits a page", 1),
}
ALIASES = {
    "email_opened": "email_read",
    "asset_download": "asset_downloaded",
    "form_submit": "form_submitted",
    "email_unsubscribed": "unsubscribed",
}
TRIGGERS = {
    "lead.changelists": ("Contact triggers", "Modify contact’s segments"),
    "lead.changetags": ("Contact triggers", "Modify contact’s tags"),
    "campaign.changecampaign": ("Campaign triggers", "Modify contact’s campaigns"),
    "plugin.leadpush": ("Addon triggers", "Push contact to integration"),
    "email.send": ("Email triggers", "Send an email"),
    "email.send_to_user": ("Email triggers", "Send an email to user"),
}
EXTERNAL = {"plugin.leadpush", "email.send", "email.send_to_user"}
ADJUST = "points_adjusted"


def rule_values(session):
    rules = {row.kind: row for row in session.scalars(select(PointRule))}
    return {
        key: (rules[key].points, rules[key].enabled) if key in rules else (item[2], True)
        for key, item in ACTIONS.items()
    }


def balance(attributes):
    value = (attributes or {}).get("points")
    try:
        amount = Decimal(str(value or 0))
        if amount.is_finite() and abs(amount) <= 10**20:
            return amount
    except InvalidOperation:
        pass
    return Decimal(0)


def number(value):
    return format(Decimal(value).normalize(), "f") if value else "0"


def apply_action(session, trigger, contact, attributes):
    add = trigger.operation == "add"
    target = trigger.target
    if trigger.action == "lead.changelists":
        group = session.get(Segment, int(target))
        if not group or group.workspace_id != contact.workspace_id or group.dynamic:
            raise ValueError("Manual segment unavailable.")
        # A single event can cross several thresholds targeting the same list.
        # Make each change visible to subsequent actions in the current flush.
        members = Membership.__table__
        matches = (members.c.segment_id == group.id, members.c.contact_id == contact.id)
        if add:
            if session.scalar(select(members.c.segment_id).where(*matches)) is None:
                session.execute(members.insert().values(segment_id=group.id, contact_id=contact.id))
        else:
            session.execute(members.delete().where(*matches))
        target = group.name
    elif trigger.action == "lead.changetags":
        tag = session.get(Tag, int(target))
        if not tag or tag.workspace_id != contact.workspace_id:
            raise ValueError("Tag unavailable.")
        if add and tag not in contact.tags:
            contact.tags.append(tag)
        elif not add and tag in contact.tags:
            contact.tags.remove(tag)
        target = tag.name
    elif trigger.action == "campaign.changecampaign":
        names = [part.strip() for part in str(attributes.get("campaign") or "").split(",") if part.strip()]
        names = [name for name in names if name.casefold() != target.casefold()]
        if add:
            names.append(target)
        attributes["campaign"] = ", ".join(names)
    else:
        raise ValueError("Unknown trigger action.")
    return f"{TRIGGERS[trigger.action][1]} · {trigger.operation} · {target}"


def fire(session, contact, attributes, trigger):
    run = PointRun(
        trigger_id=trigger.id,
        contact_id=contact.id,
        name=trigger.name,
        action=trigger.action,
        target=trigger.target,
        recipient=trigger.recipient,
    )
    if trigger.action in EXTERNAL:
        from .tasks import configured

        run.status = "Queued" if configured(trigger.action) else "Needs setup"
        if run.status == "Queued":
            session.info.setdefault("point_jobs", []).append(run)
        else:
            run.detail = (
                "Configure the integration endpoint."
                if trigger.action == "plugin.leadpush"
                else "Configure SMTP."
            )
    else:
        try:
            run.detail = apply_action(session, trigger, contact, attributes)
            run.status = "Applied"
        except ValueError as error:
            run.status, run.detail = "Failed", str(error)
    session.add(run)
    session.add(
        ContactActivity(
            contact_id=contact.id,
            type="point_trigger",
            source="Points",
            description=f"{trigger.name}: {run.status}. {run.detail}"[:500],
        )
    )


def score(session, events):
    rules = rule_values(session)
    ids = sorted({item.contact_id for item in events})
    # Serialize score changes for a contact, including repeated deliveries by providers.
    contacts = {
        c.id: c
        for c in session.scalars(
            select(Contact)
            .where(Contact.id.in_(ids), Contact.workspace_id == "default", Contact.deleted_at.is_(None))
            .order_by(Contact.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    }
    info = {
        item.contact_id: item
        for item in session.scalars(
            select(SegmentAttributes)
            .where(SegmentAttributes.contact_id.in_(ids))
            .execution_options(populate_existing=True)
        )
    }
    triggers = session.scalars(
        select(PointTrigger)
        .where(PointTrigger.enabled.is_(True), PointTrigger.action.in_(TRIGGERS))
        .order_by(PointTrigger.threshold, PointTrigger.id)
    ).all()
    fired = (
        set(
            session.execute(
                select(PointRun.trigger_id, PointRun.contact_id).where(PointRun.contact_id.in_(ids))
            ).all()
        )
        if triggers
        else set()
    )
    for activity in events:
        contact = contacts.get(activity.contact_id)
        if not contact:
            continue
        kind = ALIASES.get(activity.type, activity.type)
        details = activity.metadata_json or {}
        row = info.get(contact.id)
        attributes = dict(row.attributes) if row else {}
        old = balance(attributes)
        if kind == ADJUST:
            delta = Decimal(details["total"]) - old
        else:
            points, enabled = rules[kind]
            delta = points if enabled else 0
        total = old + delta
        event_key = details.get("event_id")
        session.add(
            PointEntry(
                activity_id=activity.id,
                kind=kind,
                contact_id=contact.id,
                delta=delta,
                total=total,
                event_key=event_key,
            )
        )
        activity.metadata_json = {**details, "points": number(delta), "balance": number(total)}
        if not delta:
            continue
        if not row:
            row = info[contact.id] = SegmentAttributes(contact_id=contact.id)
            session.add(row)
        attributes["points"] = number(total)
        for trigger in triggers:
            pair = trigger.id, contact.id
            if old < trigger.threshold <= total and pair not in fired:
                fire(session, contact, attributes, trigger)
                fired.add(pair)
        row.attributes = attributes


@event.listens_for(Session, "after_flush")
def collect_activities(session, context):
    events = [
        obj
        for obj in session.new
        if isinstance(obj, ContactActivity)
        and (obj.type in ACTIONS or obj.type in ALIASES or obj.type == ADJUST)
    ]
    if events:
        session.info["score_events"] = events


@event.listens_for(Session, "after_flush_postexec")
def score_activities(session, context):
    events = session.info.pop("score_events", [])
    if events:
        score(session, events)


@event.listens_for(Session, "after_commit")
def dispatch_jobs(session):
    if session.in_nested_transaction():
        return
    for job in session.info.pop("point_jobs", []):
        from .tasks import dispatch

        dispatch(job.id)


@event.listens_for(Session, "after_soft_rollback")
def clear_jobs(session, previous):
    session.info.pop("score_events", None)
    session.info.pop("point_jobs", None)
