"""Commercial pressure ledger and admission policy shared by Sendra workers."""
import hashlib
import re
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import event, select, text

from app.extensions import db
from app.modules.contacts.company_sync import ignored_company_domain, workspace_domains
from app.modules.contacts.models import Contact, GlobalSuppression
from app.modules.drip.models import DripSettings
from app.modules.segments.models import Membership, SegmentAttributes
from app.queue_data import now

POINTS = dict(marketing=5, prospecting=10, followup=8, whatsapp=15, call=15, sms=12,
              linkedin=10, same_day=20, new_seller=20, unanswered=15, negative=40,
              positive=-20, proposal=-25, meeting=-30, reply=0, conversion=0)
CHANNEL = dict(marketing="Email", prospecting="Email", followup="Email",
               whatsapp="WhatsApp", call="Phone", sms="SMS", linkedin="LinkedIn")
RESPONSES = {"negative", "positive", "proposal", "meeting", "reply", "conversion"}
STOPS = {"unsubscribe", "spam", "stop", "suppression"}
LIMITS = dict(day=1, week=3, month=8, interval=48, campaigns=1, sellers=1,
              employees=3, company_week=10, attempts=4, rest=30)
DEFAULTS = dict(mode="monitor", points=POINTS, limits=LIMITS, thresholds=[0,30,60,80,100],
                hours=[0,24,72,168,360], weights=[[1,100],[2,90],[3,80],[5,65],[7,50],[15,25],[30,0]],
                rules=[], priorities={}, sizes={})
LEVELS = ["Available", "Attention", "Saturated", "Critical", "Limit reached"]
KINDS = ["requested", "proposal", "negotiation", "nurture", "prospecting", "newsletter", "promotion"]
MODES = ["monitor", "prevent", "smart"]
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


class Policy(db.Model):
    __tablename__ = "saturation_policy"
    workspace_id = db.Column(db.String(36), primary_key=True)
    settings = db.Column(db.JSON, nullable=False)


class Profile(db.Model):
    __tablename__ = "saturation_profiles"
    workspace_id = db.Column(db.String(36), primary_key=True)
    person = db.Column(db.String(36), primary_key=True)
    owner = db.Column(db.String(320))
    score = db.Column(db.Integer,nullable=False,default=0,server_default="0")
    __table_args__ = (db.Index("ix_saturation_score","workspace_id","score"),)
    hold = db.Column(db.DateTime(timezone=True))
    blocked = db.Column(db.String(80))


class Event(db.Model):
    __tablename__ = "saturation_events"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False)
    person = db.Column(db.String(36), nullable=False)
    company = db.Column(db.String(320))
    campaign = db.Column(db.String(160))
    seller = db.Column(db.String(320))
    channel = db.Column(db.String(36))
    kind = db.Column(db.String(36), nullable=False)
    state = db.Column(db.String(24), nullable=False)
    stamp = db.Column(db.DateTime(timezone=True), nullable=False, default=now)
    due = db.Column(db.DateTime(timezone=True))
    original = db.Column(db.DateTime(timezone=True))
    token = db.Column(db.String(160))
    detail = db.Column(db.JSON, nullable=False, default=dict)
    __table_args__ = (
        db.UniqueConstraint("workspace_id", "token", name="uq_pressure_token"),
        db.Index("ix_pressure_person", "workspace_id", "person", "stamp"),
        db.Index("ix_pressure_company", "workspace_id", "company", "stamp"),
        db.Index("ix_pressure_state", "workspace_id", "state", "stamp"),
        db.Index("ix_pressure_campaign", "workspace_id", "campaign", "stamp"),
    )


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value and not value.tzinfo else value


def weight(age, curve):
    if age < 0:
        return 0
    if age <= curve[0][0]:
        return curve[0][1] / 100
    for (a, p), (b, q) in zip(curve, curve[1:]):
        if age <= b:
            return (p + (q-p)*(age-a)/(b-a)) / 100
    return 0


