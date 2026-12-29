"""Translate a validated list of segment conditions into one SQL query."""

import json
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import Numeric, String, and_, cast, exists, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.extensions import db, workspace_key
from app.modules.companies.routes import company_members
from app.modules.contacts.company_sync import workspace_domains
from app.modules.contacts.models import Contact, ContactActivity, Tag
from app.modules.contacts.role_emails import role_column
from .models import Membership, Segment, SegmentAttributes

CONTACT = {
    "first_name": "First Name", "last_name": "Last Name", "email": "Email",
    "role_based_email": "Role-Based Emails",
    "non_free_email": "Não Email Gratuitos",
    "email_domain": "Email Domain", "email_status": "Email Status", "phone": "Phone",
    "mobile_phone": "Mobile", "address": "Address Line 1", "city": "City", "country": "Country",
    "state": "State", "postal_code": "Zip Code", "linkedin": "LinkedIn", "instagram": "Instagram",
    "facebook": "Facebook", "twitter": "Twitter", "company_name": "Primary company",
    "job_title": "Position", "lifecycle_status": "Stage", "lead_source": "Lead Source",
    "created_at": "Date Added", "updated_at": "Modified Date", "timezone": "Preferred Timezone",
    "subscription_status": "Subscription Status", "tags": "Tags", "segment": "Segment Membership",
    "bounced": "Bounced - Email", "unsubscribed": "Unsubscribed - Email",
}
COMPANY = {"company_name": "Company Name", "company_domain": "Domain",
           "industry": "Industry", "website": "Website"}
EXTRA = {
    "address_2": "Address Line 2", "attribution": "Attribution", "attribution_date": "Attribution Date",
    "sms_bounced": "Bounced - SMS", "campaign": "Campaign Membership", "identified": "Date Identified",
    "last_active": "Date Last Active", "device_brand": "Device Brand", "device_model": "Device Model",
    "device_os": "Device OS", "device_type": "Device Type", "fax": "Fax", "foursquare": "Foursquare",
    "owner": "Owner", "points": "Points (+/-)", "locale": "Preferred Locale", "skype": "Skype",
    "categories": "Subscribed Categories", "title": "Title", "sms_unsubscribed": "Unsubscribed - SMS",
    "manual_email": "Unsubscribed Manual - Email", "manual_sms": "Unsubscribed Manual - SMS",
    "utm_campaign": "UTM Campaign", "utm_content": "UTM Content", "utm_medium": "UTM Medium",
    "utm_source": "UTM Source", "utm_term": "UTM Term",
}
BUSINESS = {
    "company_address": "Address 1", "company_address_2": "Address 2", "annual_revenue": "Annual Revenue",
    "company_city": "City", "company_email": "Company Email", "company_country": "Country",
    "company_description": "Description", "company_fax": "Fax", "employee_count": "Number of Employees",
    "company_phone": "Phone", "company_state": "State", "company_zip": "Zip Code",
}
IMPORT_FIELDS = EXTRA | BUSINESS
EVENTS = {
    "click": ("Clicked any link from any channel", ["link_clicked", "email_clicked", "sms_clicked"]),
    "email_clicked": ("Clicked any link from any email", ["email_clicked"]),
    "sms_clicked": ("Clicked any link from any text message", ["sms_clicked"]),
    "push_sent": ("Has been sent any push notification", ["push_sent"]),
    "asset_download": ("Downloaded a specific asset", ["asset_downloaded"]),
    "email_read": ("Read a specific email", ["email_read"]),
    "email_sent": ("Was sent a specific email", ["email_sent"]),
    "visit": ("Visited X URL", ["page_visited"]),
    "landing": ("Visited a specific landing page", ["landing_page_visited"]),
    "referrer": ("Visited any URL from X referrer", ["page_visited"]),
    "source": ("Visited any URL from X source", ["page_visited"]),
    "source_id": ("Visited any URL from X source ID", ["page_visited"]),
    "page_title": ("Visited any URL with X page title", ["page_visited"]),
    "sessions": ("Browsing session count", ["session_started"]),
    "reads": ("Email read count", ["email_read"]),
    "visits": ("Page visit count", ["page_visited"]),
}
EVENT_KEYS = {"asset_download": "asset", "email_read": "email", "email_sent": "email",
              "visit": "url", "landing": "url", "page_title": "title"}
DATES = {"created_at", "updated_at", "last_active", "identified", "attribution_date"}
NUMBERS = {"points", "annual_revenue", "employee_count", "sessions", "reads", "visits"}
FLAGS = {"role_based_email", "non_free_email", "bounced", "unsubscribed", "sms_bounced", "sms_unsubscribed", "manual_email",
         "manual_sms", "click", "email_clicked", "sms_clicked", "push_sent"}
