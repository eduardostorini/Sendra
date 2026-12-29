"""Map provider results to the existing CRM. No CRM contact is created without a real email."""

from collections import defaultdict
from itertools import islice

from sqlalchemy import func, select, or_
from sqlalchemy.orm import lazyload

from app.extensions import db
from app.modules.contacts.models import Contact, ContactActivity, GlobalSuppression, Tag, utcnow
from app.modules.contacts.services import save_contact
from app.modules.contacts.validators import normalize_email
from app.modules.contacts.company_sync import ignored_company_domain
from app.modules.drip.models import Enrollment
from app.modules.emails.models import CampaignDelivery
from app.modules.segments.models import Membership, Segment
from app.saturation import Profile
from .models import Origin
from .provider import clean, domain, linkedin, phone, url


def chunks(rows, size=300):
    rows = iter(rows)
    while group := list(islice(rows, size)):
        yield group


def email(raw):
    try:
        return normalize_email(raw).casefold()
    except (TypeError, ValueError):
        return ""


def local_row(contact, kind="person"):
    return dict(
        contact_id=contact.id,
        name=contact.full_name if kind == "person" else contact.company_name,
        email=contact.email if kind == "person" else "",
        first=contact.first_name,
        last=contact.last_name,
        company=contact.company_name,
        domain=contact.business_domain or domain(contact.email.rpartition("@")[2]),
        phone=contact.mobile_phone or contact.phone or "",
        title=contact.job_title,
        industry=contact.industry,
        linkedin=linkedin(contact.linkedin) if kind == "person" else "",
        country=contact.country,
        city=contact.city,
        email_status=contact.email_status.upper() if kind == "person" else "",
        kind=kind,
    )


def permitted_list(workspace, number, *, manual=False):
    item = Segment.query.filter_by(id=int(number), workspace_id=workspace, status="Ready").first()
    if not item or manual and item.dynamic:
        raise ValueError(
            "Escolha uma lista manual disponível no workspace." if manual else "Lista indisponível."
        )
    return item


def eligible(workspace, filters):
    stmt = select(Contact.id).where(Contact.workspace_id == workspace, Contact.deleted_at.is_(None))
    if filters.get("list"):
        segment = permitted_list(workspace, filters["list"])
        stmt = stmt.join(Membership, Membership.contact_id == Contact.id).where(
            Membership.segment_id == segment.id
        )
    if filters.get("company"):
        stmt = stmt.where(
            or_(Contact.company_domain == filters["company"], Contact.company_name == filters["company"])
        )
    if filters.get("q"):
        term = clean(filters["q"])
        stmt = stmt.where(
            or_(
                Contact.email.icontains(term, autoescape=True),
                Contact.first_name.icontains(term, autoescape=True),
                Contact.last_name.icontains(term, autoescape=True),
            )
        )
    if filters.get("missing") == "email":
        stmt = stmt.where(Contact.email_status != "Verified")
    if filters.get("missing") == "phone":
        stmt = stmt.where(
            func.coalesce(Contact.mobile_phone, "") == "", func.coalesce(Contact.phone, "") == ""
        )
    return stmt.order_by(Contact.id)


def suppressions(addresses):
    values = {v for a in addresses if a for v in (a, a.rpartition("@")[2])}
    return (
        set(db.session.scalars(select(GlobalSuppression.value).where(GlobalSuppression.value.in_(values))))
        if values
        else set()
    )


def restricted(person, deny, hold=None):
    if not person:
        return ""
    if person.deleted_at:
        return "Lixeira"
    if person.unsubscribed:
        return "Descadastrado"
    if person.email_status in ("Bounced", "Invalid") or person.subscription_status in ("Bounced", "Invalid"):
        return "Bounce / inválido"
    if (
        person.subscription_status in ("Blocked", "Blacklisted", "Spam", "Suppressed")
        or hold
        or denied(person.email, deny)
    ):
        return "Bloqueado"
    return ""


def denied(address, deny):
    return bool(address and (address in deny or address.rpartition("@")[2] in deny))


def normalized_link(col):
    return func.lower(
        func.replace(
            func.replace(func.replace(func.rtrim(func.trim(col), "/"), "https://", ""), "http://", ""),
            "www.",
            "",
        )
    )