def identity(contact, attrs, ignored):
    cnpj = re.sub(r"\D", "", str(attrs.get("cnpj") or attrs.get("CNPJ") or ""))
    if len(cnpj) == 14:
        return "cnpj:" + cnpj
    if attrs.get("company_id"):
        return "crm:" + str(attrs["company_id"])[:250]
    for domain in (contact.business_domain or "", (contact.email or "").rpartition("@")[2].lower().rstrip(".")):
        if "." in domain and not ignored_company_domain(domain, ignored) and not ignored_company_domain(domain):
            return "domain:" + domain
    name = (contact.company_name or "").strip().lower()
    return "name:" + name if name else None


def lock(workspace, key):
    if db.engine.dialect.name == "postgresql":
        db.session.execute(text("select pg_advisory_xact_lock(hashtextextended(:key, 1))"),
                           {"key": workspace + ":" + key})


def admission_locks(workspace, person, company):
    # The lease coalesces bursts at the broker. PostgreSQL remains authoritative
    # when Redis is down, the lease expires or the process exits before commit.
    keys = [company,person] if company else [person]
    leases = []
    if db.engine.dialect.name=="postgresql":
        try:
            cache = broker()
            for key in keys:
                lease = cache.lock("pressure:admit:"+workspace+":"+key,timeout=10,blocking_timeout=.1)
                if lease.acquire():
                    leases.append(lease)
        except Exception:
            pass
    try:
        for key in keys:
            lock(workspace,key)
    finally:
        for lease in reversed(leases):
            try:
                lease.release()
            except Exception:
                pass


def timeline(events, at, config, zone):
    """Apply one base weight per interaction. Recompute penalties after rule edits."""
    sent, pieces, streak = [], [], 0
    for item in events:
        stamp = utc(item.stamp)
        if item.state not in ("sent", "reserved", "response", "uncertain") or not at-30*DAY < stamp <= at:
            continue
        kinds = [item.kind]
        if item.kind in CHANNEL:
            streak += 1
            if sent and utc(sent[-1].stamp).astimezone(zone).date() == stamp.astimezone(zone).date():
                kinds.append("same_day")
            if item.seller and any(x.seller and x.seller != item.seller and
                                   stamp-utc(x.stamp) < DAY for x in reversed(sent)):
                kinds.append("new_seller")
            if streak == 3:
                kinds.append("unanswered")
            sent.append(item)
        elif item.kind in RESPONSES:
            streak = 0
        else:
            continue
        values = {k:config["points"][k] for k in kinds}
        remaining = weight((at-stamp)/DAY, config["weights"])
        pieces.append(dict(time=stamp.isoformat(), points=values, weight=round(remaining,4),
                           contribution=round(sum(values.values())*remaining, 3)))
    return min(100,max(0,round(sum(x["contribution"] for x in pieces)))), sent, streak, pieces


@dataclass
class Decision:
    score: int
    level: int
    reason: str = ""
    due: datetime = None
    hard: bool = False
    action: str = "allow"
    token: str = ""

    @property
    def allowed(self):
        return self.action == "allow"


