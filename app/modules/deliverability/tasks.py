import json
import re
import os
from itertools import groupby
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from email.message import EmailMessage
from types import SimpleNamespace
from urllib.parse import urlsplit

from celery import shared_task
from flask import g, current_app

from app.extensions import db
from ..emails.mailbox import cipher, send_account
from ..emails.postal import PostalConnection
from .checks import check
from ..emails.mailbox import hostname
from .inspectors import inspect, addresses
from .models import Asset, Monitor, Record, Run, Outcome, now
from .reports import discover, accounts
from .score import score, stats


def scope(workspace):
    g.workspace_id = workspace
    g.workspace_models = tuple(m.class_ for m in db.Model.registry.mappers if "workspace_id" in m.columns)


@shared_task(ignore_result=True)
def inbox_task(workspace, sender=None, ids=None):
    from .integrations import test_mail, refresh_inbox
    with current_app.test_request_context():
        scope(workspace)
        senders = accounts(workspace)
        by_id = {a.id:a for a in senders}
        if sender:
            if sender not in by_id or not ids or any(i not in by_id for i in ids):
                return
            test_mail(workspace,by_id[sender],[by_id[i] for i in ids])
        refresh_inbox(workspace,senders)
        if Record.query.filter_by(kind="Inbox").filter(Record.created>now()-timedelta(minutes=30)).first():
            inbox_task.apply_async(args=[workspace],countdown=360,expires=480)


@shared_task(ignore_result=True)
def process_sample(workspace, key, raw):
    from .inspectors import sample
    import base64
    with current_app.test_request_context():
        scope(workspace)
        asset = Asset.query.filter_by(workspace_id=workspace,id=key).first()
        if not asset:
            return
        try:
            checks = sample(base64.b64decode(raw),asset.name)
            result = dict(asset.result)
            result["checks"] = [c for c in result.get("checks",[]) if not c.get("sample")]
            result["checks"].extend(dict(c,sample=True) for c in checks)
            asset.result, asset.checked = result, now()
            data = {"asset":asset.id,"checks":checks}
        except Exception as error:
            data = {"asset":asset.id, "erro":type(error).__name__}
        db.session.add(Record(kind="Amostra",subject=asset.name,data=data,workspace_id=workspace))
        db.session.commit()


def unlock(config, name):
    if config.get(name):
        return cipher().decrypt(config[name].encode()).decode()


def queue(workspace, asset_id=None):
    monitor = Monitor.query.filter_by(workspace_id=workspace).with_for_update().first()
    if not monitor:
        monitor = Monitor(workspace_id=workspace, config={})
        db.session.add(monitor)
        db.session.flush()
    for current in Run.query.filter_by(workspace_id=workspace).filter(Run.finished.is_(None)):
        if current.created > now()-timedelta(minutes=25):
            return current
        current.status, current.finished = "Interrompida", now()
    if not asset_id:
        discover(workspace)
    query = Asset.query.filter_by(workspace_id=workspace)
    if asset_id:
        query = query.filter_by(id=asset_id)
    # Check all registered assets, oldest first. A run never silently skips later IPs.
    ids = [a.id for a in query.order_by(Asset.checked.asc().nullsfirst(), Asset.name)]
    run = Run(workspace_id=workspace, total=len(ids), log=["Verificação solicitada"])
    db.session.add(run)
    monitor.last_run = now()
    db.session.commit()
    try:
        verify.delay(workspace, run.id, ids)
    except Exception:
        run.status, run.finished = "Erro", now()
        run.log = ["Fila indisponível. Confira o Redis e o worker."]
        db.session.commit()
    return run


@shared_task(ignore_result=True)
def schedule():
    # Beat must not inherit a browser workspace. Each due workspace is scoped again below.
    for monitor in Monitor.query.all():
        hours = monitor.config.get("interval")
        if hours and (not monitor.last_run or now()-monitor.last_run >= timedelta(hours=hours)):
            with current_app.test_request_context():
                scope(monitor.workspace_id)
                queue(monitor.workspace_id)


def alert(workspace, subject, data):
    if not subject:
        return
    subject = subject[:310]
    if not Record.query.filter_by(workspace_id=workspace, kind="Alerta", subject=subject, active=True).first():
        db.session.add(Record(workspace_id=workspace, kind="Alerta", subject=subject, data=data, active=True))
        return subject


