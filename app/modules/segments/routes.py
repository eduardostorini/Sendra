from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.extensions import db, workspace_key
from app.modules.contacts.models import Contact
from app.modules.contacts.services import contact_base, contact_columns, contact_page, save_contact
from app.modules.contacts.validators import normalize_email
from app.modules.tables import query_link, suggestions
from .filters import GROUPS, LABELS, OPERATORS, kind, validate_rules
from .models import Membership, Segment
from .tasks import queue_build

segments_bp = Blueprint("segments", __name__, url_prefix="/s/segments", template_folder="templates")


def lists():
    return Segment.query.filter_by(workspace_id=workspace_key())


def manual_lists():
    return lists().filter_by(revision=0).order_by(Segment.name).all()


def find_segment(segment_id, lock=False):
    query = lists().filter_by(id=segment_id)
    if lock:
        query = query.with_for_update()
    return query.first_or_404()


EMAIL_STATUSES = ("Valid", "Catch-all", "Risky", "Invalid", "Bounced", "Unknown", "Unverified")


SUBSCRIPTION_STATUSES = ("Subscribed", "Unsubscribed", "Manually Unsubscribed", "Blocked", "Blacklisted", "Unknown")


def directory(query):
    # Count each stored spelling once per segment, including imported statuses.
    counts = select(Membership.segment_id, Contact.email_status, Contact.subscription_status, func.count().label("total")).join(
        Contact, Contact.id == Membership.contact_id
    ).where(Contact.deleted_at.is_(None), Contact.workspace_id == workspace_key()).group_by(
        Membership.segment_id, Contact.email_status, Contact.subscription_status
    ).subquery()
    records = query.outerjoin(counts, counts.c.segment_id == Segment.id).add_columns(
        counts.c.email_status, counts.c.subscription_status, counts.c.total
    ).order_by(Segment.created_at.desc(), Segment.id)
    labels = {name.lower(): name for name in EMAIL_STATUSES}
    labels["not valid"] = "Invalid"
    subscription_labels = {name.lower(): name for name in SUBSCRIPTION_STATUSES}
    segments = {}
    for segment, status, subscription, total in records:
        distribution, subscriptions = segments.setdefault(segment, ({}, {}))
        if total:
            label = labels.get(status.strip().lower(), "Other")
            distribution[label] = distribution.get(label, 0) + total
            label = subscription_labels.get(subscription.strip().lower(), "Other")
            subscriptions[label] = subscriptions.get(label, 0) + total
    return [(segment, sum(emails.values()), emails, subscriptions)
            for segment, (emails, subscriptions) in segments.items()]


@segments_bp.get("")
def index():
    query = lists()
    term = request.args.get("q", "").strip()
    if term:
        query = query.filter(func.lower(Segment.name).contains(term.lower(), autoescape=True))
    tab = request.args.get("tab", "all")
    if tab == "manual":
        query = query.filter(Segment.revision == 0)
    elif tab == "dynamic":
        query = query.filter(Segment.revision > 0)
    rows = directory(query)
    return render_template("segments/list.html", active="segments", rows=rows, tab=tab, term=term,
                           email_statuses=(*EMAIL_STATUSES, "Other"),
                           subscription_statuses=(*SUBSCRIPTION_STATUSES, "Other"),
                           busy=any(s.status in ("Queued", "Building") for s, _, _, _ in rows))


