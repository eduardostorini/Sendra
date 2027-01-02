from datetime import datetime, timedelta, timezone
from sqlalchemy import func, or_
from app.extensions import db, workspace_key
from app.modules.segments.models import Membership, Segment, SegmentAttributes
from sqlalchemy.orm import with_expression
from app.modules.tables import apply_filters, day_value, ordering
from .models import Contact, ContactActivity, GlobalSuppression, Tag
from .role_emails import role_column
from .validators import normalize_email
from .email_validation import last_check
from .custom_fields import save_attributes


LIFECYCLE_STATUSES = ['Subscriber','Lead','Marketing Qualified Lead','Sales Qualified Lead','Opportunity','Customer','Inactive']
ALLOWED_FIELDS = {c.name for c in Contact.__table__.columns} - {"id", "workspace_id", "created_at", "updated_at", "deleted_at"}


def score_column():
    stored = db.select(SegmentAttributes.attributes["points"].as_string()).where(
        SegmentAttributes.contact_id == Contact.id).correlate(Contact).scalar_subquery()
    return func.coalesce(db.cast(stored, db.Numeric), 0)


def contact_columns():
    name = func.trim(Contact.first_name + " " + func.coalesce(Contact.last_name, ""))
    location = func.coalesce(Contact.city, "") + db.case(
        (db.and_(Contact.city != "", Contact.country != ""), ", "), else_=""
    ) + func.coalesce(Contact.country, "")
    return {
        "role_based_email": db.case({True: "Yes", False: "No"}, value=role_column(workspace_key())),
        "first_name": name, "email": Contact.email, "company_name": Contact.company_name,
        "job_title": Contact.job_title, "location": location, "city": Contact.city,
        "country": Contact.country, "lifecycle_status": Contact.lifecycle_status,
        "points": score_column(), "email_status": Contact.email_status,
        "subscription_status": Contact.subscription_status, "created_at": day_value(Contact.created_at),
    }


def contact_base(args, include_deleted=False, segment=None):
    q = Contact.query.filter(Contact.workspace_id == workspace_key())
    if segment is not None:
        q = q.join(Membership, Membership.contact_id == Contact.id).filter(
            Membership.segment_id == segment.id, Contact.workspace_id == segment.workspace_id,
            Contact.deleted_at.is_(None)
        )
    elif args.get("segment_id"):
        segment_id = args.get("segment_id", type=int)
        members = db.select(Membership.contact_id).join(Segment).where(
            Segment.workspace_id == workspace_key(), Segment.id == segment_id
        )
        q = q.filter(Contact.id.in_(members))
    tab = args.get("tab", "all") if segment is None else "all"
    if tab == "trash": q = q.filter(Contact.deleted_at.is_not(None))
    elif not include_deleted: q = q.filter(Contact.deleted_at.is_(None))
    if tab == "favorites": q = q.filter(Contact.favorite.is_(True))
    if tab == "unsubscribed": q = q.filter(Contact.subscription_status == "Unsubscribed")
    if tab == "recent": q = q.filter(Contact.created_at >= datetime.now(timezone.utc) - timedelta(days=30))
    if args.get("tag"):
        from .engagement import filter_tag
        q = filter_tag(q, args["tag"])
    term = args.get("q", "").strip()
    if term:
        like = f"%{term}%"
        q = q.filter(or_(Contact.first_name.ilike(like), Contact.last_name.ilike(like), Contact.email.ilike(like), Contact.phone.ilike(like), Contact.company_name.ilike(like), Contact.job_title.ilike(like), Contact.company_domain.ilike(like), Contact.website.ilike(like), Contact.city.ilike(like), Contact.country.ilike(like)))
    return q


def contact_page(args, segment=None):
    size = max(1, min(args.get("per_page", 25, type=int), 500))
    page = max(args.get("page", 1, type=int), 1)
    from .engagement import attach_tags
    result = contact_query(args, segment=segment).options(with_expression(Contact.point_total, score_column())).paginate(page=page, per_page=size, error_out=False)
    attach_tags(result.items)
    return result


def contact_query(args, include_deleted=False, segment=None):
    columns = contact_columns()
    query = apply_filters(contact_base(args, include_deleted, segment), columns, args)
    columns["created_at"] = Contact.created_at
    return query.order_by(ordering(args, columns, "created_at"), Contact.id)