def changes(asset, result):
    def identity(item):
        return (item["key"],item.get("selector"),item.get("source"),item.get("sample",False))
    previous = {identity(c):c for c in asset.result.get("checks",[])}
    for item in result["checks"]:
        key = item["key"]
        old = previous.get(identity(item))
        detail = item.get("source") or item.get("selector") or ""
        if key == "Blacklists":
            # Inconclusive checks preserve the last known incident and never clear it.
            previous_state = old.get("last_known",old["state"]) if old else "unknown"
            item["last_known"] = previous_state if item["state"]=="unknown" else item["state"]
            if item["state"]=="fail":
                item["listed_since"] = (old or {}).get("listed_since") or now().isoformat()+"Z"
            elif item["state"]=="unknown" and old and old.get("listed_since"):
                item["listed_since"] = old["listed_since"]
            elif item["state"]=="pass" and previous_state=="fail":
                item["cleared"] = now().isoformat()+"Z"
                item["previous_listing"] = old.get("listed_since")
        if item["state"]=="unknown":
            continue
        if old and item["state"]=="pass" and old.get("last_known",old["state"]) in ("fail","warn"):
            for incident in Record.query.filter_by(workspace_id=asset.workspace_id,kind="Alerta",active=True):
                if (incident.data.get("asset")==asset.id and incident.data.get("key")==key
                        and incident.data.get("source","")==detail):
                    incident.active = False
                    incident.data = dict(incident.data, resolved=now().isoformat()+"Z")
        if key=="TLS" and item["state"]=="warn" and "dias" not in item["value"]:
            continue
        label = None
        if key=="Blacklists" and item.get("cleared"):
            label = "Saída de blacklist"
        elif item["state"]=="fail":
            label = "IP ou domínio listado" if key=="Blacklists" else key+" com falha"
        elif key=="TLS" and item["state"]=="warn":
            label = "Certificado perto do vencimento"
        elif old and old["state"]!="unknown" and old["value"]!=item["value"] and key not in ("TLS","SMTP"):
            label = key+" alterado"
        if label:
            if detail:
                label += " · "+detail
            yield alert(asset.workspace_id, asset.name+" · "+label, dict(asset=asset.id, key=key,
                        source=detail,listed_since=item.get("listed_since") or item.get("previous_listing"),
                        previous=old["value"] if old else "", value=item["value"], action=item["action"]))


def evaluate(workspace, monitor):
    cfg = monitor.config
    boundary = now()-timedelta(hours=24)
    outcomes = Outcome.query.filter_by(workspace_id=workspace).filter(Outcome.created>=boundary-timedelta(days=1), Outcome.state!="pending").all()
    current = [e for e in outcomes if e.created>=boundary]
    prior = stats([e for e in outcomes if e.created<boundary])
    totals = stats(current)
    assets = Asset.query.filter_by(workspace_id=workspace).all()
    rating = score({a.name:a.result for a in assets}, totals, cfg)
    previous = Record.query.filter_by(workspace_id=workspace,kind="Score").order_by(Record.created.desc()).first()
    db.session.add(Record(workspace_id=workspace,kind="Score",subject="Score interno",data=rating))
    points = rating["points"]
    critical = any(c["key"]=="Blacklists" and c["state"]=="fail" for a in assets for c in a.result.get("checks",[]))
    if previous and previous.data.get("points") is not None and points is not None and points<previous.data["points"]:
        yield alert(workspace, "Queda no score", {"points":points})
    for key, name, default in (("bounce","Bounce",2),("spam","Reclamações",.1)):
        value = totals.get(key+"_rate")
        if value and (value>cfg.get(key,default) or key=="spam" and value>(prior.get("spam_rate") or 0)):
            yield alert(workspace, name+" acima da referência", {"taxa":value})
            critical |= len(current)>=cfg.get("minimum",100) and value>cfg.get(key,default)
    for provider in {r.provider for r in current if r.state=="rejected" or
                      r.state=="hard" and re.search(r"\b5\.7\.\d+",r.response or "")}:
        yield alert(workspace, "Rejeição · "+provider, {"provedor":provider})
    for provider, events in groupby(sorted(current,key=lambda e:e.provider),key=lambda e:e.provider):
        # Persist campaign SMTP diagnostics as alert context only for real SMTP policy refusals.
        failed = [event for event in events if event.state in ("hard","soft") and
                  re.search(r"\b[45]\.7\.\d+",event.response or "")]
        if failed:
            yield alert(workspace,"Proteção do provedor · "+provider,
                        dict(provider=provider,domain=failed[-1].domain,server=failed[-1].server,
                             count=len(failed),campaign=failed[-1].campaign,action="Revise as restrições SMTP e o volume recente."))
    if critical and cfg.get("auto_pause"):
        monitor.paused = True
        yield alert(workspace,"Envios suspensos",{"action":"Corrija o incidente e retome nas configurações."})