@segments_bp.route("/new", methods=["GET", "POST"])
@segments_bp.route("/<int:segment_id>/edit", methods=["GET", "POST"])
def edit(segment_id=None):
    segment = find_segment(segment_id, lock=request.method == "POST") if segment_id else None
    rules = segment.rules if segment else []
    mode = segment.match if segment else "all"
    name = segment.name if segment else ""
    description = segment.description if segment else ""
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()
        mode = request.form.get("match", "all")
        fields = request.form.getlist("field")
        ops = request.form.getlist("operator")
        values = request.form.getlist("value")
        rules = [dict(field=f, operator=o, value=v.strip()) for f, o, v in zip(fields, ops, values)]
        try:
            if not name or len(name) > 120 or len(description) > 500:
                raise ValueError("Provide a name up to 120 characters and a description up to 500.")
            if (len(fields) != len(ops) or len(fields) != len(values) or mode not in ("all", "any")
                    or (request.form.get("mode") == "manual" and fields)):
                raise ValueError("Check your filter settings.")
            if not rules and (request.form.get("mode") == "dynamic" or (segment and segment.dynamic)):
                raise ValueError("Add a filter for a dynamic segment.")
            if segment and not segment.dynamic and rules:
                raise ValueError("Create a separate dynamic segment to preserve manual membership.")
            validate_rules(rules)
            entry = segment or Segment(revision=0)
            entry.name, entry.description = name, description
            entry.match, entry.rules = mode, rules
            db.session.add(entry)
            if rules:
                if not queue_build(entry):
                    flash("Segment saved. Could not reach the worker. Use Rebuild to retry.", "error")
            else:
                db.session.commit()
            return redirect(url_for("segments.detail", segment_id=entry.id))
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "error")
        except IntegrityError:
            db.session.rollback()
            flash("A segment with this name already exists.", "error")
    return render_template("segments/edit.html", active="segments", segment=segment,
                           name=name, description=description, mode=mode, rules=rules,
                           groups=GROUPS, kinds={key: kind(key) for key in LABELS},
                           operators=OPERATORS, names={str(item.id): item.name for item in manual_lists()})


@segments_bp.get("/<int:segment_id>")
def detail(segment_id):
    segment = find_segment(segment_id)
    page = contact_page(request.args, segment=segment)
    if request.headers.get("HX-Request"):
        return render_template("contacts/_table.html", contacts=page.items, pagination=page,
                               segment=segment, link=query_link)
    names = {str(item.id): item.name for item in manual_lists()}
    return render_template("segments/detail.html", active="segments", segment=segment, page=page,
                           contacts=page.items, pagination=page, link=query_link, labels=LABELS, names=names,
                           busy=segment.status in ("Queued", "Building"))


@segments_bp.get("/<int:segment_id>/suggestions")
def member_suggestions(segment_id):
    segment = find_segment(segment_id)
    return suggestions(contact_base(request.args, segment=segment).statement, contact_columns())


@segments_bp.post("/<int:segment_id>/rebuild")
def rebuild(segment_id):
    segment = find_segment(segment_id, lock=True)
    if not segment.dynamic:
        abort(400)
    if not queue_build(segment):
        flash("Unable to queue a rebuild. Check the worker connection.", "error")
    return redirect(url_for("segments.detail", segment_id=segment_id))


@segments_bp.post("/<int:segment_id>/members")
def membership(segment_id):
    segment = find_segment(segment_id, lock=True)
    if segment.dynamic:
        abort(400)
    if request.form.get("remove") or request.form.get("action") == "remove":
        ids = request.form.getlist("remove") or request.form.getlist("contact_ids")
        Membership.query.filter(Membership.segment_id == segment.id, Membership.contact_id.in_(ids)).delete()
    else:
        target = url_for("segments.detail", segment_id=segment.id)
        try:
            email = normalize_email(request.form.get("email"))
            contact = Contact.query.filter(
                Contact.workspace_id == segment.workspace_id, func.lower(Contact.email) == email
            ).order_by(Contact.deleted_at.is_not(None)).first()
            if contact and contact.deleted_at:
                flash("This contact is in the trash. Restore it before adding it to a list.", "error")
                return redirect(target)
            created = contact is None
            if created:
                contact = save_contact({"email": email}, commit=False)
            if db.session.get(Membership, (segment.id, contact.id)):
                flash("This contact is already on the list.", "success")
                return redirect(target)
            db.session.add(Membership(segment_id=segment.id, contact_id=contact.id))
            db.session.commit()
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "error")
        except IntegrityError:
            db.session.rollback()
            flash("The contact or list changed. Please try again.", "error")
        else:
            flash("Contact created and added to the list." if created else "Contact added to the list.", "success")
        return redirect(target)
    db.session.commit()
    return redirect(url_for("segments.detail", segment_id=segment_id))


@segments_bp.post("/<int:segment_id>/delete")
def delete(segment_id):
    segment = find_segment(segment_id, lock=True)
    if not segment.dynamic and any(
        rule["field"] == "segment" and rule["value"] == str(segment_id)
        for item in lists().filter(Segment.revision > 0) for rule in item.rules
    ):
        flash("Remove this list from dynamic filters before deleting it.", "error")
    else:
        Membership.query.filter_by(segment_id=segment.id).delete()
        db.session.delete(segment)
        db.session.commit()
        flash("Segment deleted. Contacts retained.", "success")
    return redirect(url_for("segments.index"))

