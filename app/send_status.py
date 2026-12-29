"""Status reads and controls the same jobs that the two senders claim."""
import csv
import io
import json
import math
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from zoneinfo import ZoneInfo

from flask import (Blueprint, Response, abort, current_app, jsonify, render_template, request,
                   stream_with_context, url_for)
from sqlalchemy import case, cast, func, literal, select, union_all
from sqlalchemy.exc import IntegrityError

from .extensions import db, workspace_key, celery_app
from .modules.contacts.models import Contact, Tag, contact_tags
from .modules.contacts.validators import safe_csv_value
from .modules.deliverability.models import Outcome
from .modules.deliverability.telemetry import server_name
from .modules.drip.delivery import compose_with_thread, today
from .modules.drip.models import DripSettings, Enrollment, SendingAccount, Sequence
from .modules.emails.message import message_file
from .modules.emails.models import CampaignDelivery, EmailDraft
from .modules.segments.models import Segment, SegmentAttributes
from .queue_data import QueueEvent, now
from .settings import browser_timezone

status_bp = Blueprint("status", __name__, url_prefix="/s/status")
D = CampaignDelivery
E = Enrollment
A = SendingAccount
LOG_LEVELS = ("INFO", "QUEUED", "SENDING", "SENT", "DRIP", "FAILED", "RETRY", "ADMIN", "CANCELLED")
ACTIONS = {"pause": ("Queued", "Scheduled"), "resume": ("Paused",),
           "cancel": ("Queued", "Scheduled", "Paused", "Failed"),
           "retry": ("Failed",), "now": ("Scheduled", "Queued"),
           "schedule": ("Scheduled", "Queued", "Paused")}


def iso(value):
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def clock():
    return datetime.now(browser_timezone())


def parse_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        if not stamp.tzinfo:
            stamp = stamp.replace(tzinfo=browser_timezone())
        return stamp.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        abort(400, "Invalid date or time.")


def choices():
    keys = workspace_key()
    lists = db.session.execute(select(Segment.id, Segment.name).where(
        Segment.workspace_id == keys).order_by(Segment.name)).all()
    tags = db.session.execute(select(Tag.id, Tag.name).where(Tag.workspace_id == keys).order_by(Tag.name)).all()
    return lists, tags


@status_bp.get("")
def index():
    lists, tags = choices()
    return render_template("status.html", title="Status", active="status", workspace=workspace_key(), lists=lists, tags=tags,
                           zone=browser_timezone().key, today=clock().date(), levels=LOG_LEVELS)


def drip_schedule():
    """First eligible time. Both the Drip day and an explicit hold must have passed."""
    local_zone = DripSettings.timezone_name()
    if db.engine.dialect.name == "sqlite":
        offset = datetime.now(ZoneInfo(local_zone)).utcoffset().total_seconds()
        due = func.datetime(E.due, f"{-int(offset)} seconds", type_=db.DateTime)
    else:
        due = func.timezone(local_zone, cast(E.due, db.DateTime))
    return case((E.scheduled_at.is_(None), due), (E.scheduled_at > due, E.scheduled_at), else_=due)