def metrics():
    base = Contact.query.filter(Contact.deleted_at.is_(None))
    since = datetime.now(timezone.utc) - timedelta(days=30)
    return {"total": base.count(), "new": base.filter(Contact.created_at >= since).count(), "qualified": base.filter(Contact.lifecycle_status.in_(["Marketing Qualified Lead", "Sales Qualified Lead"])).count(), "customers": base.filter(Contact.lifecycle_status == "Customer").count()}


def save_contact(data, contact=None, source="Manual", *, commit=True):
    if data.get("lifecycle_status") and data["lifecycle_status"] not in LIFECYCLE_STATUSES:
        raise ValueError("Choose a valid lifecycle status.")
    raw = data.get("email", contact.email if contact else None)
    email = normalize_email(raw) if (raw or "").strip() else None
    if not email:
        fields = ("first_name", "last_name", "phone", "mobile_phone", "company_name", "website")
        if source not in ("Manual", "MapLeads", "Deals") or not any(
            (data.get(k, getattr(contact, k, None)) or "").strip() for k in fields
        ):
            raise ValueError("Enter a name, company, phone, website or email address.")
    duplicate = Contact.query.filter(func.lower(Contact.email) == email, Contact.deleted_at.is_(None))
    if contact: duplicate = duplicate.filter(Contact.id != contact.id)
    if email and duplicate.first(): raise ValueError("A contact with this email already exists.")
    is_new = contact is None
    contact = contact or Contact()
    data = dict(data)
    # Suppression takes precedence over the form's default Subscriber stage.
    if not email:
        data["email_status"] = "Unverified"
    suppressed = bool(email and (GlobalSuppression.matches(email) or data.get("email_status") == "Bounced"))
    if suppressed:
        protected = {"Blocked", "Unsubscribed", "Manually Unsubscribed"}
        if contact.subscription_status in protected:
            data["subscription_status"] = contact.subscription_status
        elif data.get("subscription_status") not in protected:
            data["subscription_status"] = "Blacklisted"
        if (data.get("lifecycle_status") or contact.lifecycle_status or "Subscriber") == "Subscriber":
            data["lifecycle_status"] = "Blacklisted"
    elif email:
        if (data.get("subscription_status") or contact.subscription_status) == "Blacklisted":
            data["subscription_status"] = "Unknown"
        if (data.get("lifecycle_status") or contact.lifecycle_status) == "Blacklisted":
            data["lifecycle_status"] = "Lead"
    subscription = data.get("subscription_status") or contact.subscription_status
    if subscription in {"Unsubscribed", "Manually Unsubscribed"}:
        data["lifecycle_status"] = "Inactive"
    changes = []
    for field in ALLOWED_FIELDS:
        if field in data:
            value = data[field]
            if field in {"favorite"}: value = str(value).lower() in {"1", "true", "on", "yes"}
            if field == "email": value = email
            if field in {"email_status", "lifecycle_status", "subscription_status"} and not value:
                continue
            if field == "first_name":
                value = (value or "").strip()
            old = getattr(contact, field, None)
            if old != value: changes.append(field)
            setattr(contact, field, value if field == "first_name" else value or None)
    if not is_new and "subscription_status" in changes and contact.subscription_status == "Unsubscribed":
        db.session.add(ContactActivity(contact_id=contact.id, type="unsubscribed", description="Unsubscribed from email"))
    if not is_new and ("email" in changes or "email_status" in changes):
        event = last_check(contact.id)
        if event:
            event.metadata_json = {"state": "Superseded"}
        if "email" in changes:
            contact.email_status = "Unverified"
    if is_new: db.session.add(contact)
    db.session.flush()
    changes.extend(save_attributes(contact, data))
    db.session.add(ContactActivity(contact_id=contact.id, type="created" if is_new else "updated", description="Contact created" if is_new else f"Contact updated ({', '.join(changes[:5])})", source=source, metadata_json={"fields": changes}))
    if email and contact.email_status == "Bounced":
        GlobalSuppression.add_email(contact.email, "Contact marked as bounced")
    if commit:
        db.session.commit()
    return contact


def soft_delete(contact):
    contact.deleted_at = datetime.now(timezone.utc); db.session.add(ContactActivity(contact_id=contact.id, type="deleted", description="Contact moved to trash"))
    db.session.commit()