def normalized_number(col):
    if db.engine.dialect.name == "postgresql":
        return func.ltrim(func.regexp_replace(col, r"[^0-9]", "", "g"), "0")
    for char in ("+", "-", "(", ")", " ", "."):
        col = func.replace(col, char, "")
    return func.ltrim(col, "0")


def identify(workspace, rows, kind="person"):
    """Perform matching in batches. A conflicting identity is never silently merged."""
    email_keys, link_keys, numbers, names, domains, external, ids = (set() for _ in range(7))
    for row in rows:
        if row.get("contact_id"):
            ids.add(row["contact_id"])
        if row.get("external"):
            external.add(row["external"])
        if row.get("email"):
            email_keys.add(email(row["email"]))
        if row.get("domain"):
            domains.add(row["domain"])
        if row.get("name"):
            names.add(row["name"].casefold())
        if row.get("linkedin") and kind == "person":
            link_keys.add(linkedin(row["linkedin"]).removeprefix("https://www."))
        if row.get("phone"):
            numbers.add(phone(row["phone"]))
    origins = Origin.query.filter_by(workspace_id=workspace)
    keys = Origin.company_id if kind == "company" else Origin.external_id
    extmap = defaultdict(set)
    if external:
        for source in origins.filter(keys.in_(external)):
            extmap[getattr(source, keys.key)].add(source.contact_id)
            ids.add(source.contact_id)
    by = defaultdict(set)
    people = {}
    checks = []
    if ids:
        checks.append(Contact.id.in_(ids))
    if email_keys:
        checks.extend(
            [func.lower(Contact.email).in_(email_keys), func.lower(Contact.secondary_email).in_(email_keys)]
        )
    if link_keys:
        checks.append(normalized_link(Contact.linkedin).in_(link_keys))
    if numbers:
        checks.extend(
            [
                normalized_number(Contact.phone).in_(numbers),
                normalized_number(Contact.mobile_phone).in_(numbers),
            ]
        )
    if domains:
        checks.append(func.lower(Contact.company_domain).in_(domains))
        checks.append(
            func.lower(Contact.website).in_(
                [v for d in domains for v in (d, "https://" + d, "https://" + d + "/", "https://www." + d)]
            )
        )
    if names and kind == "company":
        checks.append(func.lower(Contact.company_name).in_(names))
    if checks:
        query = Contact.query.options(lazyload("*")).filter(Contact.workspace_id == workspace, or_(*checks))
        for c in query.yield_per(500):
            people[c.id] = c

            def add(field, value):
                if value:
                    by[(field, value)].add(c.id)

            add("email", c.email.lower())
            add("email", (c.secondary_email or "").lower())
            add("linkedin", linkedin(c.linkedin))
            add("phone", phone(c.mobile_phone))
            add("phone", phone(c.phone))
            add("company", c.business_domain)
            if c.company_name:
                add("employer", c.company_name.casefold())
            if c.business_domain and not ignored_company_domain(c.business_domain):
                add("pair", (c.full_name.casefold(), c.business_domain))
    info = {}
    if people:
        for src in origins.filter(Origin.contact_id.in_(people)):
            info[src.contact_id] = src
    answers = []
    for row in rows:
        direct = row.get("contact_id")
        found = set(extmap.get(row.get("external"), set()))
        if direct:
            found.add(direct)
        org = (
            by["company", row.get("domain")]
            if row.get("domain")
            else by["employer", str(row.get("company") or "").casefold()]
        )
        if kind == "company":
            found.update(org)
        else:
            for field, key in (
                ("email", email(row.get("email"))),
                ("linkedin", linkedin(row.get("linkedin"))),
                ("phone", phone(row.get("phone"))),
            ):
                if key:
                    found.update(by[field, key])
            if not found and row.get("name") and row.get("domain"):
                found.update(by["pair", (row["name"].casefold(), row["domain"])])
        candidate = people.get(next(iter(found))) if len(found) == 1 else None
        origin = info.get(candidate.id) if candidate else None
        conflict = kind == "person" and (
            len(found) > 1
            or any(k not in people for k in found)
            or bool(
                origin
                and origin.external_id
                and row.get("external")
                and origin.external_id != row["external"]
            )
        )
        if conflict:
            candidate = None
        answers.append((candidate, conflict, set(org) | found if kind == "company" else org, origin))
    return answers, people


