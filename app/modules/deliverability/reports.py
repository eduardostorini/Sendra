import csv
import json
import io
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from xml.sax.saxutils import escape

from flask import request
from sqlalchemy import select

from app.extensions import db
from ..emails.models import EmailDraft
from ..drip.models import SendingAccount, Sequence
from ..segments.models import Segment
from .models import Asset, Monitor, Outcome, Record, Run, now
from .score import stats, score, grade, WEIGHTS
from .telemetry import explain, server_name


def accounts(workspace):
    # Legacy accounts are global. Only expose senders referenced by this workspace.
    senders = select(EmailDraft.from_address).where(EmailDraft.workspace_id == workspace)
    ids = select(Sequence.account_id).join(Segment, Sequence.list_id == Segment.id).where(Segment.workspace_id == workspace)
    return SendingAccount.query.filter(db.or_(SendingAccount.address.in_(senders), SendingAccount.id.in_(ids))).all()


def discover(workspace):
    from .checks import hostname
    existing = {(a.kind,a.name) for a in Asset.query.filter_by(workspace_id=workspace)}
    items = []
    for account in accounts(workspace):
        domain = account.address.rsplit("@",1)[-1]
        options = account.mail_settings or {}
        host = options.get("smtp_host")
        settings = {"tracking":options.get("tracking_domain","")}
        if host:
            settings["server"] = host
            items.append(("smtp",host,{"domain":domain,"port":options.get("smtp_port",587)}))
        items.append(("domain",domain,settings))
    for address, in db.session.query(EmailDraft.from_address).filter_by(workspace_id=workspace).distinct():
        if "@" in address:
            items.append(("domain",address.rsplit("@",1)[-1],{}))
    for ip, domain, server in db.session.query(Outcome.ip, Outcome.domain, Outcome.server).filter(
            Outcome.workspace_id==workspace, Outcome.ip.isnot(None)).distinct().limit(200):
        items.append(("ip",ip,{"domain":domain,"server":server}))
    for kind, value, options in items:
        try:
            name = value if kind == "ip" else hostname(value)
        except (ValueError, UnicodeError):
            continue
        if (kind,name) not in existing:
            if kind=="ip":
                options["origin"]="Evento de envio"
            db.session.add(Asset(workspace_id=workspace, kind=kind, name=name, options=options))
            existing.add((kind,name))
    db.session.flush()


def period(args):
    end = now()
    if args.get("days") == "custom":
        begin = datetime.strptime(args.get("start",""), "%Y-%m-%d")
        end = datetime.strptime(args.get("end",""), "%Y-%m-%d") + timedelta(days=1)
        if not timedelta(0) < end-begin <= timedelta(days=366):
            raise ValueError
        return begin, end
    days = int(args.get("days",30))
    if days not in (1,7,15,30,60,90):
        raise ValueError
    return end - timedelta(days=days), end


def ratio(n, total):
    return f"{100*n/total:.2f}%".replace(".",",") if total else "—"


