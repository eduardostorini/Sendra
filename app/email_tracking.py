"""Contact-level engagement. A tracked message counts once per tab."""
from flask import abort, make_response, render_template, request
from sqlalchemy import and_, func, literal, select, union_all

from .extensions import db, workspace_key
from .modules.contacts.models import Contact
from .modules.deliverability.models import Outcome
from .modules.drip.models import DripMessage, Sequence
from .modules.emails.message import personalize, recipient_values, render_body
from .modules.emails.models import CampaignDelivery, EmailDraft
from .modules.segments.models import SegmentAttributes
from .settings import browser_time


def tracking_rows(contact_id, term):
    workspace = workspace_key()
    delivery = CampaignDelivery
    drip = DripMessage
    active = [Contact.workspace_id == workspace, Contact.deleted_at.is_(None)]
    if contact_id:
        active.append(Contact.id == contact_id)
    name = func.trim(func.coalesce(Contact.first_name, "") + " " + func.coalesce(Contact.last_name, ""))
    if term:
        active.append(db.or_(name.icontains(term, autoescape=True), Contact.email.icontains(term, autoescape=True)))
    person = [Contact.id.label("person"), name.label("name"), Contact.email.label("email")]
    bounced = Outcome.state.in_(("hard", "soft", "rejected"))
    campaign = (select(*person, EmailDraft.id.label("draft"), EmailDraft.internal_name.label("campaign"),
                       EmailDraft.subject.label("subject"), delivery.address.label("address"),
                       func.coalesce(delivery.finished_at, delivery.started_at, delivery.queued_at).label("stamp"),
                       delivery.opened.label("opens"), delivery.clicked.label("clicks"),
                       db.or_(delivery.bounced.is_(True), bounced).label("bounces"), Outcome.reason.label("reason"))
                .select_from(delivery).join(Contact, Contact.id == delivery.contact_id)
                .join(EmailDraft, EmailDraft.id == delivery.campaign_id)
                .outerjoin(Outcome, and_(Outcome.token == delivery.token, Outcome.workspace_id == workspace))
                .where(*active, EmailDraft.workspace_id == workspace, EmailDraft.is_campaign.is_(True)))
    sequence = (select(*person, literal(None, type_=db.Integer), Sequence.name, literal("Drip campaign"),
                       Contact.email, Outcome.created, drip.opened, drip.clicked, bounced, Outcome.reason)
                .select_from(drip).join(Contact, Contact.id == drip.contact_id)
                .join(Sequence, Sequence.id == drip.sequence_id)
                .outerjoin(Outcome, and_(Outcome.token == drip.token, Outcome.workspace_id == workspace))
                .where(*active))
    return union_all(campaign, sequence).subquery()


def email_tracking():
    tab = request.args.get("tab", "opens")
    if tab not in ("opens", "clicks", "bounces"):
        tab = "opens"
    contact_id = request.args.get("contact", "")
    person = None
    if contact_id:
        person = Contact.query.filter_by(id=contact_id, workspace_id=workspace_key(), deleted_at=None).first_or_404()
    term = request.args.get("q", "").strip()[:120]
    data = tracking_rows(contact_id, term)
    cols = data.c
    counters = db.session.execute(select(*(func.count().filter(col.is_(True))
                                          for col in (cols.opens, cols.clicks, cols.bounces)))).one()
    query = (select(data).where(cols[tab].is_(True))
             .order_by(cols.stamp.desc().nullslast(), cols.person, cols.campaign))
    page = max(1, request.args.get("page", 1, type=int))
    total = counters[("opens", "clicks", "bounces").index(tab)]
    page = min(page, max(1, (total+24)//25))
    rows = db.session.execute(query.limit(25).offset((page-1)*25)).all()
    return render_template("email_tracking.html", active="email-tracking", title="Email Tracking",
                           tab=tab, person=person, term=term, rows=rows, page=page, total=total,
                           counters=counters, local_time=browser_time)


def tracking_preview(contact_id, draft_id):
    person = Contact.query.filter_by(id=contact_id, workspace_id=workspace_key(), deleted_at=None).first_or_404()
    draft = EmailDraft.query.filter_by(id=draft_id, workspace_id=workspace_key(), is_campaign=True).first_or_404()
    delivery = CampaignDelivery.query.filter_by(contact_id=person.id, campaign_id=draft.id).first_or_404()
    if not (delivery.opened or delivery.clicked or delivery.bounced or delivery.status in ("Sent", "Failed")):
        abort(404)
    attributes = db.session.get(SegmentAttributes, person.id)
    values = recipient_values(person, attributes.attributes if attributes else {})
    if not draft.design or not {"theme", "blocks"} <= draft.design.keys():
        return "No preview available for this message."
    html = render_body(draft.design, draft.preheader, values)
    response = make_response(html)
    response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; sandbox"
    response.headers["Cache-Control"] = "private, no-store"
    return response
