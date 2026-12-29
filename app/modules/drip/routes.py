import time
import hashlib
import json
from copy import deepcopy

from flask import Response, stream_with_context, Blueprint, current_app, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import func, insert, select
from sqlalchemy.orm import joinedload
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.extensions import db
from ..contacts.validators import normalize_email
from ..contacts.models import Contact
from ..emails.delivery import available_lists
from ..emails.message import SAMPLE, TOKENS, TOKEN_FIELDS, VARIABLE, campaign_fields, clean_text
import nh3
from ..emails.footer import PlainSignature
from .delivery import dispatch, recipients, today
from .calendars import calendars, next_open
from ..emails.mailbox import configured
from .models import DripSettings, Enrollment, SendingAccount, Sequence
from ..segments.models import Segment


drip_bp = Blueprint("drip", __name__, url_prefix="/s/drip-campaign", template_folder="templates")


@drip_bp.cli.command("schedule")
def schedule():
    """Poll delivery slots independently of the slower IMAP scan."""
    from .inbox import sync_replies
    check_at = 0
    blocked = []
    while True:
        try:
            if not db.session.scalar(select(Sequence.id).where(Sequence.status == "Active").limit(1)):
                db.session.remove()
                check_at = 0
                time.sleep(10)
                continue
            if time.monotonic() >= check_at:
                blocked = sync_replies()
                check_at = time.monotonic() + 60
            dispatch(reply_blocked=blocked)
        except Exception:
            current_app.logger.exception("Drip scheduler interrupted")
        finally:
            db.session.remove()
        time.sleep(1)


def workspace_sequences():
    return Sequence.query.join(Segment, Segment.id == Sequence.list_id)