def overview_query(drip_only=False):
    """A single queue projection. A drip enrollment represents its next actual step."""
    workspace = workspace_key()
    instant = now()
    local_zone = DripSettings.timezone_name()
    if db.engine.dialect.name == "sqlite":
        subject = func.json_extract(Sequence.steps, '$[' + cast(E.step, db.String) + '].subject')
        size = func.json_array_length(Sequence.steps)
    else:
        subject = Sequence.steps[E.step]["subject"].as_string()
        size = func.json_array_length(Sequence.steps)
    due = drip_schedule()
    smtp = func.coalesce(func.nullif(A.mail_settings["smtp_host"].as_string(), ""),
                         func.nullif(A.mail_settings["postal_host"].as_string(), ""),
                         A.mail_settings["provider"].as_string(), current_app.config.get("SMTP_HOST") or "SMTP")
    parts = []
    for kind, model, key, name, sender, subject_line, scheduled, state, list_id, step, steps, token in (
        ("campaign", D, D.campaign_id, EmailDraft.internal_name, EmailDraft.from_address, EmailDraft.subject,
         D.scheduled_at, D.status, D.segment_id, literal(1), literal(1), D.token),
        ("drip", E, E.sequence_id, Sequence.name, A.address,
         func.coalesce(func.nullif(subject, ""), E.thread["subject"].as_string(), ""),
         due,
         case((E.status == "Pending", case((Sequence.status == "Paused", "Paused"), else_="Queued")),
              (E.status == "Completed", "Sent"), (E.status.in_(("Skipped","Replied")), "Cancelled"),
              else_=E.status), Sequence.list_id, case((E.status == "Completed",size),else_=E.step+1), size, E.event_token)
    ):
        if drip_only and model is D:
            continue
        effective = case((db.and_(state == "Queued", scheduled > instant), "Scheduled"), else_=state)
        job_id = literal(kind + ":") + cast(key, db.String) + ":" + model.contact_id
        q = select(literal(kind).label("kind"), key.label("campaign"), job_id.label("key"),
            model.contact_id.label("person"), model.address.label("email"), name.label("name"),
            sender.label("sender"), smtp.label("server"), subject_line.label("subject"),
            effective.label("state"), list_id.label("list_id"), step.label("step"), steps.label("steps"),
            scheduled.label("scheduled"), model.queued_at.label("queued"), model.started_at.label("started"),
            model.finished_at.label("finished"), model.attempts.label("attempts"), model.last_error.label("reason"),
            token.label("token"), A.id.label("account"), A.next_send.label("next_slot")).select_from(model)
        if model is D:
            q = q.join(EmailDraft, key == EmailDraft.id).outerjoin(A, A.address == func.lower(sender)).where(
                EmailDraft.workspace_id == workspace, EmailDraft.is_campaign.is_(True))
        else:
            q = q.join(Sequence, key == Sequence.id).join(Segment, Segment.id == Sequence.list_id).join(
                A, Sequence.account_id == A.id).where(Segment.workspace_id == workspace)
        parts.append(q)
    merged = (parts[0] if drip_only else union_all(*parts)).subquery("entries")
    return select(merged, Outcome.state.label("receipt")).outerjoin(Outcome, db.and_(
        Outcome.token == merged.c.token, Outcome.workspace_id == workspace)).subquery("jobs")


def filter_jobs(q, args):
    j = q.c
    stmt = select(q, Contact.first_name, Contact.last_name, Contact.company_name).join(
        Contact, Contact.id == j.person).where(Contact.workspace_id == workspace_key())
    if args.get("group"):
        kind, sep, group_id = args["group"].partition(":")
        if kind not in ("drip","campaign") or not group_id.isdigit() or len(group_id)>10:
            abort(400)
        stmt = stmt.where(j.kind + ":" + cast(j.campaign, db.String) == args["group"])
    if args.get("ids"):
        ids = args["ids"].split(",")
        if len(ids) > 100:
            abort(400)
        stmt = stmt.where(j.key.in_(ids))
    if args.get("state")=="Open" and args.get("kind")=="drip":
        stmt = stmt.where(j.state.in_(("Scheduled","Queued","Sending","Paused","Failed")))
    for field in ("kind", "state", "server", "sender", "list_id", "step"):
        if args.get(field):
            value = args[field]
            if field=="state" and value=="Open" and args.get("kind")=="drip":
                continue
            if field in ("step", "list_id"):
                if not value.isdecimal() or len(value) > 9:
                    abort(400)
                value = int(value)
            stmt = stmt.where(j[field] == value)
    if args.get("tag"):
        stmt = stmt.where(select(contact_tags.c.contact_id).join(Tag, Tag.id == contact_tags.c.tag_id).where(
            contact_tags.c.contact_id == j.person, Tag.workspace_id == workspace_key(),
            Tag.id == args.get("tag", type=int)).exists())
    if args.get("domain"):
        stmt = stmt.where(func.lower(j.email).endswith("@" + args["domain"].strip().lower(), autoescape=True))
    term = args.get("q", "").strip()[:180].lower()
    if term:
        stmt = stmt.where(db.or_(*(func.lower(col).contains(term, autoescape=True) for col in
            (j.email, Contact.first_name + " " + Contact.last_name, Contact.company_name,
             j.subject, j.name, j.sender, j.key, cast(j.campaign, db.String)))))
    if args.get("date"):
        day = parse_time(args["date"]).astimezone(browser_timezone()).replace(hour=0,minute=0,second=0,microsecond=0)
        stmt = stmt.where(j.scheduled >= day, j.scheduled < day + timedelta(days=1))
    for name in ("start", "end"):
        if args.get(name):
            stamp = parse_time(args[name])
            stmt = stmt.where(j.scheduled >= stamp if name == "start" else j.scheduled < stamp)
    return stmt