class SaturationService:
    def __init__(self, workspace):
        self.workspace = workspace
        row = db.session.get(Policy, workspace)
        self.config = row.settings if row else DEFAULTS
        self.zone = ZoneInfo(DripSettings.timezone_name())
        self.ignored = workspace_domains(workspace)
        self.events = Event.query.filter_by(workspace_id=workspace)

    def context(self, contact, campaign="", seller="", kind="marketing", channel=None, segment=None):
        if contact.workspace_id != self.workspace:
            raise ValueError("Workspace mismatch")
        self.people = getattr(self, "people", {})
        if contact.id in self.people:
            row, profile = self.people[contact.id]
        else:
            row = db.session.get(SegmentAttributes, contact.id)
            profile = db.session.get(Profile, (self.workspace,contact.id))
        attrs = row.attributes if row else {}
        company = identity(contact, attrs, self.ignored)
        if not isinstance(seller,str) or len(seller)>320:
            raise ValueError("Invalid owner")
        return dict(person=contact.id, company=company, profile=profile, campaign=campaign,
                    channel=channel or CHANNEL.get(kind, "CRM"), kind=kind, segment=segment,
                    seller=seller or (profile.owner if profile else None) or attrs.get("owner") or "",
                    stage=contact.lifecycle_status, size=str(attrs.get("company_size") or attrs.get("employees") or ""))

    def limits(self, ctx):
        limits = self.config["limits"].copy()
        if ctx["size"] in self.config["sizes"]:
            limits.update(self.config["sizes"][ctx["size"]])
        for rule in self.config["rules"]:
            field, value = rule["field"], rule["value"]
            if field == "segment":
                from app.modules.segments.models import Segment
                matches = db.session.scalar(select(Membership.contact_id).join(
                    Segment, Membership.segment_id==Segment.id).where(Segment.id==int(value),
                    Segment.workspace_id==self.workspace, Membership.contact_id==ctx["person"]))
            else:
                matches = str(ctx[field]).casefold() == value.casefold()
            if matches:
                for key, limit in rule["limits"].items():
                    limits[key] = (max if key in ("interval","rest") else min)(limit, limits[key])
        return limits

    def history(self, ctx, at):
        scope = Event.person == ctx["person"]
        if ctx["company"]:
            scope |= Event.company == ctx["company"]
        return self.events.filter(scope, Event.stamp > at-30*DAY, Event.stamp <= at,
            Event.state.in_(("reserved","sent","response","uncertain"))).order_by(Event.stamp,Event.id).all()

    def evaluate(self, contact, ctx, at, events=None, hard=None):
        events = self.history(ctx, at) if events is None else events
        own = [x for x in events if x.person == contact.id]
        score, sent, streak, pieces = timeline(own, at, self.config, self.zone)
        level = max(i for i, threshold in enumerate(self.config["thresholds"]) if score >= threshold)
        decision = Decision(score,level)
        profile = ctx["profile"]
        if hard is None:
            hard = (contact.deleted_at or contact.unsubscribed or
                    contact.subscription_status in ("Blocked","Blacklisted","Spam") or
                    contact.email_status in ("Invalid","Bounced") or GlobalSuppression.matches(contact.email))
        if hard or (profile and profile.blocked):
            decision.reason = profile.blocked if profile and profile.blocked else "Blocked or unsubscribed"
            decision.hard = True
            decision.action = "block"
            return decision
        if ctx["kind"]=="transactional":
            return decision
        limits = self.limits(ctx)
        delays = []
        def wait(until, reason):
            if until and until > at:
                delays.append((until, reason))
        if profile:
            wait(utc(profile.hold), "Manual pause")
        if pieces and level:
            wait(datetime.fromisoformat(pieces[-1]["time"]) + self.config["hours"][level]*HOUR, LEVELS[level])
        if sent:
            wait(utc(sent[-1].stamp)+limits["interval"]*HOUR, "Minimum interval")
            if streak >= limits["attempts"]:
                wait(utc(sent[-1].stamp)+limits["rest"]*DAY, "No response")
            for period, name in ((DAY,"day"),(7*DAY,"week"),(30*DAY,"month")):
                recent = [utc(x.stamp) for x in sent if utc(x.stamp)>at-period]
                if len(recent)>=limits[name]:
                    wait(recent[-limits[name]]+period, "Contact · "+name)
            for field, key in (("campaign","campaigns"),("seller","sellers")):
                latest = {getattr(x,field):utc(x.stamp) for x in sent
                          if getattr(x,field) and utc(x.stamp)>at-DAY}
                if ctx[field] and ctx[field] not in latest and len(latest)>=limits[key]:
                    wait(sorted(latest.values())[-limits[key]]+DAY, "Concurrent "+key)
        company = [x for x in events if ctx["company"] and x.company == ctx["company"]
                   and x.kind in CHANNEL and at-7*DAY < utc(x.stamp) <= at]
        peers = {x.person:utc(x.stamp) for x in company}
        if contact.id not in peers and len(peers)>=limits["employees"]:
            wait(sorted(peers.values())[-limits["employees"]]+7*DAY, "Company employees")
        if len(company)>=limits["company_week"]:
            wait(utc(company[-limits["company_week"]].stamp)+7*DAY, "Company volume")
        negatives = [x for x in events if ctx["company"] and x.company==ctx["company"]
                     and x.kind=="negative" and utc(x.stamp)>at-7*DAY]
        if negatives:
            pause = self.config["hours"][2]
            wait(utc(negatives[-1].stamp)+pause*HOUR, "Company negative response")
        if delays:
            decision.due, decision.reason = max(delays)
            if profile and utc(profile.hold) and utc(profile.hold)>at:
                decision.action = "delay"
            elif self.config["mode"] != "monitor":
                decision.action = "delay" if self.config["mode"]=="smart" else "pause"
        return decision

    def log(self, ctx, state, detail, **fields):
        item = Event(workspace_id=self.workspace, state=state, detail=detail,
                     **{k:ctx[k] for k in ("person","company","campaign","seller","channel","kind")}, **fields)
        db.session.add(item)
        return item

    def reserve(self, contact, key, original=None, **params):
        # Transaction locks cover the decision and the durable in-flight record.
        # Redis expiration cannot release a committed reservation during SMTP.
        message_id = params.pop("message_id", "")
        ctx = self.context(contact, **params)
        admission_locks(self.workspace, contact.id, ctx["company"])
        db.session.refresh(contact, with_for_update=True)
        if ctx["profile"]:
            db.session.refresh(ctx["profile"])
        self.people.pop(contact.id,None)
        ctx = self.context(contact, **params)
        at = now()
        token = hashlib.sha256(key.encode()).hexdigest()
        previous = self.events.filter_by(token=token).first()
        concurrent = self.events.filter_by(person=contact.id,state="reserved").first()
        decision = self.evaluate(contact,ctx,at)
        if concurrent and concurrent.stamp and at-utc(concurrent.stamp)>HOUR:
            # The original job remains in Sending. Treat uncertain acceptance as
            # pressure, retaining its idempotency key even after worker loss.
            concurrent.state = "uncertain"
            concurrent = None
        if contact.workspace_id != self.workspace or contact.deleted_at:
            raise ValueError("Invalid contact")
        if not decision.hard and self.config["mode"]=="smart" and ctx["campaign"] and ctx["kind"]!="transactional":
            from .saturation_views import pending, priority
            for job in pending(person=contact.id, until=at+48*HOUR):
                if priority(self,job.group) < priority(self,ctx["campaign"]):
                    decision.action, decision.reason = "delay","Higher priority · "+job.name
                    decision.due = max(decision.due or at,utc(job.scheduled or at)+self.limits(ctx)["interval"]*HOUR)
                    break
        if previous:
            decision.action,decision.reason = "block","Duplicate reservation"
        elif concurrent and not decision.hard:
            decision.action,decision.reason,decision.due = "delay","In progress",at+timedelta(minutes=2)
        if decision.action=="delay" and decision.due:
            decision.due = next_slot(self,contact,ctx,decision,at)
        info = dict(score=decision.score, reason=decision.reason, mode=self.config["mode"], key=key)
        if not decision.allowed:
            self.log(ctx,decision.action,info,due=decision.due,original=original or at)
            return decision
        decision.token = token
        info["provider_token"] = message_id
        self.log(ctx,"reserved",info,token=token,stamp=at,original=original or at)
        db.session.flush()
        return decision

    @staticmethod
    def complete(token, success):
        if token:
            db.session.execute(db.update(Event).where(Event.token==token, Event.state=="reserved")
                               .values(state="sent" if success else "failed",stamp=now()))


