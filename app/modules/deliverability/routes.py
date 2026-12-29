import ipaddress
import json
import os
import re
import time
from urllib.parse import urlsplit

from flask import (Blueprint, Response, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, stream_with_context, url_for)
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import BadRequest

from app.extensions import db, workspace_key
from ..emails.mailbox import cipher, hostname
from ..contacts.validators import normalize_email
from .models import Asset, Monitor, Record, Run, now
from .reports import dashboard, document, accounts, discover
from .score import WEIGHTS, STATES
from .sources import SOURCES
from .tasks import queue, inbox_task, process_sample
from .integrations import dmarc_report, import_events
from .connectors import network_report, postmaster
from .tasks import unlock

bp = Blueprint("deliverability",__name__,url_prefix="/s/deliverability")
PAGES = {
    "overview":("Visão geral","layout-dashboard"), "domains":("Domínios","globe-2"),
    "ips":("Endereços IP","network"), "dns":("Autenticação DNS","shield-check"),
    "blacklists":("Blacklists","list-x"), "reputation":("Reputação","chart-line"),
    "smtp":("Servidores SMTP","server"), "inbox":("Inbox Placement","inbox"),
    "bounces":("Análise de bounces","mail-warning"), "dmarc":("Relatórios DMARC","file-chart-column"),
    "recommendations":("Recomendações","lightbulb"), "alerts":("Alertas","bell"),
    "history":("Histórico","history"),
}
INTERVALS = {0:"Manual",1:"A cada hora",6:"A cada 6 horas",12:"A cada 12 horas",24:"Diariamente",168:"Semanalmente"}


@bp.before_request
def restrict():
    if g.get("user") and g.user.workspaces and workspace_key() not in {space.id for space in g.user.workspaces}:
        abort(403)
    if request.method=="POST" and request.content_length and request.content_length>5*1024*1024:
        abort(413)


def admin():
    if current_app.testing:
        return True
    emails = os.getenv("DELIVERY_ADMINS","").lower().split(",")
    return bool(g.get("user") and (g.user.email.lower() in emails if emails!=[""] else g.user.id==1))


def require_admin():
    if not admin():
        abort(403)


def own(model, key):
    return model.query.filter_by(id=key,workspace_id=workspace_key()).first_or_404()


def audit(subject, data=None, kind="Histórico"):
    who = g.user.email if g.get("user") else "Sistema"
    db.session.add(Record(kind=kind, subject=subject, data=dict(data or {},actor=who)))


def back(page):
    return redirect(url_for("deliverability.view",page=page if page in PAGES else "overview"),code=303)


@bp.get("",defaults={"page":"overview"},strict_slashes=False)
@bp.get("/<page>")
def view(page):
    if page not in PAGES:
        abort(404)
    workspace = workspace_key()
    monitor = Monitor.query.filter_by(workspace_id=workspace).first()
    cfg = monitor.config if monitor else {}
    try:
        data = dashboard(workspace,request.args,monitor)
    except ValueError:
        flash("Escolha um intervalo válido de até 366 dias.","error")
        return back(page)
    run = Run.query.filter_by(workspace_id=workspace).order_by(Run.created.desc()).first()
    senders = accounts(workspace) if admin() else []
    return render_template("deliverability.html",title="Entregabilidade",active="settings",
                           page=page, pages=PAGES, data=data, config=cfg, monitor=monitor,
                           admin=admin(), senders=senders, states=STATES,
                           sources=SOURCES, run=run, workspace=workspace)


@bp.get("/export/<fmt>")
def export(fmt):
    if fmt not in ("csv","xlsx","pdf"):
        abort(404)
    workspace = workspace_key()
    try:
        data = dashboard(workspace,request.args,Monitor.query.filter_by(workspace_id=workspace).first())
    except ValueError:
        abort(400)
    types = {"csv":"text/csv","xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet","pdf":"application/pdf"}
    return Response(document(data,fmt),mimetype=types[fmt],
                    headers={"Content-Disposition":f'attachment; filename="sendra-entregabilidade.{fmt}"'})


def public_ip(value):
    ip = ipaddress.ip_address(value)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise ValueError("Use um IP público de envio.")
    return str(ip)


