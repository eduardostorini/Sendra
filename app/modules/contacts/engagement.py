"""Contact engagement badges and exact membership filters."""
from sqlalchemy import literal, select, union_all
from app.extensions import db
from .models import Contact, ContactActivity


def sources():
    from ..emails.models import CampaignDelivery as C
    from ..drip.models import Enrollment as D
    A = ContactActivity
    return {
        "Contacted": [(A, A.type == "email_sent"), (C, C.status == "Sent"),
                      (D, D.step > 0)],
        "Campaign completed": [(C, C.status == "Sent")],
        "Drip Campaign Completed": [(D, D.status == "Completed")],
        "In Campaign": [(C, C.status.in_(("Queued", "Sending"))),
                        (D, D.status.in_(("Pending", "Sending", "Paused")))],
        "Replied": [(A, A.type == "email_reply"), (C, C.replied.is_(True)),
                    (D, D.status == "Replied")],
        "Bounce": [(C, C.bounced.is_(True)), (Contact, Contact.email_status == "Bounced")],
        "Auto-Replied": [(A, A.type == "email_auto_reply")],
    }


def tag_rows(label=None, ids=None):
    for name, rules in sources().items():
        if label and name != label:
            continue
        for model, test in rules:
            key = Contact.id if model is Contact else model.contact_id
            query = select(key, literal(name)) if ids is not None else select(key)
            if ids is not None:
                query = query.where(key.in_(ids))
            yield query.where(test).correlate(None)


def filter_tag(query, label):
    if label == "No Tags":
        return query.filter(~Contact.id.in_(union_all(*tag_rows())))
    if label not in sources():
        return query.filter(False)
    return query.filter(Contact.id.in_(union_all(*tag_rows(label))))


def attach_tags(contacts):
    matches = {c.id: set() for c in contacts}
    if matches:
        for key, label in db.session.execute(union_all(*tag_rows(ids=list(matches)))):
            matches[key].add(label)
        order = list(sources())
        for c in contacts:
            c.engagement_tags = [name for name in order if name in matches[c.id]] or ["No Tags"]


def record_auto_reply(contact_id):
    if not ContactActivity.query.filter_by(contact_id=contact_id, type="email_auto_reply").first():
        db.session.add(ContactActivity(contact_id=contact_id, type="email_auto_reply",
                                      source="Sendra", description="Automatic reply received"))
