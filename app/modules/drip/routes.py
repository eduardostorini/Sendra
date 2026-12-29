import time

from flask import Blueprint, current_app, jsonify, render_template, request
from sqlalchemy import func, insert, select
from sqlalchemy.orm import joinedload
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import db
from ..contacts.validators import normalize_email
from ..emails.delivery import available_lists
from ..emails.message import SAMPLE, TOKENS, TOKEN_FIELDS, VARIABLE, campaign_fields, clean_text
from .delivery import dispatch, recipients, today
from ..emails.mailbox import configured
from .models import DripSettings, Enrollment, SendingAccount, Sequence
from ..segments.models import Segment


drip_bp = Blueprint("drip", __name__, url_prefix="/s/drip-campaign", template_folder="templates")


@drip_bp.cli.command("schedule")
def schedule():
    """Process due messages every minute in the Compose scheduler."""
    while True:
        try:
            dispatch()
        except Exception:
            current_app.logger.exception("Drip scheduler interrupted")
        finally:
            db.session.remove()
        time.sleep(60)


def workspace_sequences():
    return Sequence.query.join(Segment, Segment.id == Sequence.list_id)


def serialize(item):
    return dict(id=item.id, name=item.name, account_id=item.account_id, list_id=item.list_id, steps=item.steps,
                status=item.status, revision=item.revision)


@drip_bp.get("", strict_slashes=False)
def editor():
    if "id" not in request.args and "new" not in request.args:
        return library()
    accounts = SendingAccount.available()
    day = today()
    lists = [dict(id=row.id, name=row.name) for row in available_lists()]
    stats = {}
    for key, status, count in db.session.execute(
        select(Enrollment.sequence_id, Enrollment.status, func.count())
        .where(Enrollment.sequence_id.in_(workspace_sequences().with_entities(Sequence.id).statement))
        .group_by(Enrollment.sequence_id, Enrollment.status)
    ):
        stats.setdefault(key, {})[status] = count
    data = dict(
        items=[serialize(item) for item in workspace_sequences().order_by(Sequence.id.desc())],
        lists=lists, stats=stats, tokens=[*TOKENS, *campaign_fields()], sample=SAMPLE, smtp=bool(current_app.config["SMTP_HOST"]),
        accounts=[dict(id=a.id, address=a.address, sender=a.sender, is_default=a.is_default,
                       smtp=configured(a), host=a.outgoing_service,
                       daily_limit=a.daily_limit, used=a.used if a.day == day else 0) for a in accounts],
    )
    return render_template("drip/editor.html", title="Drip Campaign", active="drip-campaign", data=data,
                           campaign_timezone=DripSettings.timezone_name())


@drip_bp.get("/queue")
def queue():
    from app.extensions import workspace_key
    from app.send_status import choices, clock, browser_timezone
    from flask import abort
    selected = request.args.get("sequence",type=int)
    campaigns = workspace_sequences().with_entities(Sequence.id,Sequence.name).order_by(Sequence.name,Sequence.id).all()
    if "sequence" in request.args and not any(row.id==selected for row in campaigns):
        abort(404)
    lists, tags = choices()
    return render_template("status.html", title="Drip queue", active="drip-campaign",
                           workspace=workspace_key(), lists=lists, tags=tags, drip_queue=True,
                           sequences=campaigns, selected_sequence=selected,
                           zone=browser_timezone().key, today=clock().date())


def library():
    term = request.args.get("q", "").strip()[:160]
    query = workspace_sequences().add_columns(Segment.name).options(joinedload(Sequence.account))
    if term:
        query = query.filter(db.or_(Sequence.name.icontains(term, autoescape=True),
                                    Segment.name.icontains(term, autoescape=True)))
    page = query.order_by(Sequence.id.desc()).paginate(per_page=20, error_out=False)
    stats = {}
    from app.send_status import drip_schedule
    counts = (select(Enrollment.sequence_id, Enrollment.status, func.count(), func.sum(Enrollment.step),
                     func.min(drip_schedule()))
              .where(Enrollment.sequence_id.in_([item.id for item, _ in page.items]))
              .group_by(Enrollment.sequence_id, Enrollment.status))
    for key, status, count, sent, due in db.session.execute(counts):
        row = stats.setdefault(key, dict(total=0, sent=0, pending=0))
        row[status] = count
        row["total"] += count
        row["sent"] += sent
        if status in ("Pending", "Sending"):
            row["pending"] += count
        if status == "Pending":
            from datetime import timezone as tz
            from zoneinfo import ZoneInfo
            if due:
                row["due"] = (due if due.tzinfo else due.replace(tzinfo=tz.utc)).astimezone(
                    ZoneInfo(DripSettings.timezone_name()))
    return render_template("drip/library.html", title="Drip Campaign", active="drip-campaign",
                           page=page, stats=stats, term=term, day=today(), timezone=DripSettings.timezone_name())