def save_asset(form):
    kind = form.get("kind")
    if kind not in ("ip","domain","smtp"):
        raise ValueError("Escolha o tipo de ativo.")
    name = public_ip(form["name"].strip()) if kind=="ip" else hostname(form["name"])
    item = own(Asset,form["id"]) if form.get("id") else Asset(name=name, kind=kind)
    if (item.name,item.kind)!=(name,kind):
        raise ValueError("Para trocar a identidade, cadastre outro ativo.")
    opts = {}
    for field in ("domain","server","return_path","tracking"):
        value = form.get(field,"").strip()
        if value:
            opts[field] = hostname(value)
    if form.get("ip"):
        opts["ip"] = public_ip(form["ip"].strip())
    if form.get("selectors"):
        values = re.split(r"[,\s]+",form["selectors"].strip())
        if len(values)>8 or any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,63}",v) for v in values):
            raise ValueError("Use até 8 seletores separados por vírgula.")
        opts["selectors"] = list(dict.fromkeys(values))
    if kind=="smtp" or opts.get("server"):
        opts["port"] = int(form.get("port") or 587)
        if opts["port"] not in (25,465,587):
            raise ValueError("Escolha 25, 465 ou 587.")
        if form.get("authorized") and kind!="ip":
            host = name if kind=="smtp" else opts["server"]
            allowed = {(a.smtp_host, (a.mail_settings or {}).get("smtp_port")) for a in accounts(workspace_key())}
            if (host,opts["port"]) not in allowed:
                raise ValueError("Vincule o host e a porta a uma conta SMTP deste workspace antes de autorizar.")
            opts["authorized"] = True
    audit(("Atualização" if item.id else "Cadastro")+" · "+name,dict(before=item.options,after=opts))
    item.options = opts
    item.result, item.checked = {}, None
    db.session.add(item)
    db.session.commit()
    return item


def store_config(monitor, form):
    config = dict(monitor.config or {})
    weights = {k:int(form.get("w_"+k, v)) for k,v in WEIGHTS.items()}
    if sum(weights.values())!=100 or min(weights.values())<0:
        raise ValueError("Os pesos devem somar 100%.")
    interval = int(form.get("interval",0))
    bounce, spam = float(form.get("bounce",2)), float(form.get("spam",.1))
    minimum = int(form.get("minimum",100))
    if interval not in INTERVALS or not 0<=bounce<=100 or not 0<=spam<=100 or minimum<1:
        raise ValueError("Revise os limites de alerta.")
    config.update(interval=interval,bounce=bounce,spam=spam,minimum=minimum,weights=weights,
                  auto_pause="auto_pause" in form,notify=normalize_email(form["notify"]) if form.get("notify") else "",
                  sender=form.get("sender",type=int))
    if config["notify"] and config["sender"] not in [a.id for a in accounts(workspace_key())]:
        raise ValueError("Selecione uma conta de envio para alertas.")
    for field in ("dqs","hook","postmaster","ipinfo"):
        value = form.get(field,"").strip()
        if form.get("clear_"+field):
            config.pop(field,None)
        elif value:
            if field=="dqs" and not re.fullmatch("[A-Za-z0-9]{10,80}",value):
                raise ValueError("Chave DQS inválida.")
            if field=="hook":
                target = urlsplit(value)
                if target.scheme!="https" or target.username or target.port not in (None,443) or target.fragment:
                    raise ValueError("Configure uma URL HTTPS pública na porta 443.")
                hostname(target.hostname or "")
            config[field] = cipher().encrypt(value.encode()).decode()
    monitor.config = config
    audit("Configurações atualizadas",dict(interval=interval, weights=weights, bounce=bounce,spam=spam,
          auto_pause=config["auto_pause"]))