def row_data(row):
    item = dict(row)
    for key in ("scheduled","queued","started","finished","next_slot"):
        item[key] = iso(item[key])
    item["person_name"] = " ".join(filter(None,[row.first_name,row.last_name]))
    item["url"] = (f"/s/campaigns/{row.campaign}" if row.kind == "campaign"
                   else f"/s/drip-campaign?id={row.campaign}")
    return item


def get_page(args):
    drip_only = args.get("kind")=="drip"
    jobs = overview_query(drip_only=drip_only)
    query = filter_jobs(jobs, args)
    page = max(1, args.get("page", 1, type=int))
    total = db.session.scalar(select(func.count()).select_from(query.subquery()))
    page = min(page, max(1, math.ceil(total / 25)))
    rows = db.session.execute(query.order_by(jobs.c.scheduled.asc().nulls_last(), jobs.c.kind,
        jobs.c.campaign,jobs.c.person).limit(25).offset((page-1)*25)).mappings()
    result = dict(total=total, page=page, rows=[row_data(r) for r in rows])
    if args.get("queue")=="drip" and drip_only:
        # The status selector narrows the table. Counters keep the other filters.
        scope = filter_jobs(jobs, {**args.to_dict(), "state":"Open"})
        counts = scope.with_only_columns(jobs.c.state, func.count(), maintain_column_froms=True)
        result["counts"] = dict(db.session.execute(counts.group_by(jobs.c.state)).all())
    return result


@status_bp.get("/rows")
def rows():
    return jsonify(get_page(request.args))


def log_query(args):
    query = QueueEvent.query.filter_by(workspace_id=workspace_key())
    if args.get("level"):
        query = query.filter_by(level=args["level"])
    if args.get("search"):
        query = query.filter(QueueEvent.message.icontains(args["search"][:160], autoescape=True))
    if args.get("log_group"):
        kind, _, key = args["log_group"].partition(":")
        if not key.isdigit():
            abort(400)
        query = query.filter_by(kind=kind, campaign=int(key))
    return query.order_by(QueueEvent.id.desc())


def log_rows(args):
    return [dict(id=e.id, time=iso(e.stamp), level=e.level, text=f"{e.kind} #{e.campaign} · {e.message}")
            for e in reversed(log_query(args).limit(120).all())]


@status_bp.get("/logs")
def logs():
    return jsonify(log_rows(request.args))


@status_bp.get("/export")
def export():
    def generate():
        buf = io.StringIO()
        writer = csv.writer(buf)
        def line(fields):
            buf.seek(0)
            buf.truncate()
            writer.writerow([safe_csv_value(v) for v in fields])
            return buf.getvalue()
        yield "\ufeff"
        if request.args.get("logs"):
            yield line(["Time","Level","Type","Campaign","Contact","Message"])
            for e in log_query(request.args).yield_per(500):
                yield line([iso(e.stamp),e.level,e.kind,e.campaign,e.recipient,e.message])
        else:
            jobs = overview_query()
            yield line(["ID","Recipient","Name","Subject","Campaign","Type","Step","From","SMTP","Scheduled","Status","Attempts"])
            for r in db.session.execute(filter_jobs(jobs,request.args).execution_options(yield_per=500)).mappings():
                yield line([r.key,r.email,r.first_name+" "+r.last_name,r.subject,r.name,r.kind,r.step,r.sender,r.server,
                            iso(r.scheduled),r.state,r.attempts])
    return Response(stream_with_context(generate()), mimetype="text/csv",
                    headers={"Content-Disposition":"attachment; filename=sendra-status.csv"})