from app.extensions import celery_app
from app.modules.contacts.models import ContactActivity
from app.modules.emails.models import CampaignDelivery
from app.modules.drip.models import Enrollment
from app.queue_data import broker, record


def apply_queue_decision(decision, workspace, job):
    if decision.allowed:
        return False
    drip = isinstance(job, Enrollment)
    job.started_at = None
    job.last_error = ("Saturation · " + decision.reason)[:160]
    if decision.action == "delay":
        job.status = "Pending" if drip else "Queued"
        job.scheduled_at = decision.due
    elif decision.action == "pause":
        job.status = "Paused"
    else:
        job.status = "Skipped" if drip else "Cancelled"
        job.finished_at = now()
    record(workspace, job, decision.action.upper(), job.last_error)
    return True


def feedback(person, kind, campaign="", workspace=None, token=None, detail=None, stamp=None):
    contact = db.session.get(Contact,person)
    if not contact or (workspace and contact.workspace_id != workspace):
        return
    service = SaturationService(contact.workspace_id)
    lock(service.workspace, person)
    if token and service.events.filter_by(token=token).first():
        return
    ctx = service.context(contact,campaign=campaign,kind=kind)
    state = "response" if kind in RESPONSES else "sent"
    if kind in STOPS:
        profile = ctx["profile"] or Profile(workspace_id=service.workspace,person=person)
        profile.blocked = kind
        db.session.add(profile)
        state = "blocked"
    return service.log(ctx,state,detail or {},token=token,stamp=stamp or now())


