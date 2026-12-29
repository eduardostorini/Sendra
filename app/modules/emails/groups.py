from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.extensions import db, workspace_key
from .models import CampaignDelivery, SendGroup

groups_bp = Blueprint("send_groups", __name__, url_prefix="/s/send-group")


def groups():
    return SendGroup.query.filter_by(workspace_id=workspace_key())


@groups_bp.get("")
def index():
    totals = db.select(CampaignDelivery.send_group_id, func.count().label("reserved"),
                       func.count().filter(CampaignDelivery.status == "Sent").label("sent")).where(
        CampaignDelivery.send_group_id.is_not(None),
        CampaignDelivery.status.notin_(("Failed", "Cancelled"))
    ).group_by(CampaignDelivery.send_group_id).subquery()
    rows = groups().outerjoin(totals, totals.c.send_group_id == SendGroup.id).add_columns(
        totals.c.reserved, totals.c.sent
    ).order_by(SendGroup.name).all()
    return render_template("emails/groups.html", title="Send Group", active="send-group", rows=rows)


@groups_bp.post("")
def create():
    name = " ".join(request.form.get("name", "").split())
    if not name or len(name) > 120:
        flash("Enter a group name of up to 120 characters.", "error")
    elif groups().filter(func.lower(SendGroup.name) == name.lower()).first():
        flash("A group with this name already exists.", "error")
    else:
        db.session.add(SendGroup(name=name))
        try:
            db.session.commit()
            flash("Group created. Select it in Send to list.", "success")
        except IntegrityError:
            db.session.rollback()
            flash("A group with this name already exists.", "error")
    return redirect(url_for(".index"), 303)