def annotate(workspace, rows, kind="person"):
    if not rows:
        return []
    matches, people = identify(workspace, rows, kind)
    ids = set(people)
    lists = defaultdict(list)
    sent, blocked, scores, old = set(), {}, {}, set()
    if ids:
        labels = (
            select(Membership.contact_id, Segment.id)
            .join(Segment, Membership.segment_id == Segment.id)
            .where(Segment.workspace_id == workspace, Membership.contact_id.in_(ids))
        )
        for key, label in db.session.execute(labels):
            lists[key].append(label)
        sent.update(
            db.session.scalars(
                select(CampaignDelivery.contact_id).where(
                    CampaignDelivery.contact_id.in_(ids), CampaignDelivery.status == "Sent"
                )
            )
        )
        sent.update(
            db.session.scalars(
                select(Enrollment.contact_id).where(Enrollment.contact_id.in_(ids), Enrollment.step > 0)
            )
        )
        sent.update(
            db.session.scalars(
                select(ContactActivity.contact_id).where(
                    ContactActivity.contact_id.in_(ids), ContactActivity.type == "email_sent"
                )
            )
        )
        for p in Profile.query.filter(Profile.workspace_id == workspace, Profile.person.in_(ids)):
            scores[p.person] = p.score
            blocked[p.person] = p.blocked
        old.update(
            db.session.scalars(
                select(Origin.contact_id).where(
                    Origin.workspace_id == workspace, Origin.contact_id.in_(ids), Origin.refreshed.isnot(None)
                )
            )
        )
    deny = suppressions([x.email for x in people.values()] + [r.get("email") for r in rows])
    output = []
    for row, (contact, conflict, company, source) in zip(rows, matches):
        members = company if kind == "company" else {contact.id} if contact else set()
        found = [people[i] for i in members if i in people]
        states = {restricted(c, deny, blocked.get(c.id)) for c in found}
        address = row.get("email", "")
        item = dict(
            row,
            registered=bool(found) or conflict,
            conflict=conflict,
            crm=bool(company),
            listed=any(lists[x] for x in members),
            lists=sorted({y for i in members for y in lists[i]}),
            sent=bool(members & sent),
            blocked=bool(states - {""}) or denied(address, deny) or conflict,
            unsubscribed="Descadastrado" in states,
            bounced="Bounce / inválido" in states,
            enriched=bool(row.get("enriched") or members & old),
            score=max((scores.get(i, 0) for i in members), default=0),
            local_id=contact.id if contact and not contact.deleted_at else None,
            staff_count=len(found),
        )
        if contact and not item["blocked"]:
            item["email"] = contact.email
            item["phone"] = contact.mobile_phone or contact.phone or item.get("phone", "")
            if contact.email_status == "Verified":
                item["email_status"] = "VERIFIED"
        if item["blocked"]:
            item["email"] = item["phone"] = ""
        output.append(item)
    return output


def passes(row, conditions):
    for key, test in conditions.items():
        if not test:
            continue
        if key == "pressure":
            if not row["registered"] or not int(test[0]) <= row["score"] <= int(test[1]):
                return False
        elif key == "lists":
            if not set(row.get("lists", [])) & set(test):
                return False
        elif bool(row[key]) != (test == "yes"):
            return False
    return True


def details(workspace, row):
    matches, people = identify(workspace, [row], "company")
    ids = matches[0][2]
    history = (
        select(ContactActivity.source, ContactActivity.description, ContactActivity.created_at)
        .where(ContactActivity.contact_id.in_(ids))
        .order_by(ContactActivity.created_at.desc())
        .limit(30)
    )
    return dict(
        count=len(ids),
        contacts=[dict(id=k, name=c.full_name) for k, c in people.items() if k in ids and not c.deleted_at][
            :50
        ],
        history=[
            dict(source=e.source, text=e.description, date=e.created_at.isoformat())
            for e in db.session.execute(history)
        ],
    )