def chart(jobs):
    local = clock()
    days = request.args.get("period", "7")
    hourly = days == "today"
    first = local.date()
    if days == "custom":
        try:
            first = date.fromisoformat(request.args.get("from", ""))
            last = date.fromisoformat(request.args.get("to", ""))
        except ValueError:
            abort(400, "Choose a start and end date.")
        if not 0 <= (last - first).days < 366 or last.year > 9998:
            abort(400, "Choose up to 366 days.")
    else:
        if days not in ("today", "7", "15", "30", "90"):
            abort(400)
        last = first + timedelta(days=0 if hourly else int(days)-1)
    start = datetime.combine(first, datetime.min.time(), tzinfo=local.tzinfo)
    end = datetime.combine(last + timedelta(days=1), datetime.min.time(), tzinfo=local.tzinfo)
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    j = jobs.c
    when = case((j.state == "Sent", j.finished), else_=j.scheduled)
    stamp = func.strftime("%Y-%m-%d %H" if hourly else "%Y-%m-%d", when)
    if db.engine.dialect.name != "sqlite":
        stamp = func.to_char(func.timezone(local.tzinfo.key, when), "YYYY-MM-DD HH24" if hourly else "YYYY-MM-DD")
    kind = case((j.state == "Sent","sent"), else_=j.kind)
    stmt = select(stamp,kind,func.count()).where(when >= start, when < end,
        j.state.in_(("Queued","Sending","Scheduled","Paused","Sent"))).group_by(stamp,kind)
    buckets = {}
    for i in range(24 if hourly else (last-first).days+1):
        point = start + step*i
        key = point.strftime("%Y-%m-%d %H" if hourly else "%Y-%m-%d")
        buckets[key] = dict(label=point.strftime("%H:00" if hourly else "%d %b"), start=iso(point),
                            end=iso(point+step), campaign=0,drip=0,sent=0)
    for key, channel, amount in db.session.execute(stmt):
        if key in buckets:
            buckets[key][channel] += amount
    return list(buckets.values())


def overview(jobs):
    j = jobs.c
    moment = now()
    rates = db.session.execute(select(QueueEvent.kind, QueueEvent.campaign, func.count()).where(
        QueueEvent.workspace_id == workspace_key(), QueueEvent.level == "SENT",
        QueueEvent.stamp >= moment - timedelta(minutes=1)).group_by(QueueEvent.kind, QueueEvent.campaign)).all()
    speed = {(kind, key): count for kind, key, count in rates}
    # Date-stamped telemetry also covers earlier drip steps no longer in the live queue.
    midnight = clock().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    sent_today = db.session.scalar(select(func.count()).select_from(Outcome).where(
        Outcome.workspace_id == workspace_key(), Outcome.created >= midnight,
        Outcome.state.in_(("sent", "accepted"))))
    fields = [j.kind, j.campaign, j.name, j.sender, j.server, j.state, j.steps]
    summary = db.session.execute(select(*fields,func.count(),func.min(j.queued),func.min(j.started),
        func.min(j.scheduled),func.max(j.step),func.sum(j.step-1)).group_by(*fields))
    cards, totals = {}, dict(sent=sent_today, speed=sum(speed.values()))
    for kind, key, name, sender, server, state, steps, count, queued, started, due, step, prior in summary:
        code = f"{kind}:{key}"
        row = cards.setdefault(code,dict(id=code, name=name, sender=sender, server=server, kind=kind,
            total=0, steps=steps, step=0, start=None, next=None, speed=speed.get((kind,key),0),
            sent=0,counts={}))
        row["total"] += count
        row["counts"][state] = row["counts"].get(state,0) + count
        row["sent"] += prior + (count if state == "Sent" else 0)
        totals[state] = totals.get(state,0) + count
        if started or queued:
            row["start"] = min(filter(None,[row["start"],iso(queued or started)]))
        if state in ("Sending","Scheduled","Queued","Paused"):
            row["step"] = max(row["step"],step)
            if due:
                row["next"] = min(filter(None,[row["next"],iso(due)]))
    for row in cards.values():
        counts = row["counts"]
        row["pending"] = sum(counts.get(k,0) for k in ("Scheduled","Queued","Sending","Paused"))
        row["percent"] = int(100*(row["total"]-row["pending"])/row["total"])
    totals["backlog"] = sum(totals.get(k,0) for k in ("Queued","Sending","Scheduled","Paused"))
    return totals, sorted(cards.values(),key=lambda r:(not r["pending"],-r["total"],r["id"]))