def notify(monitor, items):
    cfg = monitor.config
    items = list(filter(None,items))
    if not items:
        return
    if cfg.get("hook"):
        try:
            target = urlsplit(unlock(cfg,"hook"))
            client = PostalConnection(hostname(target.hostname), timeout=8)
            try:
                client.request("POST",target.path or "/",body=json.dumps({"alerts":items}).encode(),
                               headers={"Content-Type":"application/json"})
                if client.getresponse().status not in range(200,300):
                    raise ValueError
            finally:
                client.close()
        except Exception:
            alert(monitor.workspace_id, "Falha na notificação por webhook", {})
    if cfg.get("notify"):
        try:
            sender = next(a for a in accounts(monitor.workspace_id) if a.id==cfg.get("sender"))
            message = EmailMessage()
            message["From"], message["To"] = sender.address, cfg["notify"]
            message["Subject"] = "Sendra · Alertas de entregabilidade"
            message.set_content("\n".join(items))
            send_account(message.as_bytes(), sender.mail_settings)
        except Exception:
            alert(monitor.workspace_id, "Falha na notificação por e-mail", {})


@shared_task(ignore_result=True, soft_time_limit=1200, time_limit=1250)
def verify(workspace, key, ids):
    with current_app.test_request_context():
        scope(workspace)
        run = Run.query.filter_by(id=key,workspace_id=workspace,status="Fila").with_for_update().first()
        if not run:
            return
        run.status = "Verificando"
        monitor = Monitor.query.filter_by(workspace_id=workspace).one()
        config = dict(monitor.config)
        config["dqs"] = unlock(config, "dqs")
        config["ipinfo"] = unlock(config, "ipinfo")
        url = current_app.config.get("REDIS_URL") if not current_app.testing else None
        allowed = {(a.smtp_host,(a.mail_settings or {}).get("smtp_port")) for a in accounts(workspace)}
        targets = []
        for asset in Asset.query.filter(Asset.workspace_id==workspace,Asset.id.in_(ids)):
            options = dict(asset.options)
            host = asset.name if asset.kind=="smtp" else options.get("server")
            if options.get("authorized") and (host,options.get("port")) not in allowed:
                options["authorized"] = False
                asset.options = options
            targets.append(SimpleNamespace(id=asset.id,kind=asset.kind,name=asset.name,options=options))
        run.total = len(targets)
        db.session.commit()
        notices = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(inspect,target,config,url):target for target in targets}
            for future in as_completed(futures):
                target = futures[future]
                asset = Asset.query.filter_by(id=target.id,workspace_id=workspace).first()
                try:
                    result = future.result()
                except Exception as exc:
                    result = dict(checks=[check("Consulta","unknown",type(exc).__name__,"Resultado disponível","Revise os dados e tente novamente.")],info={})
                run.done += 1
                if not asset or asset.options != target.options:
                    run.log = run.log + [target.name+" · configuração alterada"]
                    db.session.commit()
                    continue
                result["checks"].extend(c for c in asset.result.get("checks",[]) if c.get("sample"))
                notices.extend(changes(asset,result))
                for entry in result["checks"]:
                    if entry.get("source") and (entry.get("cleared") or
                            entry["state"]=="fail" and not any(
                                c.get("source")==entry["source"] and c.get("listed_since")
                                for c in asset.result.get("checks",[]))):
                        db.session.add(Record(workspace_id=workspace,kind="Blacklist",subject=asset.name,
                             data=dict(asset=asset.id,source=entry["source"],scope=entry.get("scope"),
                                       codes=entry.get("codes",[]),movement="Saída" if entry.get("cleared") else "Entrada",
                                       detected=entry.get("listed_since") or entry.get("previous_listing"),
                                       cleared=entry.get("cleared"),cause=entry["value"])))
                asset.checked = now()
                asset.result = result
                run.results = {**run.results,asset.id:result}
                stage_names={"pass":"aprovado","warn":"aviso","fail":"falha","unknown":"indisponível"}
                run.log = run.log + [target.name+" · "+", ".join(
                    c["key"]+" "+stage_names.get(c["state"],c["state"]) for c in result["checks"])]
                db.session.commit()
        notices.extend(evaluate(workspace,monitor))
        run.finished, run.status = now(), "Concluída"
        db.session.commit()
        notify(monitor,notices)
        db.session.commit()