def import_row(workspace, actor, data, options):
    """Called inside the batch savepoint with commercial sends locked out of this operation."""
    from .provider import linkedin
    from app.saturation import lock

    email_value = email(data.get("email"))
    locks = [
        s
        for s in (data.get("external"), email_value, linkedin(data.get("linkedin")), phone(data.get("phone")))
        if s
    ]
    for identity in sorted(set(locks)):
        lock(workspace, "prospect:" + identity)
    match, people = identify(workspace, [data])
    contact, conflict, _, origin = match[0]
    if conflict:
        return "duplicate", None, "Identificadores conflitantes. Revise no CRM."
    if data.get("contact_id") and (not contact or contact.id != data["contact_id"]):
        return "blocked", None, "Contato de origem indisponível."
    if contact:
        db.session.refresh(contact, with_for_update=True)
        email_value = contact.email
    if not email_value:
        return "skipped", None, "E-mail não revelado ou inválido."
    if (
        restricted(contact, suppressions([email_value]))
        if contact
        else GlobalSuppression.matches(email_value)
    ):
        return "blocked", None, "Bloqueio, descadastro ou bounce."
    profile = db.session.get(Profile, (workspace, contact.id)) if contact else None
    if profile and profile.blocked:
        return "blocked", None, "Contato suprimido."
    if (
        options.get("verified")
        and data.get("email_status") != "VERIFIED"
        and (not contact or contact.email_status != "Verified")
    ):
        return "skipped", None, "E-mail não verificado."
    if contact and not (options.get("fill", True) or options.get("overwrite")):
        changes = {}
    else:
        names = (data.get("name") or "").split(" ", 1)
        attrs = dict(
            first_name=data.get("first") or names[0],
            last_name=data.get("last") or " ".join(names[1:]),
            job_title=data.get("title"),
            department=data.get("department"),
            industry=data.get("industry"),
            linkedin=linkedin(data.get("linkedin")),
            mobile_phone=data.get("phone"),
            country=data.get("country"),
            state=data.get("state"),
            city=data.get("city"),
        )
        if options.get("associate", True):
            attrs.update(
                company_name=data.get("company"),
                company_domain=domain(data.get("domain")),
                website=url(data.get("website")),
            )
        changes = {}
        for key, value in attrs.items():
            if value and (not contact or not getattr(contact, key) or options.get("overwrite")):
                changes[key] = clean(value, getattr(Contact, key).type.length)
    added = contact is None
    if added:
        changes["lead_source"] = "Prospeo"
    if added or changes:
        contact = save_contact(dict(changes, email=email_value), contact, source="Prospeo", commit=False)
    if contact.workspace_id != workspace:
        raise ValueError("Workspace inconsistente.")
    source = origin or Origin(workspace_id=workspace, contact_id=contact.id, seller=actor)
    source.external_id = data.get("external") or source.external_id
    if options.get("associate", True):
        source.company_id = data.get("org") or source.company_id
    if data.get("enriched"):
        source.refreshed = utcnow()
    db.session.add(source)
    added_to = []
    for list_id in options.get("lists", []):
        target = permitted_list(workspace, list_id, manual=True)
        if not db.session.get(Membership, (target.id, contact.id)):
            db.session.add(Membership(segment_id=target.id, contact_id=contact.id))
            added_to.append(target.id)
    for name in options.get("tags", []):
        tag = Tag.query.filter(Tag.workspace_id == workspace, func.lower(Tag.name) == name.lower()).first()
        if not tag:
            tag = Tag(workspace_id=workspace, name=name)
            db.session.add(tag)
            db.session.flush()
        if tag not in contact.tags:
            contact.tags.append(tag)
    if added_to:
        db.session.add(
            ContactActivity(
                contact_id=contact.id,
                type="prospect_import",
                source="Prospeo",
                description="Prospeo · adicionou à lista",
                metadata_json={"lists": added_to},
            )
        )
    db.session.flush()
    result = "created" if added else "updated" if changes else "duplicate"
    return result, contact.id, ("Adicionado a " + str(len(added_to)) + " lista(s)") if added_to else ""