def health(jobs):
    j = jobs.c
    # Read worker heartbeats rather than inferring availability from queued contacts.
    import redis
    result = dict(redis=False,workers=None,available=None,broker=None)
    try:
        client = redis.Redis.from_url(current_app.config["REDIS_URL"],socket_connect_timeout=.35,socket_timeout=.45)
        result.update(redis=client.ping(), broker=client.llen("celery"))
        summary = client.get("sendra:status:workers")
        if summary:
            result.update(json.loads(summary))
        else:
            result.update(workers=0, available=0)
    except redis.RedisError:
        pass
    if db.engine.dialect.name == "sqlite":
        def duration(a,b):
            return (func.julianday(a)-func.julianday(b))*86400
    else:
        def duration(a,b):
            return func.extract("epoch",a-b)
    recent = now()-timedelta(hours=1)
    processing, waiting = db.session.execute(select(
        func.avg(duration(j.finished,j.started)).filter(j.started.is_not(None)),
        func.avg(duration(j.started,j.queued)).filter(j.started >= j.queued)
    ).where(j.finished >= recent)).one()
    result.update(processing=float(processing) if processing is not None else None, waiting=float(waiting) if waiting is not None else None, retries=db.session.scalar(
        select(func.count()).where(j.state.in_(("Scheduled","Queued")),j.reason.is_not(None))))
    outcomes = db.session.execute(select(Outcome.server, Outcome.state, func.count()).where(
        Outcome.workspace_id==workspace_key(), Outcome.created >= recent.replace(tzinfo=None)
    ).group_by(Outcome.server, Outcome.state))
    servers = {}
    for name,state,n in outcomes:
        counts = servers.setdefault(name, dict(ok=0, failed=0, pending=0))
        counts["ok" if state in ("accepted","sent") else "pending" if state=="pending" else "failed"] += n
    day = today()
    senders = select(j.sender).distinct()
    accounts = A.query.filter(A.address.in_(senders)).order_by(A.address).all()
    result["servers"] = [dict(sender=a.address,server=server_name(a),used=a.used if a.day==day else 0,
                              limit=a.daily_limit, next=iso(a.next_send), stats=servers.get(server_name(a))) for a in accounts]
    for name,counts in servers.items():
        if not any(server["server"] == name for server in result["servers"]):
            result["servers"].append(dict(server=name, sender="SMTP", stats=counts, limit=None))
    return result