def group(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[getattr(row,key)].append(row)
    output = []
    for name,items in sorted(groups.items(),key=lambda p:-len(p[1])):
        t = stats(items)
        output.append([name,len(items),t.get("accepted") if t["delivery_rate"] is not None else None,
                       t["bounce"] if t["bounce_rate"] is not None else None,
                       ratio(t.get("accepted",0),len(items)) if t["delivery_rate"] is not None else "—",t.get("spam") or None])
    return output


def summary(assets, results, rows, config, alerts):
    t = stats(rows)
    domains = [a for a in assets if a.kind == "domain" and a.id in results]
    ips = [a for a in assets if a.kind == "ip" and a.id in results]
    def auth(a):
        checks = results[a.id].get("checks",[])
        return {k for k in ("SPF","DKIM","DMARC") if any(c["key"]==k for c in checks)
                and all(c["state"]=="pass" for c in checks if c["key"]==k)}
    failed = [c for val in results.values() for c in val.get("checks",[]) if c["state"]=="fail"]
    needed = {"domain":("SPF","DKIM","DMARC","Blacklists","PTR","TLS","SMTP"),
              "ip":("PTR","Blacklists"),"smtp":("SMTP","TLS")}
    health = score({a.name+" · "+a.kind:results.get(a.id,{"checks":[{"key":k,"state":"unknown"}
                    for k in needed[a.kind]]}) for a in assets},t,config)
    # Count only conclusive checks. Unavailable or unlicensed feeds are not clean.
    tested = [c for a in ips for c in results[a.id].get("checks",[]) if c["key"]=="Blacklists"]
    known = [c for c in tested if c["state"] in ("pass","fail")]
    health["blacklist_coverage"] = f"{len(known)}/{len(tested)}"
    authenticated = [a for a in domains if any(c["state"]!="unknown" and c["key"] in ("SPF","DKIM","DMARC")
                                        for c in results[a.id].get("checks",[]))]
    listing_count = sum(any(c["key"]=="Blacklists" and c["state"]=="fail"
                         for c in results[a.id].get("checks",[])) for a in ips) if known else None
    return health, [health["points"], sum(a.kind=="domain" for a in assets), sum(a.kind=="ip" for a in assets),
                    sum(len(auth(a))==3 for a in domains) if authenticated else None, listing_count,
                    t["delivery_rate"],t["bounce_rate"],t["spam_rate"],
                    sum(c["key"] in ("SPF","DKIM","DMARC") for c in failed) if authenticated else None,alerts]


def dashboard(workspace, args, monitor):
    start,end = period(args)
    before = start - (end-start)
    config = monitor.config if monitor else {}
    assets = Asset.query.filter_by(workspace_id=workspace).order_by(Asset.name).all()
    options = dict(domain=set(),server=set(),ip=set())
    for asset in assets:
        options[{"domain":"domain","ip":"ip","smtp":"server"}[asset.kind]].add(asset.name)
    for key in options:
        col = getattr(Outcome,key)
        options[key].update(value for value, in db.session.query(col).filter(Outcome.workspace_id==workspace,
                            col.isnot(None)).distinct())
    filters = {key:args[key] for key in options if args.get(key)}
    def applies(a):
        fields = {**a.options, {"domain":"domain","ip":"ip","smtp":"server"}[a.kind]:a.name}
        return all(fields.get(key)==value or value in a.result.get("info",{}).get("ips",[]) for key,value in filters.items())
    assets = list(filter(applies,assets))
    ids = {a.id for a in assets}
    outcomes = Outcome.query.filter_by(workspace_id=workspace, **filters).filter(Outcome.created>=before,
                    Outcome.created<end, Outcome.state!="pending").order_by(Outcome.created).all()
    from bisect import bisect_left
    times = [r.created for r in outcomes]
    def interval(low,high):
        return outcomes[bisect_left(times,low):bisect_left(times,high)]
    rows, previous = interval(start,end), interval(before,start)
    history = Run.query.filter_by(workspace_id=workspace).filter(Run.created>=before, Run.created<end,
                Run.finished.isnot(None)).order_by(Run.created).all()
    events = Record.query.filter_by(workspace_id=workspace).filter(Record.created>=before, Record.created<end).order_by(
        Record.created.desc()).limit(2000).all()
    events = [r for r in events if not filters or r.data.get("asset") in ids or all(r.data.get(k)==v for k,v in filters.items())]
    # The active inventory and unresolved alerts persist across reporting windows.
    alerts = Record.query.filter_by(workspace_id=workspace,kind="Alerta",active=True).filter(Record.created<end)
    if filters:
        alerts = alerts.filter(db.or_(Record.data["asset"].as_string().in_(ids),
                               db.and_(*(Record.data[k].as_string()==v for k,v in filters.items()))))
    alerts = alerts.order_by(Record.created.desc()).all()
    def latest(low,high):
        return {k:v for run in history if low<=run.created<high for k,v in run.results.items() if k in ids}
    recent, old = latest(start,end), latest(before,start)
    for a in assets:
        if a.checked and start<=a.checked<end:
            recent[a.id] = a.result
    health, values = summary(assets,recent,rows,config,len(alerts))
    _, prior = summary(assets,old,previous,config,sum(r.created<start and r.kind=="Alerta" for r in events))
    trends, scores, samples = [], [], {}
    for run in history:
        if run.created < start or not (ids & run.results.keys()):
            continue
        samples.update({k:v for k,v in run.results.items() if k in ids})
        totals = interval(start,run.finished)
        h,v = summary(assets,samples,totals,config,sum(r.kind=="Alerta" and start<=r.created<=run.finished for r in events))
        trends.append(v)
        scores.append([run.created.isoformat()+"Z",h["points"],
                       sum(c["state"]=="fail" and c["key"]=="Blacklists" for result in samples.values() for c in result.get("checks",[]) ) if any(c["key"]=="Blacklists" and c["state"] in ("pass","fail") for v in samples.values() for c in v.get("checks",[])) else None,
                       {a.name:score({a.name:samples[a.id]}, {}, config)["points"] for a in assets if a.id in samples}])
    if not old:
        for index in (0,1,2,3,4,8,9):
            prior[index]=None
    if not recent:
        for index in (1,2,3,4,8):
            if not assets:
                values[index]=None
    if assets or recent:
        values[1] = sum(a.kind=="domain" and a.created<end for a in assets)
        values[2] = sum(a.kind=="ip" and a.created<end for a in assets)
    if old:
        prior[1] = sum(a.kind=="domain" and a.created<start for a in assets)
        prior[2] = sum(a.kind=="ip" and a.created<start for a in assets)
    cards = []
    for i,label in enumerate(["Score Sendra","Domínios monitorados","IPs monitorados","Domínios autenticados","IPs em blacklist",
                            "Taxa de aceite","Taxa de bounce","Spam reportado","Falhas de autenticação","Alertas ativos"]):
        value, last = values[i], prior[i]
        suffix = "%" if i in (5,6,7) else "/100" if i==0 else f"/{len([a for a in assets if a.kind=='domain'])}" if i==3 else ""
        if i==3 and sum(a.kind=="domain" and a.created<end for a in assets)==0:
            value = None
        delta = round(value-last,3) if last is not None and value is not None and (previous or old) else None
        cards.append(dict(label=label,value=str(value).replace(".",",")+suffix if value is not None else "—",
                          delta=delta, trend=[r[i] for r in trends if r[i] is not None]))
    by_day, hours, heat, reasons, errors = defaultdict(Counter), Counter(), Counter(), Counter(), Counter()
    for row in rows:
        date = row.created.strftime("%d/%m %Hh" if (end-start).days<=1 else "%d/%m/%y")
        counter = by_day[date]
        counter["sent"] += 1
        if row.state!="sent":
            counter[row.state] += 1
        if row.complaint:
            counter["spam"] += 1
        hours[row.created.hour] += 1
        if row.state in ("soft","hard","rejected"):
            heat[row.created.weekday(),row.created.hour] += 1
            if row.state!="rejected":
                reasons[row.reason or "Sem detalhe"] += 1
            errors[row.response or "",row.reason,row.state,row.ip,row.domain,row.provider,row.campaign,row.server] += 1
    timeline = []
    for date,v in by_day.items():
        complete = v["sent"]==sum(v[k] for k in ("accepted","rejected","hard","soft"))
        timeline.append([date,v["sent"]]+[v[k] if v[k] or complete and k!="spam" else None
                        for k in ("accepted","rejected","hard","soft","spam")])
    checks, issues, targets = [], [], []
    breakdown = defaultdict(list)
    for event in rows:
        for key, name in (("domain",event.domain),("ip",event.ip),("smtp",event.server)):
            breakdown[key,name].append(event)
    for a in assets:
        result = recent.get(a.id,{})
        subset = breakdown[a.kind,a.name]
        rating = score({a.name:result},stats(subset),config)
        tests = result.get("checks",[])
        states = {c["key"]:max((x["state"] for x in tests if x["key"]==c["key"]),key=["pass","warn","unknown","fail"].index) for c in tests}
        info = dict(result.get("info",{}))
        info["first_seen"] = next((r.created.strftime("%d/%m/%Y %H:%M UTC") for r in history if a.id in r.results),None)
        info["monitored_since"] = a.created.strftime("%d/%m/%Y %H:%M UTC")
        if a.kind == "smtp":
            info["domains"] = sorted({x.domain for x in subset} | {o.name for o in assets if o.kind=="domain" and o.options.get("server")==a.name})
        if a.kind == "domain":
            info["ips"] = sorted({x.ip for x in subset if x.ip} | {o.name for o in assets if o.kind=="ip" and o.options.get("domain")==a.name})
        if a.kind=="ip":
            related = [item for item in assets if item.options.get("ip")==a.name
                       or a.name in item.result.get("info",{}).get("ips",[])]
            info["domains"] = sorted({r.domain for r in subset} | {r.name for r in related if r.kind=="domain"})
            info["servers"] = sorted({r.server for r in subset} | {r.name for r in related if r.kind=="smtp"})
            info["origin"] = "Evento de envio" if subset else a.options.get("origin","Cadastro manual")
        targets.append(dict(id=a.id, name=a.name,kind=a.kind,options=a.options,checked=a.checked,
                            created=a.created,info=info,checks=tests,states=states,score=rating,
                            stats=stats(subset)))
        for c in tests:
            checks.append(dict(**c,asset=a.id,name=a.name,checked=a.checked))
            if c.get("source"):
                checks[-1]["scope"] = c.get("scope",a.kind)
                checks[-1]["age"] = (max(0, int((end-datetime.fromisoformat(c["listed_since"].rstrip("Z"))).total_seconds()/3600))
                                     if c.get("listed_since") else None)
            if c["state"] in ("fail","warn"):
                issues.append(checks[-1])
    weights = config.get("weights") or WEIGHTS
    for key,label,default,action in (("Bounce","bounce",2,"Revise a origem dos contatos e remova endereços inválidos."),
                                    ("Spam","spam",.1,"Confira a permissão, a frequência e as opções de descadastro.")):
        actual = stats(rows)[label+"_rate"]
        if actual is not None and actual>config.get(label,default):
            issues.append(dict(key=key,name="Envios",state="fail",expected=f"Até {config.get(label,default)}%",
                               value=f"{actual}%",impact="Reputação e restrições por provedor",action=action,asset=None))
    for c in issues:
        c["priority"] = ("Crítica" if c["key"] in ("SPF","Blacklists") and c["state"]=="fail" else
                         "Alta" if c["key"] in ("DKIM","PTR","SMTP","TLS") and c["state"]=="fail" else
                         "Baixa" if c["key"] in ("BIMI","AAAA","CNAME") else "Média")
    priorities = ["Crítica","Alta","Média","Baixa"]
    issues.sort(key=lambda c:(priorities.index(c["priority"]),-weights.get(c["key"],0)))
    visible = {e.id:e for e in events if e.created>=start}
    visible.update({a.id:a for a in alerts})
    records = [dict(id=e.id,kind=e.kind,subject=e.subject,data={k:v for k,v in e.data.items()
                   if k not in ("token","mailbox")},active=e.active,time=e.created)
               for e in sorted(visible.values(),key=lambda r:r.created,reverse=True)]
    runs = [dict(id=r.id, created=r.created, status=r.status, done=r.done, total=r.total, log=r.log,
                 elapsed=int(((r.finished or now())-r.created).total_seconds()))
            for r in reversed(history) if r.created>=start and (not filters or ids.intersection(r.results))]
    # Each provider has an independent listing history. Null means no successful query.
    listings = []
    for run in history:
        if run.created < start:
            continue
        for ident, item in run.results.items():
            if ident not in ids:
                continue
            for c in item.get("checks",[]):
                if c.get("source"):
                    listings.append(dict(asset=ident,source=c["source"],state=c["state"],
                                         checked=run.created.isoformat()+"Z",value=c["value"]))
    return dict(listings=listings,runs=runs,cards=cards,health=health,rows=targets,checks=checks,issues=issues,options={k:sorted(v) for k,v in options.items()},
                timeline=timeline,scores=scores,providers=group(rows,"provider"),servers=group(rows,"server"),
                reasons=dict(reasons),hours=dict(hours),heat=[[h,d,n] for (d,h),n in heat.items()],
                errors=[[reason or "Sem motivo",count,state,ip,domain,provider,campaign,server,text,explain(text)[1]]
                        for (text,reason,state,ip,domain,provider,campaign,server),count in errors.most_common()],
                records=records,totals=stats(rows),period=[start,end],last=max((a.checked for a in assets if a.checked),default=None))


def export_rows(data):
    yield ["Indicador","Valor","Estado","Evidência","Ação"]
    for card in data["cards"]:
        yield [card["label"],card["value"],"","",""]
    for item in data["checks"]:
        yield [item["name"],item["key"],item["state"],item["value"],item["action"]]
    for row in data["errors"]:
        yield [row[4],row[0],row[1],row[8],row[9]]
    for item in data["records"]:
        if item["kind"] in ("DMARC","Postmaster","SNDS","Inbox","Blacklist","Alerta"):
            yield [item["subject"],item["kind"],item["time"].strftime("%d/%m/%Y"),
                   json.dumps(item["data"],ensure_ascii=False,default=str),""]
    for provider in data["providers"]:
        yield [provider[0],str(provider[1])+" envios",provider[4],str(provider[3])+" bounces",""]


def document(data, fmt):
    rows = [[("'"+str(v)) if str(v).lstrip().startswith(("=","+","-","@")) else str(v) for v in row] for row in export_rows(data)]
    if fmt=="csv":
        output = io.StringIO()
        csv.writer(output, delimiter=";").writerows(rows)
        return output.getvalue().encode("utf-8-sig")
    output = io.BytesIO()
    if fmt=="xlsx":
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.freeze_panes = "A2"
        for row in rows:
            sheet.append(row)
        sheet.auto_filter.ref = sheet.dimensions
        for col in "ABCDE":
            sheet.column_dimensions[col].width = 33
        book.save(output)
    else:
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle
        from reportlab.lib.pagesizes import landscape, A4
        from reportlab.lib.styles import getSampleStyleSheet
        styles = getSampleStyleSheet()
        pdf = SimpleDocTemplate(output,pagesize=landscape(A4), topMargin=32,bottomMargin=32)
        table = Table([[Paragraph(escape(v[:900]), styles["BodyText"]) for v in row] for row in rows],
                       colWidths=[140,110,80,190,180], repeatRows=1)
        table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),"#ffedd5"),("VALIGN",(0,0),(-1,-1),"TOP"),
                                   ("ROWBACKGROUNDS",(0,1),(-1,-1),["#ffffff","#f8fafc"])]))
        pdf.build([Paragraph("Sendra · Entregabilidade",styles["Title"]),table])
    return output.getvalue()