def serialize(item):
    return dict(id=item.id, name=item.name, calendar_id=item.calendar_id, account_id=item.account_id, list_id=item.list_id, steps=item.steps,
                status=item.status, revision=item.revision, list_ids=item.list_ids,
                exclude_ids=item.exclude_ids, added_ids=item.added_ids, stop_on_reply=item.stop_on_reply)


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
        calendars=[dict(id=c.id, name=c.name, windows=c.windows) for c in calendars()],
        lists=lists, stats=stats, tokens=list(dict.fromkeys([*TOKENS, "domain", *campaign_fields()])),
        sample={**SAMPLE, "domain": "example.org"}, smtp=bool(current_app.config["SMTP_HOST"]),
        accounts=[dict(id=a.id, address=a.address, sender=a.sender, is_default=a.is_default,
                       smtp=configured(a), host=a.outgoing_service,
                       imap=bool((a.mail_settings or {}).get("imap_host")),
                       separate_reply=bool(a.reply_to and a.reply_to.lower() != a.address.lower()),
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


class PlainMessage(PlainSignature):
    link = None

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == "a":
            self.link = dict(attrs).get("href")
        if tag in ("h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "a" and self.link:
            if not self.parts or self.parts[-1] != self.link:
                self.parts.append(f" ({self.link})")
            self.link = None
        elif tag in ("h2", "h3", "ul", "ol"):
            self.parts.append("\n")


def validate_steps(steps):
    allowed = TOKEN_FIELDS.keys() | campaign_fields().keys() | {"domain"}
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
        rich = step.get("body_html")
        if rich is not None:
            if not isinstance(rich, str) or len(rich) > 200000:
                raise ValueError("Message formatting is too large.")
            rich = nh3.clean(rich, tags={"div", "p", "br", "b", "strong", "i", "em", "u",
                "strike", "s", "ul", "ol", "li", "blockquote", "a", "h2", "h3", "span", "font"},
                attributes={"a": {"href"}, "font": {"color"}, "*": {"style", "align"}},
                filter_style_properties={"text-align", "font-weight", "font-style", "text-decoration", "color"},
                url_schemes={"http", "https", "mailto", "tel"})
            parser = PlainMessage()
            parser.feed(rich)
            parser.close()
            body = "".join(parser.parts).strip()
        if not isinstance(body, str) or not body.strip() or len(body) > 50000:
            raise ValueError(f"Day {day} needs a message of up to 50,000 characters.")
        for match in VARIABLE.finditer(subject + "\n" + body):
            if match[1].lower() not in allowed:
                raise ValueError(f"Unknown variable: {match[1]}")
        result.append(dict(day=day, subject=subject, body=body))
        if rich:
            result[-1]["body_html"] = rich
    return result


def selection(data, item=None):
    defaults = item.list_ids if item and item.id and data.get("list_id", item.list_id) == item.list_id else [data.get("list_id")]
    include = data.get("list_ids", defaults)
    exclude = data.get("exclude_ids", item.exclude_ids if item else [])
    if not isinstance(include, list) or not include or not isinstance(exclude, list):
        raise ValueError("Select at least one recipient list.")
    if any(type(key) is not int or not 0 < key < 2**31 for key in include + exclude):
        raise ValueError("Invalid list selection.")
    ids = set(include + exclude)
    if available_lists().filter(Segment.id.in_(ids)).count() != len(ids):
        raise ValueError("Choose ready lists in this workspace.")
    return list(dict.fromkeys(include)), list(dict.fromkeys(exclude))


def save_audience(item, include, exclude, stop_on_reply):
    original = set(item.list_ids) - set(item.added_ids)
    added = sorted(set(include) - original) if item.status == "Paused" else []
    item.list_id = include[0]
    item.audience = dict(include=include, exclude=exclude, added=added, stop_on_reply=stop_on_reply)


def candidates(item, include, exclude):
    paused = item and item.status == "Paused"
    previous = {}
    used = set()
    if paused:
        for key, email, state in db.session.execute(select(
                Enrollment.contact_id, Enrollment.address, Enrollment.status
        ).where(Enrollment.sequence_id == item.id)):
            previous[key] = (email, state)
            used.add(email.strip().lower())
    pending = []
    added = set(include) - (set(item.list_ids) - set(item.added_ids)) if paused else set(include)
    if paused:
        for key, email in db.session.execute(recipients(include, exclude).where(
                Contact.id.in_(select(Enrollment.contact_id).where(
                    Enrollment.sequence_id == item.id, Enrollment.status == "Pending")))):
            if previous.get(key) == (email, "Pending"):
                pending.append(key)
    rows = []
    if added:
        for key, email in db.session.execute(recipients(sorted(added), exclude).order_by(Contact.id)):
            normalized = email.strip().lower()
            if key not in previous and normalized not in used:
                rows.append((key, email))
                used.add(normalized)
    return rows, sorted(pending)


@drip_bp.post("/audience")
def audience_count():
    data = request.get_json()
    if not isinstance(data, dict) or ("id" in data and type(data["id"]) is not int):
        return jsonify(error="Invalid campaign."), 400
    item = workspace_sequences().filter(Sequence.id == data["id"]).first_or_404() if data.get("id") else None
    try:
        include, exclude = selection(data, item)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    rows, pending = candidates(item, include, exclude)
    return jsonify(new=len(rows), continuing=len(pending))


@drip_bp.get("/<int:key>/progress")
def progress(key):
    item = workspace_sequences().filter(Sequence.id == key).first_or_404()
    counts = dict(db.session.execute(select(Enrollment.status, func.count()).where(
        Enrollment.sequence_id == key).group_by(Enrollment.status)).all())
    return jsonify(counts=counts, status=item.status)


@drip_bp.post("")
def save():
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify(error="Invalid campaign."), 400
    item = Sequence()
    if data.get("id") is not None:
        item = workspace_sequences().filter(Sequence.id == data["id"]).with_for_update(of=Sequence).first_or_404()
        if item.status not in ("Draft", "Paused") or data.get("revision") != item.revision:
            return jsonify(error="Campaign changed. Reload this page."), 409
        if item.status == "Draft":
            item.revision += 1
    calendar_id = data.get("calendar_id", item.calendar_id)
    if calendar_id is not None and (type(calendar_id) is not int or not 0 < calendar_id < 2**31
                                    or not calendars().filter_by(id=calendar_id).first()):
        return jsonify(error="Select a calendar in this workspace."), 400
    if item.calendar_id != calendar_id:
        item.calendar_id = calendar_id
        item.next_slot = None
    stop_on_reply = data.get("stop_on_reply", item.stop_on_reply)
    if type(stop_on_reply) is not bool:
        return jsonify(error="Invalid reply setting."), 400
    try:
        include, exclude = selection(data, item)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if item.status == "Paused":
        try:
            steps = validate_steps(data.get("steps"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if (any(data.get(field, getattr(item, field)) != getattr(item, field)
                for field in ("name", "account_id"))
                or [s["day"] for s in steps] != [s["day"] for s in item.steps]):
            return jsonify(error="Only calendars, lists, reply settings, subjects and messages can change while paused."), 400
        save_audience(item, include, exclude, stop_on_reply)
        item.revision += 1
        item.steps = steps
        db.session.commit()
        return jsonify(serialize(item))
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
        save_audience(item, include, exclude, stop_on_reply)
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


@drip_bp.post("/<int:key>/copy")
def copy_campaign(key):
    source = workspace_sequences().filter(Sequence.id == key).with_for_update(of=Sequence).first_or_404()
    if source.status != "Paused" or request.form.get("revision", type=int) != source.revision:
        flash("Campaign changed. Only paused campaigns can be copied.", "error")
        return redirect(url_for(".editor"), code=303)
    draft = Sequence(name=("Copy of " + source.name)[:160], account_id=source.account_id,
                     list_id=source.list_id, calendar_id=source.calendar_id, steps=deepcopy(source.steps), status="Draft")
    save_audience(draft, source.list_ids, source.exclude_ids, source.stop_on_reply)
    db.session.add(draft)
    db.session.commit()
    return redirect(url_for(".editor", id=draft.id), code=303)


@drip_bp.post("/<int:key>/status")
def status(key):
    data = request.get_json()
    query = workspace_sequences().filter(Sequence.id == key)
    if not isinstance(data, dict) or not data.get("preview"):
        query = query.with_for_update(of=Sequence)
    item = query.first_or_404()
    if not isinstance(data, dict) or item.revision != data.get("revision"):
        return jsonify(error="Campaign changed. Reload and try again."), 409
    if data.get("preview") and data.get("status") != "Active":
        return jsonify(error="Invalid preview."), 400
    if data.get("status") == "Paused" and item.status == "Active":
        item.status = "Paused"
    elif data.get("status") == "Active" and item.status in ("Paused", "Draft"):
        if item.calendar_id and not calendars().filter_by(id=item.calendar_id).first():
            return jsonify(error="The selected calendar is unavailable."), 400
        if not configured(item.account):
            return jsonify(error="Configure Postal API, Resend API, SendGrid API or SMTP_HOST before activating."), 400
        try:
            selection(serialize(item))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if item.status == "Draft" or item.added_ids or data.get("preview") or data.get("review"):
            rows, pending = candidates(item, item.list_ids, item.exclude_ids)
            if not rows and not pending and not data.get("preview"):
                return jsonify(error="No eligible contacts in this list."), 400
            from app.saturation_views import simulate, simulation_steps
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
            zone = ZoneInfo(DripSettings.timezone_name())
            week = item.calendar.windows if item.calendar else None
            if week:
                earliest = (requested or now()).astimezone(zone)
                opening = next_open(week, earliest)
                if opening > earliest:
                    requested = opening.astimezone(timezone.utc)
            plan = data.get("pressure_plan","auto")
            if plan not in ("auto", "available", "spread", "delay"):
                return jsonify(error="Invalid delivery strategy."), 400
            source = item.list_id if len(item.list_ids) == 1 and not item.exclude_ids else None

            def signature(planned):
                payload = (item.id, item.revision, week, data.get("start_at"), plan, pending,
                           [(key, email) for key, email in rows if key in planned])
                return hashlib.sha256(repr(payload).encode()).hexdigest()

            if data.get("preview"):
                def review():
                    yield dict(processed=0, total=len(rows))
                    for step in simulation_steps(rows, item, source, requested, plan):
                        if "result" in step:
                            planned = step["planned_ids"]
                            yield dict(impact=step["result"], new=len(planned), continuing=len(pending),
                                       review=signature(planned))
                        else:
                            yield step
                if data.get("live"):
                    lines = (json.dumps(step) + "\n" for step in review())
                    return Response(stream_with_context(lines), mimetype="application/x-ndjson",
                                    headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})
                return jsonify(list(review())[-1])
            dates = simulate(rows, item, source, requested, plan, enqueue=True)
            if (item.added_ids or data.get("review")) and data.get("review") != signature(dates):
                db.session.rollback()
                return jsonify(error="Review the updated audience in the editor before activating."), 409
            rows = [(key,email) for key,email in rows if key in dates]
            if not rows and not pending:
                return jsonify(error="All contacts are on hold or blocked."),400
            if rows:
                if week:
                    dates = {key: next_open(week, date.astimezone(zone)).astimezone(timezone.utc)
                             for key, date in dates.items()}
                start = requested.astimezone(zone).date() if requested else today()
                instant = now()
                db.session.execute(insert(Enrollment), [
                    dict(sequence_id=item.id, contact_id=contact_id, address=email, due=start,
                         scheduled_at=dates[contact_id] if dates[contact_id] > instant else None)
                    for contact_id, email in rows
                ])
            if item.added_ids:
                item.audience = {**item.audience, "added": []}
        item.status = "Active"
    else:
        return jsonify(error="Invalid status change."), 400
    from app.queue_data import QueueEvent
    db.session.add(QueueEvent(kind="drip", campaign=item.id, level="INFO",
                              message=f"{item.name} · {item.status}"))
    db.session.commit()
    return jsonify(serialize(item))