@status_bp.get("/stream")
def stream():
    # Short SSE windows release Gunicorn threads between EventSource reconnects.
    workspace = workspace_key()
    @stream_with_context
    def frames():
        jobs = overview_query()
        totals, campaigns = overview(jobs)
        result = dict(totals=totals,campaigns=campaigns,health=health(jobs),chart=chart(jobs),
                      logs=log_rows(request.args),updated=iso(now()))
        db.session.rollback()
        yield "retry: 4000\nevent: snapshot\ndata: " + json.dumps(result) + "\n\n"
        import redis
        try:
            broker = redis.Redis.from_url(current_app.config["REDIS_URL"],socket_connect_timeout=.25,socket_timeout=.7)
            with broker.pubsub() as channel:
                channel.subscribe("sendra:queue:" + workspace)
                channel.get_message(timeout=.2)
                if channel.get_message(timeout=.4):
                    yield "retry: 800\nevent: change\ndata: {}\n\n"
        except redis.RedisError:
            pass
    return Response(frames(), mimetype="text/event-stream",headers={"Cache-Control":"no-cache, no-store","X-Accel-Buffering":"no"})

def selection(kind, args, action):
    model, key = (D,D.campaign_id) if kind == "campaign" else (E,E.sequence_id)
    jobs = overview_query()
    query = filter_jobs(jobs,args).where(jobs.c.kind == kind, jobs.c.state.in_(ACTIONS[action]))
    if kind == "drip" and action in ("resume","retry","schedule","now"):
        query = query.where(jobs.c.campaign.in_(select(Sequence.id).where(
            Sequence.status.in_(("Active","Paused","Completed")))))
    if kind == "campaign":
        query = query.where(jobs.c.campaign.in_(select(EmailDraft.id).where(
            EmailDraft.workspace_id==workspace_key(), EmailDraft.cancelled.is_(False))))
    return model, key, query.with_only_columns(jobs.c.campaign, jobs.c.person, jobs.c.step,
        jobs.c.queued, jobs.c.attempts, jobs.c.state, maintain_column_froms=True).subquery()


def modify(kind, args, action, stamp, audit):
    model, key, selected = selection(kind, args, action)
    next_state = dict(pause="Paused",cancel="Cancelled").get(action,"Pending" if kind=="drip" else "Queued")
    allowed = {"Pending" if v in ("Scheduled","Queued") and kind=="drip" else
               "Queued" if v=="Scheduled" else v for v in ACTIONS[action]}
    # Recheck state at UPDATE time: a worker may already have claimed a matching key.
    query = db.update(model).where(key == selected.c.campaign, model.contact_id == selected.c.person,
                                  model.status.in_(allowed))
    if kind == "drip":
        query = query.where(model.step == selected.c.step-1)
    else:
        query = query.where(~select(EmailDraft.id).where(EmailDraft.id == key, EmailDraft.cancelled).exists())
    values = dict(status=next_state)
    if action in ("schedule","now","retry"):
        values.update(scheduled_at=stamp, queued_at=now(), finished_at=None, started_at=None, last_error=None)
        if kind == "drip":
            values["due"] = stamp.astimezone(ZoneInfo(DripSettings.timezone_name())).date()
    if action == "cancel":
        values["finished_at"] = now()
    statement = query.values(**values).execution_options(synchronize_session=False)
    if db.engine.dialect.name == "postgresql":
        # Stream UPDATE RETURNING straight into history. No Python list of IDs.
        changed = statement.returning(key.label("campaign"),model.contact_id,model.address).cte()
        insertion = db.insert(QueueEvent.__table__).from_select(
            ["workspace_id","kind","campaign","recipient","level","message","stamp"],
            select(literal(workspace_key()),literal(kind),changed.c.campaign,changed.c.contact_id,
                   literal("ADMIN"),literal(audit+" · ")+changed.c.address,literal(now())))
        logged = insertion.returning(QueueEvent.__table__.c.id).cte()
        count = db.session.scalar(select(func.count()).select_from(logged))
    else:
        changed = db.session.execute(statement.returning(key,model.contact_id,model.address)).all()
        for campaign, person, address in changed:
            db.session.add(QueueEvent(kind=kind,campaign=campaign,recipient=person,level="ADMIN",
                                      message=f"{audit} · {address}"))
        count = len(changed)
    if count and kind == "drip" and action == "resume" and args.get("group"):
        # A sequence paused in the editor retains Pending jobs under its own gate.
        owned = select(Segment.id).where(Segment.workspace_id == workspace_key())
        db.session.execute(db.update(Sequence).where(
            Sequence.id == int(args["group"].split(":")[1]), Sequence.list_id.in_(owned), Sequence.status == "Paused"
        ).values(status="Active",revision=Sequence.revision+1))
    if count and kind == "drip" and action == "retry":
        owner = select(Segment.id).where(Segment.workspace_id==workspace_key())
        db.session.execute(db.update(Sequence).where(Sequence.list_id.in_(owner),Sequence.status=="Completed",
            select(E.contact_id).where(E.sequence_id==Sequence.id,E.status=="Pending").exists()
        ).values(status="Active",revision=Sequence.revision+1))
    return count