def complaint(workspace, token):
    person = db.session.scalar(select(Event.person).where(Event.workspace_id==workspace,
        Event.detail["provider_token"].as_string()==token))
    if person:
        feedback(person,"spam",workspace=workspace,token="spam:"+token)
        return
    for model, field in ((CampaignDelivery,CampaignDelivery.token),(Enrollment,Enrollment.event_token)):
        person = db.session.scalar(select(model.contact_id).join(Contact,Contact.id==model.contact_id)
            .where(field==token, Contact.workspace_id==workspace))
        if person:
            feedback(person,"spam",workspace=workspace,token="spam:"+token)
            break


@event.listens_for(ContactActivity, "after_insert")
def capture_optout(mapper, connection, activity):
    if activity.type not in ("unsubscribed","spam_complaint","do_not_contact"):
        return
    workspace = connection.scalar(select(Contact.workspace_id).where(Contact.id==activity.contact_id))
    if not workspace:
        return
    reason = {"unsubscribed":"unsubscribe","spam_complaint":"spam","do_not_contact":"stop"}[activity.type]
    connection.execute(Event.__table__.insert().values(workspace_id=workspace, person=activity.contact_id,
        kind=reason, state="blocked", token="activity:"+str(activity.id), stamp=activity.created_at))
    # A later subscription change alone cannot clear a commercial opt-out.
    from sqlalchemy.dialects import postgresql, sqlite
    insert = postgresql.insert if connection.dialect.name=="postgresql" else sqlite.insert
    statement = insert(Profile).values(workspace_id=workspace,person=activity.contact_id,blocked=reason)
    connection.execute(statement.on_conflict_do_update(index_elements=["workspace_id","person"],
                                                       set_={"blocked":reason}))


def import_history(workspace, cutoff):
    """Load legacy activities once. New worker events already have their own ledger entry."""
    q = select(ContactActivity,Contact).join(Contact, Contact.id==ContactActivity.contact_id).where(
        Contact.workspace_id==workspace, ContactActivity.created_at<cutoff,
        ContactActivity.type.in_(("email_sent","unsubscribed","spam_complaint","do_not_contact","email_reply")),
        ~select(Event.id).where(Event.workspace_id==workspace,
             Event.token=="activity:"+db.cast(ContactActivity.id,db.String)).exists(),
        db.or_(ContactActivity.created_at>cutoff-60*DAY,ContactActivity.type.in_(
            ("unsubscribed","spam_complaint","do_not_contact")))).order_by(ContactActivity.id).limit(1000)
    rows = db.session.execute(q).all()
    service = SaturationService(workspace)
    for activity,contact in rows:
        token = "activity:"+str(activity.id)
        meta = activity.metadata_json or {}
        campaign = str(meta.get("event_id") or meta.get("email") or activity.source).split(":")
        name = ":".join(campaign[:2])[:160]
        if activity.type=="email_sent":
            kind = "marketing"
            if activity.source=="Drip Campaign":
                kind = "prospecting" if campaign[-1]=="0" else "followup"
            service.log(service.context(contact, campaign=name, kind=kind),"sent",
                        {"source":activity.source},token=token,stamp=activity.created_at)
        else:
            kind = dict(unsubscribed="unsubscribe",spam_complaint="spam",do_not_contact="stop",email_reply="reply")
            feedback(contact.id,kind[activity.type],name,workspace,token,stamp=activity.created_at)
    db.session.commit()
    return len(rows)