BEHAVIOR = {key: label for key, (label, _) in EVENTS.items()}
for key in ("email_clicked", "sms_clicked", "email_read", "email_sent", "visit"):
    BEHAVIOR[key + "_date"] = EVENTS[key][0].replace("specific", "any").replace("X URL", "any URL") + " (date)"
    DATES.add(key + "_date")

GROUPS = {"Contact": CONTACT | EXTRA, "Primary company": COMPANY | BUSINESS,
          "Contact behavior and actions": BEHAVIOR}
LABELS = CONTACT | EXTRA | COMPANY | BUSINESS | BEHAVIOR
OPERATORS = {
    "text": ["equals", "does not equal", "contains", "does not contain", "starts with", "ends with", "is empty", "is not empty"],
    "number": ["equals", "does not equal", "greater than", "less than"],
    "date": ["equals", "before", "after", "is empty", "is not empty"],
    "flag": ["is true", "is false"],
    "segment": ["is in", "is not in"],
}


def kind(key):
    if key in DATES:
        return "date"
    if key in NUMBERS:
        return "number"
    if key in FLAGS:
        return "flag"
    return "segment" if key == "segment" else "text"


def attribute_value(key, value):
    if key in NUMBERS:
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise ValueError("Invalid number.") from None
        if not number.is_finite() or abs(number) > 10**18:
            raise ValueError("Invalid number.")
        return str(number)
    if key in DATES:
        return date.fromisoformat(value[:10]).isoformat()
    if key in FLAGS:
        if value.lower() not in {"yes", "true", "1", "no", "false", "0"}:
            raise ValueError("Invalid boolean.")
        return "true" if value.lower() in {"yes", "true", "1"} else "false"
    return value


def validate_rules(rules, workspace_id=None):
    if len(rules) > 20:
        raise ValueError("Use up to 20 filters.")
    for rule in rules:
        key, op, value = rule["field"], rule["operator"], rule["value"]
        if key not in LABELS or op not in OPERATORS[kind(key)] or len(value) > 500:
            raise ValueError("Choose a valid filter and operator.")
        if op in ("is empty", "is not empty", "is true", "is false"):
            rule["value"] = ""
            continue
        if not value:
            raise ValueError("Enter a value for each filter.")
        if key == "segment":
            if not value.isascii() or not value.isdigit() or len(value) > 9:
                raise ValueError("Choose a manual segment for membership.")
            source = Segment.query.filter_by(workspace_id=workspace_id or workspace_key(), id=int(value)).first()
            if not source or source.dynamic:
                raise ValueError("Choose a manual segment for membership.")
            rule["value"] = str(source.id)
        else:
            rule["value"] = attribute_value(key, value)


def compare(column, rule):
    op, value = rule["operator"], rule["value"]
    if op in ("is empty", "is not empty"):
        blank = func.coalesce(func.trim(column), "") == ""
        return blank if op == "is empty" else ~blank
    if op in ("is true", "is false"):
        return func.coalesce(column, False) == (op == "is true")
    if kind(rule["field"]) == "number":
        value = Decimal(value)
        column = cast(column, Numeric)
    else:
        column, value = func.lower(column), value.lower()
    if op == "equals":
        return column == value
    if op == "does not equal":
        return column != value
    if op in ("after", "greater than"):
        return column > value
    if op in ("before", "less than"):
        return column < value
    if op == "starts with":
        return column.startswith(value, autoescape=True)
    if op == "ends with":
        return column.endswith(value, autoescape=True)
    found = column.contains(value, autoescape=True)
    return ~found if op == "does not contain" else found


def activity_match(rule):
    key = rule["field"]
    base = key.removesuffix("_date")
    event = ContactActivity
    criteria = [event.contact_id == Contact.id, event.type.in_(EVENTS[base][1])]
    if key in NUMBERS:
        count = select(func.count()).where(*criteria).correlate(Contact).scalar_subquery()
        return compare(count, rule)
    if key in FLAGS:
        result = exists().where(*criteria)
        return result if rule["operator"] == "is true" else ~result
    if key in DATES:
        value = cast(func.date(event.created_at), String)
    else:
        value = event.metadata_json[EVENT_KEYS.get(key, key)].as_string()
    if rule["operator"] == "is empty":
        return ~exists().where(*criteria, value.is_not(None))
    return exists().where(*criteria, compare(value, rule))


def email_domain():
    if db.engine.dialect.name == "postgresql":
        return func.split_part(Contact.email, "@", 2)
    return func.substr(Contact.email, func.instr(Contact.email, "@") + 1)


