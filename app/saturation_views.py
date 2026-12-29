"""Workspace-scoped saturation dashboard, CRM decisions and queue actions."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import csv
import io
import json
import math
import time

from flask import Blueprint, Response, abort, current_app, jsonify, render_template, request, stream_with_context
from sqlalchemy import select, func, or_, case, literal, cast
from sqlalchemy.orm import lazyload
from app.extensions import db, workspace_key
from app.modules.contacts.models import Contact, ContactActivity, GlobalSuppression
from app.modules.drip.models import Enrollment, Sequence, SendingAccount
from app.modules.emails.models import CampaignDelivery, EmailDraft
from app.modules.segments.models import Membership, Segment
from app.saturation import (DEFAULTS, LEVELS, CHANNEL, RESPONSES, STOPS, MODES, KINDS, DAY, HOUR,
    Policy, Profile, Event, SaturationService, utc, timeline, lock, feedback, recommend, batch_history,
    groups, next_slot)
from app.queue_data import broker, now, record
from app.send_status import overview_query

saturation = Blueprint("saturation",__name__,url_prefix="/s/saturation")
PAGES = dict(overview="Overview", contacts="Contacts", companies="Companies", conflicts="Campaign conflicts",
             waiting="Waiting list", rules="Saturation rules", history="History")
ACTIVE = ("Queued","Scheduled","Paused")


def service():
    return SaturationService(workspace_key())


def people(key):
    return Contact.query.options(lazyload("*")).filter(Contact.workspace_id==key,Contact.deleted_at.is_(None))


def pending(person=None, until=None):
    j = overview_query().c
    stmt = select(j,(j.kind+":"+cast(j.campaign,db.String)).label("group")).where(j.state.in_(ACTIVE))
    if person:
        stmt = stmt.where(j.person==person)
    if until:
        stmt = stmt.where(or_(j.scheduled==None,j.scheduled<=until), j.state!="Paused")
    return db.session.execute(stmt.order_by(j.scheduled).limit(500)).mappings().all()


def priority(svc, key):
    return KINDS.index(svc.config["priorities"].get(key,"prospecting" if key.startswith("drip:") else "newsletter"))


def iso(value):
    return utc(value).isoformat() if value else None


def parse_time(value):
    stamp = datetime.fromisoformat(value.replace("Z","+00:00"))
    if not stamp.tzinfo:
        raise ValueError("Specify a time zone.")
    return utc(stamp)


def simulate(recipients, draft, segment, scheduled_at, plan, enqueue=False):
    for update in simulation_steps(recipients, draft, segment, scheduled_at, plan, enqueue):
        if "result" in update:
            return update["result"]


def simulation_steps(recipients, draft, segment, scheduled_at, plan, enqueue=False):
    processed = 0
    svc = service()
    if plan not in ("auto","available","spread","delay"):
        abort(400)
    instant = utc(scheduled_at) or now()
    counts, forecast, planned = Counter(),Counter(),{}
    provisional = defaultdict(list)
    campaign = ("drip:" if isinstance(draft,Sequence) else "campaign:")+str(draft.id)
    sender = draft.account.address if isinstance(draft,Sequence) else draft.from_address
    kind = "prospecting" if isinstance(draft,Sequence) else "marketing"
    blocked = []
    for batch in groups(recipients):
        ids = [row[0] for row in batch]
        contacts = people(svc.workspace).filter(Contact.id.in_(ids)).all()
        denied = set(db.session.scalars(select(Contact.id).where(Contact.id.in_(ids),
            Contact.workspace_id==workspace_key(),GlobalSuppression.suppresses_contact())))
        for contact,ctx,events in batch_history(svc,contacts,instant):
            ctx.update(campaign=campaign,seller=sender,kind=kind,segment=segment)
            hard = contact.unsubscribed or contact.subscription_status in ("Blocked","Blacklisted","Spam") or (
                contact.email_status in ("Invalid","Bounced") or contact.id in denied)
            if ctx["company"] and (plan!="auto" or svc.config["mode"]!="monitor"):
                events = sorted(events+provisional[ctx["company"]],key=lambda x:utc(x.stamp))
            result = svc.evaluate(contact,ctx,instant,events,hard=hard)
            if result.due:
                result.due = next_slot(svc,contact,ctx,result,instant)
            category = "blocked" if result.hard else "company" if result.reason.startswith("Company") else (
                "saturated" if result.level>=2 else "resting" if result.reason else "available")
            counts[category]+=1
            if result.reason:
                if len(blocked)<40:
                    blocked.append([contact.email,result.reason,iso(result.due)])
                if enqueue:
                    svc.log(ctx,"review",dict(reason=result.reason,plan=plan,score=result.score),
                            original=instant,due=result.due)
            if result.hard or (result.reason and plan=="available"):
                continue
            slot = instant
            if result.due and (plan in ("delay","spread") or result.action=="delay"):
                slot = result.due
            if plan=="spread":
                slot = max(slot,instant+DAY*(len(planned)%7))
            forecast[str(slot.astimezone(svc.zone).date())]+=1
            if ctx["company"] and (plan!="auto" or svc.config["mode"]!="monitor"):
                provisional[ctx["company"]].append(Event(person=contact.id,stamp=slot,company=ctx["company"],
                    kind=kind,state="reserved",seller=sender,campaign=campaign))
            planned[contact.id] = slot
        processed += len(batch)
        yield dict(processed=processed, total=len(recipients), planned=len(planned))
    if enqueue:
        yield {"result": planned}
        return
    from flask import url_for
    export_url = url_for("saturation.export_holds",draft=draft.id,segment=segment,
                         type=campaign.split(":")[0],at=instant.isoformat())
    yield {"planned_ids": planned.keys(), "result": dict(export_url=export_url if segment else None,counts=counts,total=len(recipients),forecast=forecast,reasons=blocked,
                mode=svc.config["mode"],percent=round(100*counts["available"]/max(1,len(recipients)),1))}


def audience(svc,args):
    query = people(svc.workspace)
    if args.get("segment"):
        query = query.filter(Contact.id.in_(select(Membership.contact_id).where(
            Membership.segment_id==int(args["segment"]))))
    for field in ("campaign","seller","channel","company"):
        if args.get(field):
            query = query.filter(Contact.id.in_(svc.events.with_entities(Event.person).filter(
                getattr(Event,field)==args[field],Event.stamp>=now()-DAY*period(args)).statement))
    if args.get("q") and args["q"].startswith(("domain:","crm:","cnpj:","name:")):
        query = query.filter(Contact.id.in_(svc.events.with_entities(Event.person).filter(
            Event.company==args["q"]).statement))
    elif args.get("q"):
        term = "%"+args["q"][:120]+"%"
        query = query.filter(or_(*(col.ilike(term) for col in (Contact.email,Contact.first_name,Contact.last_name,
            Contact.company_name,Contact.company_domain)),Contact.id==args["q"]))
    return query


def period(args):
    return max(1,min(90,int(args.get("days",30))))


def describe(svc, person, ctx, history, at, hard=None):
    decision = svc.evaluate(person,ctx,at,history,hard)
    own = [x for x in history if x.person==person.id]
    score,sent,streak,pieces = timeline(own,at,svc.config,svc.zone)
    last = utc(sent[-1].stamp) if sent else None
    profile = ctx["profile"]
    return dict(id=person.id,name=person.full_name,email=person.email,company=ctx["company"],
                employer=person.company_name,owner=profile.owner if profile else ctx["seller"],
                score=score,level=decision.level,label=LEVELS[decision.level],blocked=decision.hard,
                reason=decision.reason,due=iso(decision.due),last=iso(last),attempts=streak,
                week=sum(utc(x.stamp)>at-7*DAY for x in sent),pieces=pieces)


def metrics(svc,args,force=False):
    at = now()
    base = audience(svc,args)
    total = base.count()
    start = at-period(args)*DAY
    stats, distribution, trend, heat, projection = Counter(),Counter(),Counter(),Counter(),Counter()
    groups_by = {field:Counter() for field in ("channel","campaign","seller","volume")}
    companies = set()
    history = svc.events.filter(Event.stamp>=min(start,at-60*DAY))
    if any(args.get(k) for k in ("segment","q","company","campaign","channel","seller")):
        history = history.filter(Event.person.in_(base.with_entities(Contact.id).statement))
    for name in ("channel","campaign","seller","company"):
        if args.get(name):
            history = history.filter(getattr(Event,name)==args[name])
    weeks = [Counter(),Counter()]
    today = at.astimezone(svc.zone).replace(hour=0,minute=0,second=0,microsecond=0)
    for item in history.order_by(Event.person,Event.stamp).yield_per(1000):
        stamp = utc(item.stamp)
        if stamp>=at-14*DAY:
            week = weeks[int(stamp<at-7*DAY)]
            if item.state in ("delay","pause","block"):
                week["avoided"]+=1
            if item.state=="delay":
                week["moved"]+=1
            if item.state=="sent" or item.kind in ("conversion","unsubscribe") or item.state=="response":
                week["replies" if item.state=="response" and item.kind!="conversion" else item.kind
                     if item.kind in ("conversion","unsubscribe") else "sent"]+=1
        if item.state in ("pause","delay","block"):
            if stamp>=today:
                stats["prevented"]+=1
            if stamp>=start and item.state=="delay":
                stats["moved"]+=1
        if item.state=="sent" and stamp>=start:
            for field in ("channel","campaign","seller"):
                groups_by[field][getattr(item,field) or "Unassigned"]+=1
            groups_by["volume"][item.person]+=1
            local = stamp.astimezone(svc.zone)
            heat[str(local.weekday())+"-"+str(local.hour)]+=1

    # Only contacts with pressure in the scoring window need a timeline.
    active = base.filter(Contact.id.in_(history.with_entities(Event.person).statement))
    if force:
        db.session.execute(db.update(Profile).where(Profile.workspace_id==svc.workspace,Profile.score>0,
            ~Profile.person.in_(history.with_entities(Event.person).statement)).values(score=0))
    for batch in groups(active.order_by(Contact.id).yield_per(400)):
        for person,ctx,events in batch_history(svc,batch,at):
            own = [x for x in events if x.person==person.id]
            score, sent, streak, pieces = timeline(own,at,svc.config,svc.zone)
            level = max(i for i,t in enumerate(svc.config["thresholds"]) if score>=t)
            distribution[level]+=1
            stats["score"]+=score
            stats["active"]+=1
            if force and (score or ctx["profile"]) and (not ctx["profile"] or ctx["profile"].score!=score):
                db.session.execute(db.update(Profile).where(Profile.workspace_id==svc.workspace,
                    Profile.person==person.id).values(score=score))
                if not ctx["profile"]:
                    db.session.add(Profile(workspace_id=svc.workspace,person=person.id,score=score))
            decision = svc.evaluate(person,ctx,at,events,False)
            if decision.due and decision.due<=at+DAY:
                stats["tomorrow"]+=1
            if decision.reason.startswith("Company") or level>=2 and ctx["company"]:
                companies.add(ctx["company"])
            if not decision.due and not decision.hard:
                stats["available"]+=1
            if level==1:
                stats["watch"]+=1
            if level==2:
                stats["paused"]+=1
            if level>=3 or decision.hard:
                stats["suspended"]+=1
            for day in range(30):
                trend[day]+=timeline(own,at-day*DAY,svc.config,svc.zone)[0]
            for day in range(1,8):
                projection[day]+=timeline(own,at+day*DAY,svc.config,svc.zone)[0]
    inactive = total-stats["active"]
    distribution[0]+=inactive
    stats.update(dict(total=total,companies=len(companies),mean=round(stats["score"]/max(1,total),2)))
    inactive_scope = base.filter(~Contact.id.in_(history.with_entities(Event.person).statement))
    restricted = or_(GlobalSuppression.suppresses_contact(), Contact.subscription_status.in_(
        ("Blocked","Blacklisted","Spam","Unsubscribed","Manually Unsubscribed")),
        Contact.email_status.in_(("Invalid","Bounced")),Contact.id.in_(select(Profile.person).where(
            Profile.workspace_id==svc.workspace,or_(Profile.blocked.is_not(None),Profile.hold>at))))
    blocked = inactive_scope.filter(restricted).count()
    stats["available"]+=inactive-blocked
    stats["suspended"]+=blocked
    for week in weeks:
        for name in ("replies","conversion","unsubscribe"):
            week[name+"_rate"] = round(100*week[name]/week["sent"],2) if week["sent"] else None
    return dict(stats=stats,levels=[distribution[i] for i in range(5)],heat=heat,weeks=weeks,
        trend={str((at-i*DAY).date()):round(trend[i]/max(1,total),2) for i in reversed(range(30))},
        forecast={str((at+i*DAY).date()):round(projection[i]/max(1,total),2) for i in range(1,8)},
        series={k:dict(v.most_common(12)) for k,v in groups_by.items()},stamp=at.isoformat())


def invalidate(workspace):
    if current_app.testing:
        return
    try:
        broker().incr("sendra:pressure-version:"+workspace)
    except Exception:
        current_app.logger.info("Pressure cache offline")


def summary(svc,args,force=False):
    import hashlib
    digest = hashlib.sha256(json.dumps(dict(args),sort_keys=True).encode()).hexdigest()
    key = "sendra:pressure:"+svc.workspace+":"+digest
    if not current_app.testing:
        try:
            key+=":"+str(broker().get("sendra:pressure-version:"+svc.workspace) or 0)
        except Exception:
            pass
    if not force and not current_app.testing:
        try:
            cached = broker().get(key)
            if cached:
                return json.loads(cached)
        except Exception:
            pass
    result = metrics(svc,args,force)
    if force:
        db.session.commit()
    if not current_app.testing:
        try:
            broker().setex(key,320 if force else 20,json.dumps(result))
        except Exception:
            current_app.logger.warning("Saturation cache unavailable")
    return result


@saturation.get("")
@saturation.get("/<tab>")
def page(tab="overview"):
    if tab not in PAGES:
        abort(404)
    svc = service()
    return render_template("saturation.html",active="settings",title="Saturation",tab=tab,
        saturation_pages=PAGES,levels=LEVELS,kinds=KINDS, channels=CHANNEL, responses=sorted(RESPONSES),
        modes=MODES,config_data=svc.config,segments=Segment.query.filter_by(workspace_id=svc.workspace).order_by(Segment.name).all())


@saturation.get("/live/events")
def live():
    key = workspace_key()
    @stream_with_context
    def feed():
        for _ in range(5):
            seq = db.session.scalar(select(func.max(Event.id)).where(Event.workspace_id==key))
            db.session.remove()
            yield "retry: 4000\ndata: "+str(seq or 0)+"\n\n"
            if current_app.testing:
                return
            time.sleep(4)
    return Response(feed(),mimetype="text/event-stream",headers={"X-Accel-Buffering":"no","Cache-Control":"no-store"})


@saturation.get("/data/overview")
def overview():
    return jsonify(summary(service(),request.args))


@saturation.get("/data/lookup")
def lookup():
    svc = service()
    ids = request.args.getlist("id")[:500]
    rows = people(svc.workspace).filter(Contact.id.in_(ids)).all()
    return jsonify({person.id:timeline([e for e in history if e.person==person.id],now(),svc.config,svc.zone)[0]
        for person,ctx,history in batch_history(svc,rows,now())})


def filtered(svc):
    args = request.args
    q = audience(svc,args)
    scope = svc.events.filter(Event.stamp>now()-30*DAY)
    if args.get("level") and args["level"] not in ("0","1","2","3","4"):
        abort(400)
    if args.get("level"):
        # Use the indexed worker snapshot for global sort and level filters.
        low, high = int(args["level"]),int(args["level"])+1
        q = q.outerjoin(Profile,db.and_(Profile.person==Contact.id,Profile.workspace_id==svc.workspace))
        q = q.filter(func.coalesce(Profile.score,0)>=svc.config["thresholds"][low],
                     func.coalesce(Profile.score,0)<(svc.config["thresholds"]+[101])[high])
    if args.get("stage"):
        q = q.filter(Contact.lifecycle_status==args["stage"])
    if args.get("sort")=="score":
        if not args.get("level"):
            q = q.outerjoin(Profile,db.and_(Profile.person==Contact.id,Profile.workspace_id==svc.workspace))
        q = q.order_by(func.coalesce(Profile.score,0).desc())
    elif args.get("sort")=="week":
        counts = scope.filter(Event.state=="sent",Event.stamp>=now()-7*DAY).with_entities(
            Event.person,func.count().label("n")).group_by(Event.person).subquery()
        q = q.outerjoin(counts,counts.c.person==Contact.id).order_by(func.coalesce(counts.c.n,0).desc())
    else:
        q = q.order_by(Contact.email)
    return q.order_by(Contact.id)


def page_num():
    return max(1,request.args.get("page",1,type=int))


@saturation.get("/data/contacts")
def contacts():
    svc,at = service(),now()
    q = filtered(svc)
    batch = q.limit(30).offset((page_num()-1)*30).all()
    rows = []
    for person,ctx,events in batch_history(svc,batch,at):
        row = describe(svc,person,ctx,events,at)
        row.pop("pieces")
        rows.append(row)
    return jsonify(rows=rows,total=q.count())


@saturation.get("/data/companies")
def companies():
    svc = service()
    q = svc.events.filter(Event.company!=None,Event.stamp>now()-30*DAY,
        Event.person.in_(audience(svc,request.args).with_entities(Contact.id).statement))
    recent = db.and_(Event.state=="sent", Event.stamp>now()-7*DAY)
    result = q.with_entities(Event.company,func.count(db.distinct(Event.person)).filter(recent),
        func.count().filter(recent),func.count(db.distinct(Event.seller)).filter(recent),
        func.count(db.distinct(Event.campaign)).filter(recent),func.count().filter(Event.kind=="negative"),
        func.max(Event.stamp).filter(Event.state=="sent"),func.max(Profile.score)).outerjoin(
            Profile,db.and_(Event.person==Profile.person,Profile.workspace_id==svc.workspace)
        ).group_by(Event.company).order_by(func.count().filter(recent).desc(),Event.company)
    rows = []
    for key,staff,sends,sellers,flows,neg,last,maximum in result.limit(30).offset((page_num()-1)*30):
        limits = svc.config["limits"]
        score = min(100,round(max(maximum or 0,100*staff/limits["employees"],100*sends/limits["company_week"])+
            neg*svc.config["points"]["negative"]))
        rows.append([key,staff,sends,sellers,flows,neg,iso(last),score])
    return jsonify(rows=rows,total=result.count())


def log_row(e):
    return dict(id=e.id,person=e.person,time=iso(e.stamp),kind=e.kind,state=e.state,detail=e.detail,
        company=e.company,campaign=e.campaign,channel=e.channel,seller=e.seller,due=iso(e.due),original=iso(e.original))


@saturation.get("/data/history")
def history():
    svc = service()
    q = svc.events.filter(Event.person.in_(audience(svc,request.args).with_entities(Contact.id).statement),
                          Event.stamp>=now()-period(request.args)*DAY)
    if not any(request.args.get(k) for k in ("q","segment","campaign","company","channel","seller")):
        q = svc.events.filter(Event.stamp>=now()-period(request.args)*DAY)
    if request.args.get("state"):
        q = q.filter(Event.state==request.args["state"])
    return jsonify(rows=[log_row(x) for x in q.order_by(Event.id.desc()).offset(30*(page_num()-1)).limit(30)],
                   total=q.count())


@saturation.get("/data/person/<key>")
def individual(key):
    svc,at = service(),now()
    contact = people(svc.workspace).filter_by(id=key).first_or_404()
    ctx = svc.context(contact)
    history = svc.events.filter_by(person=key).order_by(Event.stamp.desc(),Event.id.desc()).limit(500).all()[::-1]
    row = describe(svc,contact,ctx,svc.history(ctx,at),at)
    future = pending(person=key)
    row["future"] = [dict(name=x.name,when=iso(x.scheduled),key=x.key,status=x.state) for x in future]
    row["history"] = [log_row(x) for x in reversed(history)]
    row["past"] = {str((at-i*DAY).date()):timeline(history,at-i*DAY,svc.config,svc.zone)[0] for i in reversed(range(30))}
    projection = history + [Event(state="reserved",kind="prospecting" if x.kind=="drip" else "marketing",
        stamp=max(at,utc(x.scheduled or at)),seller=x.sender) for x in future if x.state!="Paused"]
    projection.sort(key=lambda e:utc(e.stamp))
    row["forecast"] = [timeline(projection,at+i*DAY,svc.config,svc.zone)[0] for i in range(1,8)]
    row["advice"] = recommend(history,at,svc)
    row['advice']['method'] = "Rules and historical estimates"
    row['advice']['wait_days'] = math.ceil(max(0,((at if not row['due'] else parse_time(row['due']))-at)/DAY))
    return jsonify(row)


def queue_rows(svc):
    jobs = overview_query().c
    group = jobs.kind+":"+cast(jobs.campaign,db.String)
    q = select(jobs,group.label("group")).where(jobs.state.in_(ACTIVE),
        jobs.person.in_(audience(svc,request.args).with_entities(Contact.id).statement))
    if request.args.get("person"):
        q = q.where(jobs.person==request.args["person"])
    if request.args.get("campaign"):
        q = q.where(group==request.args["campaign"])
    return q


@saturation.get("/data/<tab>")
def queue(tab):
    if tab not in ("conflicts","waiting"):
        abort(404)
    svc,at = service(),now()
    stmt = queue_rows(svc)
    if tab=="waiting":
        stmt = stmt.where(or_(stmt.selected_columns.reason.like("Saturation%"),stmt.selected_columns.state=="Paused"))
    else:
        stmt = stmt.where(stmt.selected_columns.state!="Paused",
                          or_(stmt.selected_columns.scheduled==None,stmt.selected_columns.scheduled<=at+2*DAY))
        sub = stmt.subquery()
        collisions = select(sub.c.person).group_by(sub.c.person).having(func.count()>1)
        stmt = stmt.where(stmt.selected_columns.person.in_(collisions))
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = []
    for x in db.session.execute(stmt.order_by(stmt.selected_columns.person,stmt.selected_columns.scheduled)
                                .offset(30*(page_num()-1)).limit(30)).mappings():
        contact = people(svc.workspace).filter_by(id=x.person).first()
        if not contact:
            continue
        ctx = svc.context(contact,campaign=x.group,seller=x.sender)
        events = svc.history(ctx,at)
        result = svc.evaluate(contact,ctx,at,events)
        order = sorted(pending(person=x.person,until=at+2*DAY),key=lambda y:(priority(svc,y.group),utc(y.scheduled) or at,y.key))
        base = max(utc(x.scheduled) or at,at)
        due = max(result.due or base,base)
        other = next((y for y in order if y.key!=x.key),None)
        if order and order[0].key!=x.key:
            index = next((i for i,y in enumerate(order) if y.key==x.key),1)
            due = max(due,max(at,utc(order[0].scheduled) or at)+svc.limits(ctx)["interval"]*HOUR*index)
        last = svc.events.filter(Event.person==x.person,Event.campaign==x.group,
            Event.state.in_(("delay","pause","manual"))).order_by(Event.id.desc()).first()
        predicted = svc.evaluate(contact,ctx,due,events)
        rows.append(dict(key=x.key,id=x.person,email=x.email,name=contact.full_name,company=ctx["company"],
            campaign=x.name,channel="Email",original=iso(last.original if last else x.scheduled),due=iso(due),
            score=result.score,predicted=predicted.score,reason=result.reason or x.reason,
            other=other.name if other else "",gap=round(abs((utc(other.scheduled) or at)-base)/HOUR,1) if other else 0,
            count=len(order),campaigns=len({y.group for y in order}),priority=priority(svc,x.group),
            first=bool(order and order[0].key==x.key),status=x.state))
    return jsonify(rows=rows,total=total)


def job_for(svc, key, person):
    kind, number, recipient = key.split(":",2)
    if recipient!=person or kind not in ("campaign","drip"):
        abort(400)
    job = db.session.get(CampaignDelivery if kind=="campaign" else Enrollment,(int(number),recipient),
                         with_for_update=True,populate_existing=True)
    if not job or job.status not in ("Paused","Queued","Pending"):
        abort(409)
    if kind=="campaign":
        draft = db.session.get(EmailDraft,int(number))
        if not draft or draft.workspace_id!=svc.workspace or not draft.is_campaign or draft.cancelled:
            abort(404)
    else:
        seq = db.session.get(Sequence,int(number))
        if not seq or not Segment.query.filter_by(id=seq.list_id,workspace_id=svc.workspace).first():
            abort(404)
    return job


def change_job(svc, contact, key, action, due=None):
    job = job_for(svc,key,contact.id)
    drip = isinstance(job,Enrollment)
    old = job.scheduled_at
    if action=="cancel":
        job.status = "Skipped" if drip else "Cancelled"
        job.finished_at = now()
    elif action=="pause":
        job.status = "Paused"
    elif action=="schedule":
        if not due or due<=now():
            abort(400)
        job.status = "Pending" if drip else "Queued"
        job.scheduled_at = due
        if drip:
            job.due = due.astimezone(svc.zone).date()
    else:
        abort(400)
    job.last_error = "Saturation · "+action
    record(svc.workspace,job,"PRESSURE",action)
    svc.log(svc.context(contact,campaign=key.rsplit(":",1)[0]),"manual",
            dict(reason=action,operator=actor()),due=due,original=old)


def actor():
    from flask import g
    return str(getattr(g.get("user"),"id","workspace"))


@saturation.post("/manage")
def manage():
    body = request.get_json()
    svc,at = service(),now()
    ids = body.get("ids")
    if not isinstance(ids,list) or not 1<=len(ids)<=500 or not all(isinstance(i,str) for i in ids):
        abort(400)
    contacts = people(svc.workspace).filter(Contact.id.in_(ids)).order_by(Contact.id).all()
    if len(contacts)!=len(set(ids)):
        abort(404)
    action = body["action"]
    if body.get("key") and len(ids)!=1:
        abort(400)
    value = str(body.get("value","")).strip()[:300]
    if action in CHANNEL and (not body.get("nonce") or len(str(body["nonce"]))>80):
        abort(400)
    affected = 0
    for person in contacts:
        if body.get("key"):
            due = parse_time(value) if action=="schedule" else None
            change_job(svc,person,body["key"],action,due)
            continue
        if action in ("cancel","schedule","resolve"):
            pending_jobs = sorted(pending(person=person.id,until=at+2*DAY if action=="resolve" else None),
                                  key=lambda x:(priority(svc,x.group),utc(x.scheduled) or at,x.key))
            if action=="resolve" and len(pending_jobs)>1:
                base = max(at,utc(pending_jobs[0].scheduled) or at)
                for i,job in enumerate(pending_jobs[1:],1):
                    gap = svc.limits(svc.context(person,campaign=job.group,seller=job.sender))["interval"]
                    base = max(base+gap*HOUR,utc(job.scheduled) or at)
                    change_job(svc,person,job.key,"schedule",base)
            elif action!="resolve":
                for job in pending_jobs:
                    change_job(svc,person,job.key,action,parse_time(value) if action=="schedule" else None)
            continue
        if action in CHANNEL or action in RESPONSES or action in STOPS:
            ctx = svc.context(person,kind=action,seller=value)
            if action in CHANNEL:
                decision = svc.reserve(person,"crm:"+str(body.get("nonce",""))+":"+person.id,kind=action,seller=value)
                if decision.allowed:
                    svc.complete(decision.token,True)
                    db.session.add(ContactActivity(contact_id=person.id,type=action+"_sent",source="CRM",
                        description=ctx["channel"]+" · "+action))
                else:
                    affected += 1
            else:
                feedback(person.id,action,workspace=svc.workspace,detail=dict(operator=actor()))
            continue
        lock(svc.workspace,person.id)
        ctx = svc.context(person)
        profile = ctx["profile"] or Profile(workspace_id=svc.workspace,person=person.id)
        if action=="owner":
            profile.owner = value
        elif action in ("hold","suspend"):
            profile.hold = parse_time(value)
            if profile.hold<=at:
                abort(400)
        elif action=="resume":
            profile.hold = None
        else:
            abort(400)
        db.session.add(profile)
        svc.log(ctx,"manual",dict(reason=action,operator=actor(),value=value))
    db.session.commit()
    invalidate(svc.workspace)
    return jsonify(updated=len(contacts),message=f"{affected} interaction(s) blocked or deferred." if affected else "")


def validate(config):
    if set(config)!=set(DEFAULTS) or config["mode"] not in MODES:
        raise ValueError("Invalid mode or settings.")
    def numeric(values,low=1,high=10000):
        if not all(type(i)==int and low<=i<=high for i in values):
            raise ValueError("Invalid numeric limits.")
    for field in ("limits","points"):
        if set(config[field])!=set(DEFAULTS[field]):
            raise ValueError("Missing settings.")
    numeric(config["limits"].values())
    numeric(config["points"].values(),-100,100)
    thresholds = config["thresholds"]
    numeric(thresholds,0,100)
    numeric(config["hours"],0)
    if len(thresholds)!=5 or sorted(set(thresholds))!=thresholds or thresholds[0]!=0 or len(config["hours"])!=5:
        raise ValueError("Review thresholds and pause durations.")
    prev,weight = 0,100
    for day,pct in config["weights"]:
        numeric([day],1,30)
        numeric([pct],0,100)
        if day<=prev or pct>weight:
            raise ValueError("Recovery must be gradual.")
        prev,weight=day,pct
    if (prev,weight)!=(30,0):
        raise ValueError("Recovery must end at 30 days and 0%.")
    for rule in config["rules"]:
        if rule["field"] not in ("channel","campaign","segment","seller","company","stage","kind"):
            raise ValueError("Invalid scope.")
        if not isinstance(rule["value"],str) or not rule["value"] or (
                rule["field"]=="segment" and not rule["value"].isdigit()):
            raise ValueError("Check the rule value.")
        if not rule["limits"].keys()<=DEFAULTS["limits"].keys():
            raise ValueError("Invalid rule.")
        numeric(rule["limits"].values())
    for key,limits in config["sizes"].items():
        if not limits.keys()<=DEFAULTS["limits"].keys():
            raise ValueError("Invalid size.")
        numeric(limits.values())
    if any(v not in KINDS for v in config["priorities"].values()):
        raise ValueError("Invalid priority.")


@saturation.post("/policy")
def policy():
    svc = service()
    data = request.get_json()
    if not isinstance(data,dict):
        abort(400)
    if set(data)=={"mode"}:
        data = {**svc.config,**data}
    cutoff = svc.config.get("cutoff")
    data.pop("cutoff",None)
    validate(data)
    if cutoff:
        data["cutoff"]=cutoff
    db.session.merge(Policy(workspace_id=svc.workspace,settings=data))
    svc.log(dict(person="settings",company=None,campaign="",channel="CRM",kind="rules",seller=actor()),
            "policy",dict(operator=actor(),before=svc.config,after=data))
    db.session.commit()
    invalidate(svc.workspace)
    return jsonify(saved=True)


@saturation.errorhandler(ValueError)
@saturation.errorhandler(KeyError)
@saturation.errorhandler(TypeError)
def invalid(error):
    db.session.rollback()
    return jsonify(error="Review your selection, dates and rule values."),400


def csv_rows(headers, rows, filename):
    def stream():
        buf = io.StringIO()
        writer = csv.writer(buf)
        def line(row):
            buf.seek(0)
            buf.truncate()
            values = [str(v) if v is not None else "" for v in row]
            writer.writerow(["'"+x if x.lstrip().startswith(("=","-","+","@")) else x for x in values])
            return buf.getvalue()
        yield "\ufeff"+line(headers)
        for row in rows:
            yield line(row)
    return Response(stream_with_context(stream()),content_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":'attachment; filename="'+filename+'.csv"'})


@saturation.get("/export")
def export():
    svc,at = service(),now()
    def rows():
        for batch in groups(filtered(svc).yield_per(400)):
            for person,ctx,history in batch_history(svc,batch,at):
                row = describe(svc,person,ctx,history,at)
                yield [row[k] for k in ("name","email","company","score","label","week","last","due","reason","owner")]
    return csv_rows(["Name","Email","Company","Saturation","Level","Sends 7d","Last","Next","Reason","Owner"],
                    rows(),"saturation")


@saturation.get("/export-holds")
def export_holds():
    from app.modules.drip.routes import workspace_sequences
    svc = service()
    key = request.args.get("draft",type=int)
    segment = Segment.query.filter_by(id=request.args.get("segment",type=int),workspace_id=svc.workspace).first_or_404()
    if request.args.get("type")=="drip":
        draft = workspace_sequences().filter_by(id=key,list_id=segment.id).first_or_404()
        sender = draft.account.address
        people_ids = db.session.execute(select(Membership.contact_id).where(Membership.segment_id==segment.id))
    else:
        draft = EmailDraft.query.filter_by(id=key,workspace_id=svc.workspace,is_campaign=True).first_or_404()
        sender = draft.from_address
        people_ids = db.session.execute(select(Membership.contact_id).where(Membership.segment_id==segment.id))
    campaign = request.args["type"]+":"+str(key)
    at = parse_time(request.args["at"])
    def rows():
        for part in groups(people_ids):
            batch = people(svc.workspace).filter(Contact.id.in_([x[0] for x in part])).all()
            for person,ctx,history in batch_history(svc,batch,at):
                ctx.update(campaign=campaign,seller=sender,segment=segment.id)
                decision = svc.evaluate(person,ctx,at,history)
                if decision.reason:
                    yield [person.email,decision.score,decision.reason,iso(decision.due)]
    return csv_rows(["Email","Saturation","Reason","Next"],rows(),"held-recipients")