def validate_steps(steps):
    allowed = TOKEN_FIELDS.keys() | campaign_fields().keys()
    if not isinstance(steps, list) or not 1 <= len(steps) <= 365:
        raise ValueError("Add 1 to 365 emails.")
    result = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("Invalid email.")
        day = step.get("day")
        if type(day) is not int or not 1 <= day <= 3650 or (result and day <= result[-1]["day"]):
            raise ValueError("Use increasing day numbers from 1 to 3650.")
        if not result and day != 1:
            raise ValueError("Start the sequence on day 1.")
        subject = clean_text(step.get("subject", ""), 255)
        if not result and not subject:
            raise ValueError("The first email needs a subject.")
        body = step.get("body")
        if not isinstance(body, str) or not body.strip() or len(body) > 50000:
            raise ValueError(f"Day {day} needs a message of up to 50,000 characters.")
        for match in VARIABLE.finditer(subject + "\n" + body):
            if match[1].lower() not in allowed:
                raise ValueError(f"Unknown variable: {match[1]}")
        result.append(dict(day=day, subject=subject, body=body))
    return result


@drip_bp.post("")
def save():
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify(error="Invalid campaign."), 400
    item = Sequence()
    if data.get("id") is not None:
        item = workspace_sequences().filter(Sequence.id == data["id"]).with_for_update(of=Sequence).first_or_404()
        if item.status != "Draft" or data.get("revision") != item.revision:
            return jsonify(error="Campaign changed. Reload this page."), 409
        item.revision += 1
    if type(data.get("list_id")) is not int or not available_lists().filter_by(id=data["list_id"]).first():
        return jsonify(error="Select a ready list."), 400
    try:
        key = data.get("account_id")
        if key is not None and type(key) is not int:
            raise ValueError("Select a sending account.")
        if key is not None:
            account = db.session.get(SendingAccount, key)
        else:
            account = SendingAccount.query.filter_by(is_default=True).first()
        # Support the original editor's first save before any account is configured.
        settings = data.get("account")
        if not account and key is None and isinstance(settings, dict):
            limit = settings.get("daily_limit")
            if type(limit) is not int or not 1 <= limit <= 100000:
                raise ValueError("Set a daily limit between 1 and 100,000.")
            account = SendingAccount(sender=clean_text(settings.get("sender"), 180),
                                     address=normalize_email(clean_text(settings.get("address"), 320)),
                                     daily_limit=limit, is_default=True)
        if not account:
            raise ValueError("Select a sending account in Email Accounts.")
        item.name = clean_text(data.get("name"), 160)
        if not item.name:
            raise ValueError("Enter a campaign name.")
        item.list_id = data["list_id"]
        item.steps = validate_steps(data.get("steps"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    item.account = account
    db.session.add(item)
    try:
        db.session.commit()
    except (StaleDataError, IntegrityError):
        db.session.rollback()
        return jsonify(error="Settings changed. Reload and try again."), 409
    return jsonify(serialize(item))


@drip_bp.post("/<int:key>/status")
def status(key):
    item = workspace_sequences().filter(Sequence.id == key).with_for_update(of=Sequence).first_or_404()
    data = request.get_json()
    if not isinstance(data, dict) or item.revision != data.get("revision"):
        return jsonify(error="Campaign changed. Reload and try again."), 409
    if data.get("status") == "Paused" and item.status == "Active":
        item.status = "Paused"
    elif data.get("status") == "Active" and item.status in ("Paused", "Draft"):
        if not configured(item.account):
            return jsonify(error="Configure Postal API, Resend API, SendGrid API or SMTP_HOST before activating."), 400
        if not available_lists().filter_by(id=item.list_id).first():
            return jsonify(error="The selected list is unavailable."), 400
        if item.status == "Draft":
            rows = db.session.execute(recipients(item.list_id)).all()
            if not rows:
                return jsonify(error="No eligible contacts in this list."), 400
            from app.saturation_views import simulate
            from app.queue_data import now
            from datetime import datetime, timezone
            from zoneinfo import ZoneInfo
            requested = None
            if data.get("start_at"):
                try:
                    requested = datetime.fromisoformat(data["start_at"].replace("Z","+00:00"))
                    if not requested.tzinfo or requested <= now():
                        raise ValueError
                    requested = requested.astimezone(timezone.utc)
                except (ValueError,TypeError,AttributeError,OverflowError):
                    return jsonify(error="Choose a future start time with a time zone."),400
            plan = data.get("pressure_plan","auto")
            if data.get("preview"):
                return jsonify(impact=simulate(rows,item,item.list_id,requested,plan))
            dates = simulate(rows,item,item.list_id,requested,plan,enqueue=True)
            rows = [(key,email) for key,email in rows if key in dates]
            if not rows:
                return jsonify(error="All contacts are on hold or blocked."),400
            zone = ZoneInfo(DripSettings.timezone_name())
            start = requested.astimezone(zone).date() if requested else today()
            instant = now()
            db.session.execute(insert(Enrollment), [
                dict(sequence_id=item.id, contact_id=contact_id, address=email, due=start, scheduled_at=dates[contact_id] if dates[contact_id] > instant else None)
                for contact_id, email in rows
            ])
        item.status = "Active"
    else:
        return jsonify(error="Invalid status change."), 400
    from app.queue_data import QueueEvent
    db.session.add(QueueEvent(kind="drip", campaign=item.id, level="INFO",
                              message=f"{item.name} · {item.status}"))
    db.session.commit()
    return jsonify(serialize(item))