@bp.post("/action/<name>")
def action(name):
    form = request.form
    workspace = workspace_key()
    page = form.get("page","overview")
    if name != "ack":
        require_admin()
    try:
        if form.get("workspace")!=workspace:
            abort(409)
        if name=="asset":
            item = save_asset(form)
            return back({"ip":"ips","domain":"domains","smtp":"smtp"}[item.kind])
        if name=="delete":
            item = own(Asset,form["id"])
            audit("Monitoramento removido · "+item.name)
            db.session.delete(item)
        elif name=="scan":
            ident = own(Asset,form["id"]).id if form.get("id") else None
            run = queue(workspace,ident)
            return jsonify(id=run.id)
        elif name=="discover":
            discover(workspace)
            audit("Inventário sincronizado")
        elif name=="ack":
            entry = own(Record,form["id"])
            if entry.kind!="Alerta":
                abort(404)
            entry.active = False
            audit("Alerta revisado · "+entry.subject)
        elif name in ("config","resume"):
            monitor = Monitor.query.filter_by(workspace_id=workspace).first() or Monitor(config={})
            if name=="resume":
                monitor.paused = False
                audit("Envios retomados pelo administrador")
            else:
                store_config(monitor,form)
            db.session.add(monitor)
        elif name=="postmaster":
            monitor = Monitor.query.filter_by(workspace_id=workspace).first()
            if not monitor or not monitor.config.get("postmaster"):
                raise ValueError("Token de leitura do Google Postmaster Tools indisponível.")
            domain = own(Asset, form["id"])
            if domain.kind!="domain":
                abort(400)
            try:
                count = postmaster(workspace, domain.name, unlock(monitor.config,"postmaster"))
            except (ValueError, OSError, TypeError, AttributeError):
                raise ValueError("Confira o token OAuth, o acesso de leitura e o domínio verificado no Google.") from None
            audit("Consulta Google Postmaster",dict(domain=domain.name,days=count))
            if not count:
                flash("O Google não forneceu novas estatísticas para este domínio.","info")
        elif name in ("sample","dmarc","events","network"):
            raw = request.files["file"].stream.read(4000001)
            if len(raw)>4000000:
                raise ValueError("O limite é de 4 MB.")
            if name=="dmarc":
                dmarc_report(raw,workspace)
            elif name=="network":
                network_report(workspace,raw)
            elif name=="events":
                import_events(raw,workspace)
            else:
                item = own(Asset,form["id"])
                if item.kind!="domain":
                    abort(400)
                import base64
                process_sample.delay(workspace,item.id,base64.b64encode(raw).decode())
                flash("Amostra enviada para validação. Acompanhe o histórico.","success")
                return back("history")
            audit("Importação · "+name)
        elif name in ("seed","refresh"):
            boxes = {a.id:a for a in accounts(workspace)}
            ids = list(dict.fromkeys(form.getlist("boxes",type=int)))
            sender = form.get("sender",type=int)
            if name=="seed":
                if sender not in boxes or not ids or len(ids)>10 or not form.get("authorized"):
                    raise ValueError("Selecione remetente e caixas autorizadas.")
                if any(k not in boxes or not boxes[k].mail_settings.get("imap_host") for k in ids):
                    raise ValueError("Revise as caixas IMAP selecionadas.")
            inbox_task.delay(workspace, sender if name=="seed" else None, ids)
            audit("Teste de caixa solicitado" if name=="seed" else "Consulta IMAP solicitada")
        else:
            abort(404)
        db.session.commit()
        flash("Alterações salvas.","success")
    except (ValueError, IntegrityError, KeyError, AttributeError, TypeError, UnicodeError, BadRequest, SyntaxError) as error:
        db.session.rollback()
        flash(str(error) if type(error) is ValueError and not str(error).startswith(("invalid","not a")) else
              "Confira os dados, o formato do arquivo e possíveis duplicatas.","error")
    return back(page)


@bp.get("/progress/<key>")
def progress(key):
    workspace = workspace_key()
    own(Run,key)
    @stream_with_context
    def stream():
        previous = None
        for _ in range(30):
            run = Run.query.filter_by(workspace_id=workspace,id=key).first()
            if not run:
                return
            value = dict(status=run.status,done=run.done,total=run.total,log=run.log,
                         elapsed=int(((run.finished or now())-run.created).total_seconds()),
                         finished=bool(run.finished))
            db.session.remove()
            if previous!=value:
                yield "data: "+json.dumps(value)+"\n\n"
                previous = value
            else:
                yield ": keepalive\n\n"
            if value["finished"]:
                return
            time.sleep(1)
    return Response(stream(), mimetype="text/event-stream",headers={"X-Accel-Buffering":"no","Cache-Control":"no-cache"})