@status_bp.post("/actions/<action>")
def action(action):
    if action not in ACTIONS:
        abort(404)
    args = request.form
    if not (args.get("ids") or args.get("group") or args.get("all")=="yes"):
        abort(400)
    stamp = parse_time(args.get("when")) if action == "schedule" else now()
    if action == "schedule" and stamp <= now():
        return jsonify(error="Choose a future time."),400
    if args.get("confirm") != "yes":
        count = 0
        for kind in ("campaign","drip"):
            _,_,matches = selection(kind,args,action)
            count += db.session.scalar(select(func.count()).select_from(matches))
        return jsonify(count=count)
    options = args.get("expected",type=int)
    if not options:
        abort(400)
    from flask import g, session
    actor = getattr(g.get("user"),"id",None) or session.get("user_id","system")
    audit = f"User {actor} · {action}" + (f" · {iso(stamp)}" if action=="schedule" else "")
    try:
        affected = sum(modify(kind,args,action,stamp,audit) for kind in ("campaign","drip"))
        if affected != options:
            db.session.rollback()
            return jsonify(error="Queue changed. Review your selection again."),409
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(error="Recipient already reserved by this send group."),409
    from .queue_data import notify
    notify(workspace_key())
    if action in ("now","resume","retry"):
        try:
            from .modules.emails.delivery import dispatch_scheduled
            dispatch_scheduled.delay()
        except Exception:
            current_app.logger.warning("Scheduled jobs will be picked up by beat")
    return jsonify(affected=affected)


@status_bp.get("/detail")
def detail():
    jobs = overview_query()
    key = request.args.get("key","")
    row = db.session.execute(filter_jobs(jobs,request.args).where(jobs.c.key==key)).mappings().first()
    if not row:
        abort(404)
    history = log_query({}).filter(QueueEvent.kind==row.kind, QueueEvent.campaign==row.campaign,
        db.or_(QueueEvent.recipient==row.person,QueueEvent.recipient.is_(None))).limit(150).all()
    preview = None
    if request.args.get("preview") == "1":
        contact = db.session.get(Contact,row.person)
        try:
            if row.kind == "campaign":
                draft = db.session.get(EmailDraft,row.campaign)
                attrs = db.session.get(SegmentAttributes,row.person)
                raw = message_file(draft,contact,attrs.attributes if attrs else {})
            else:
                sequence = db.session.get(Sequence,row.campaign)
                enrollment = db.session.get(E,(row.campaign,row.person))
                step = min(enrollment.step,len(sequence.steps)-1)
                raw,_ = compose_with_thread(sequence.account,sequence.steps[step],contact,enrollment.thread)
            message = BytesParser(policy=policy.default).parsebytes(raw)
            part = message.get_body(preferencelist=("html","plain"))
            preview = part.get_content() if part else ""
            if part and part.get_content_type()=="text/plain":
                from markupsafe import escape
                preview = "<pre style='white-space:pre-wrap'>" + str(escape(preview)) + "</pre>"
        except (TypeError, ValueError, KeyError, IndexError):
            preview = "<p>Unable to render the current message.</p>"
    if preview:
        preview = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">""" + preview
    return render_template("status_detail.html", row=row_data(row), events=history, preview=preview)