def non_free_email(workspace_id, operator):
    domains = workspace_domains(workspace_id)
    email = func.trim(Contact.email)
    domain = func.lower(func.rtrim(email_domain(), "."))
    valid = and_(email.like("_%@_%._%"), ~email.like("%@%@%"), ~email.like("% %"),
                 ~domain.like(".%"), ~domain.like("%..%"), domain.like("_%._%"))
    if db.engine.dialect.name == "postgresql":
        # Look up only complete DNS suffixes in one indexed JSONB object.
        providers = literal(dict.fromkeys(domains, True), type_=JSONB)
        labels = func.string_to_array(domain, ".", type_=ARRAY(String))
        last = func.cardinality(labels)
        positions = func.generate_series(1, last - 1).table_valued("pos").render_derived()
        suffix = func.array_to_string(labels[positions.c.pos:last], ".")
        free = select(1).select_from(positions).where(
            func.jsonb_exists(providers, suffix)
        ).correlate(Contact).exists()
    else:
        providers = func.json_each(json.dumps(sorted(domains))).table_valued("value")
        free = select(1).select_from(providers).where(or_(
            domain == providers.c.value, domain.endswith("." + providers.c.value)
        )).correlate(Contact).exists()
    return and_(valid, ~free if operator == "is true" else free)


def matching_contacts(segment):
    query = select(Contact.id).where(Contact.workspace_id == segment.workspace_id, Contact.deleted_at.is_(None))
    predicates = []
    rules = segment.rules
    validate_rules(rules, segment.workspace_id)
    keys = {rule["field"] for rule in rules}
    if keys.intersection(IMPORT_FIELDS):
        query = query.outerjoin(SegmentAttributes, SegmentAttributes.contact_id == Contact.id)
    # Reuse the Companies directory's name/domain resolution. Aggregate only the
    # attributes used by this rule set, once per company, instead of once per row.
    company_fields = keys.intersection(COMPANY | BUSINESS)
    if company_fields:
        members = company_members(workspace_id=segment.workspace_id)
        m = members.c
        fields = {
            "company_name": func.coalesce(func.min(m.name), func.max(m.domain)),
            "company_domain": func.max(m.domain),
            "industry": func.min(m.industry),
            "website": func.min(Contact.website),
        }
        for field in company_fields.intersection(BUSINESS):
            fields[field] = func.min(SegmentAttributes.attributes[field].as_string())
        if "company_country" in company_fields:
            fields["company_country"] = func.coalesce(fields["company_country"], func.min(m.country))
        companies = select(m.key, *(fields[field].label(field) for field in sorted(company_fields))).select_from(members)
        if "website" in company_fields:
            companies = companies.join(Contact, Contact.id == m.id)
        if company_fields.intersection(BUSINESS):
            companies = companies.outerjoin(SegmentAttributes, SegmentAttributes.contact_id == m.id)
        companies = companies.group_by(m.key).subquery()
        query = query.outerjoin(members, m.id == Contact.id).outerjoin(companies, companies.c.key == m.key)
    for rule in rules:
        key = rule["field"]
        if key == "segment":
            member = exists().where(Membership.contact_id == Contact.id, Membership.segment_id == int(rule["value"]))
            predicates.append(member if rule["operator"] == "is in" else ~member)
            continue
        if key == "role_based_email":
            predicates.append(role_column(segment.workspace_id).is_(rule["operator"] == "is true"))
            continue
        if key == "non_free_email":
            predicates.append(non_free_email(segment.workspace_id, rule["operator"]))
            continue
        if key == "tags":
            op = rule["operator"]
            if op in ("is empty", "is not empty"):
                any_tag = Contact.tags.any()
                predicates.append(~any_tag if op == "is empty" else any_tag)
            else:
                positive = {"does not contain": "contains", "does not equal": "equals"}.get(op, op)
                any_tag = Contact.tags.any(compare(Tag.name, dict(rule, operator=positive)))
                predicates.append(~any_tag if positive != op else any_tag)
            continue
        if key in BEHAVIOR:
            predicates.append(activity_match(rule))
            continue
        if key in company_fields:
            column = companies.c[key]
        elif key == "email_domain":
            column = email_domain()
        elif key == "bounced":
            column = Contact.email_status == "Bounced"
        elif key == "unsubscribed":
            column = Contact.subscription_status.in_(["Unsubscribed", "Manually Unsubscribed"])
        elif key in IMPORT_FIELDS:
            column = SegmentAttributes.attributes[key].as_string()
            if key == "points":
                column = func.coalesce(column, "0")
            if key in FLAGS:
                column = column == "true"
        elif key in ("created_at", "updated_at"):
            column = cast(func.date(getattr(Contact, key)), String)
        else:
            column = getattr(Contact, key)
        predicates.append(compare(column, rule))
    return query.where((and_ if segment.match == "all" else or_)(*predicates))