@celery_app.task(name="app.saturation.refresh", ignore_result=True)
def refresh():
    from app.modules.contacts.models import Workspace
    from app.saturation_views import summary
    cache = broker()
    if not cache.set("sendra:pressure:refresh",uuid.uuid4().hex,nx=True,ex=260):
        return
    spaces = db.session.scalars(select(Workspace.id)).all()
    for key in set(spaces+["default"]):
        policy = db.session.get(Policy,key)
        if not policy:
            policy = Policy(workspace_id=key,settings={**DEFAULTS,"cutoff":now().isoformat()})
            db.session.add(policy)
            db.session.commit()
        if policy.settings.get("cutoff"):
            while import_history(key,datetime.fromisoformat(policy.settings["cutoff"])) == 1000:
                db.session.remove()
                policy = db.session.get(Policy,key)
            policy.settings = {k:v for k,v in policy.settings.items() if k!="cutoff"}
            db.session.commit()
        summary(SaturationService(key),{},force=True)
        db.session.remove()


def next_slot(service, contact, ctx, decision, at):
    due = decision.due
    history = service.history(ctx, at)
    for _ in range(8):
        check = service.evaluate(contact,ctx,due,history,hard=False)
        if not check.due or check.due <= due:
            break
        due = check.due
    return due


def groups(rows, size=400):
    from itertools import islice
    iterator = iter(rows)
    while batch := list(islice(iterator, size)):
        yield batch


def batch_history(service, contacts, at):
    from collections import defaultdict
    keys = [c.id for c in contacts]
    extra = {x.contact_id:x for x in SegmentAttributes.query.filter(SegmentAttributes.contact_id.in_(keys))}
    profiles = {x.person:x for x in Profile.query.filter(Profile.workspace_id==service.workspace,Profile.person.in_(keys))}
    service.people = {key:(extra.get(key), profiles.get(key)) for key in keys}
    companies = {service.context(c)["company"] for c in contacts} - {None}
    scope = Event.person.in_(keys)
    if companies:
        scope |= Event.company.in_(companies)
    events = service.events.filter(scope, Event.stamp>at-30*DAY, Event.stamp<=at,
        Event.state.in_(("reserved","sent","response","uncertain"))).order_by(Event.stamp,Event.id)
    own, company = defaultdict(list),defaultdict(list)
    for item in events.yield_per(500):
        own[item.person].append(item)
        if item.company:
            company[item.company].append(item)
    for contact in contacts:
        ctx = service.context(contact)
        history = own[contact.id]+[x for x in company.get(ctx["company"],[]) if x.person!=contact.id]
        yield contact,ctx,history


def recommend(history, at, service):
    """Use observed outcome rates with a small-sample prior and explicit sample counts."""
    sent = [x for x in history if x.state=="sent"]
    counts = Counter(x.kind for x in history if x.state in ("response","blocked"))
    replies = sum(counts[k] for k in RESPONSES-{"conversion"})
    def estimate(n):
        return round(100*min(1,n/max(1,len(sent))),1) if sent else None
    windows = Counter()
    wins = Counter()
    last = None
    for x in history:
        if x.state=="sent":
            gap = round((utc(x.stamp)-utc(last.stamp))/HOUR) if last else 0
            bucket = (x.channel,utc(x.stamp).astimezone(service.zone).hour,gap//24)
            windows[bucket]+=1
            last = x
        elif last and x.kind in RESPONSES and x.kind!="negative":
            wins[bucket]+=1
            last = None
    best = max(windows,key=lambda b:(wins[b]+1)/(windows[b]+2),default=None)
    return dict(sample=len(sent), confidence="High" if len(sent)>=100 else "Medium" if len(sent)>=20 else "Low",
        reply=estimate(replies), unsubscribe=estimate(counts["unsubscribe"]), conversion=estimate(counts["conversion"]),
        best=list(best) if wins else None, losing=bool(len(sent)>=3 and not any(
            x.kind in RESPONSES for x in history if utc(x.stamp)>utc(sent[-3].stamp))))
