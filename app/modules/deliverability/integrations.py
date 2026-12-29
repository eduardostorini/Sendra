"""Workspace-authorized probes and imports. Never persist raw email bodies."""
import csv
import imaplib
import io
import json
import re
import secrets
import zipfile
from email.message import EmailMessage
from ipaddress import ip_address

from defusedxml import ElementTree
from sqlalchemy import func

from app.extensions import db
from ..drip.inbox import inbox
from ..emails.mailbox import send_account
from .models import Outcome, Record, Asset, now
from .telemetry import explain, server_name


def test_mail(workspace, sender, mailboxes):
    if not mailboxes:
        raise ValueError("Selecione ao menos uma caixa com acesso IMAP autorizado.")
    for box in mailboxes:
        token = secrets.token_hex(16)
        row = Record(workspace_id=workspace,kind="Inbox",subject=box.address,
                     data=dict(domain=sender.address.split("@")[-1], provider=box.address.split("@")[-1],
                               server=server_name(sender), mailbox=box.id, token=token, folder="Aguardando", attempt=0))
        message = EmailMessage()
        message["From"], message["To"] = sender.address, box.address
        message["Subject"] = "Teste de entregabilidade · Sendra " + token
        message["Message-ID"] = f"<sendra-seed-{token}@{row.data['domain']}>"
        row.data.update(submission="Em andamento",ip=None)
        message.set_content("Esta é uma mensagem de verificação da caixa de monitoramento autorizada.")
        try:
            send_account(message.as_bytes(),sender.mail_settings)
            row.data.update(sent=True,submission="Aceito pelo serviço de envio")
        except Exception as error:
            row.data.update(folder="Falha de envio",submission="Falhou",error=type(error).__name__)
        db.session.add(row)
        db.session.commit()


def origin_ip(client, matches):
    """Use the last public hop reported by the receiving mailbox, without storing headers."""
    address = re.compile(r"\[([\da-fA-F:.]+)\]")
    status, parts = client.fetch(matches[0].split()[-1], "(BODY.PEEK[HEADER.FIELDS (RECEIVED)])")
    if status=="OK":
        for part in parts:
            if isinstance(part,tuple) and isinstance(part[1],bytes):
                for item in address.findall(part[1].decode("ascii",errors="ignore")):
                    try:
                        ip = ip_address(item)
                    except ValueError:
                        continue
                    if ip.is_global and not ip.is_multicast and not ip.is_reserved:
                        return str(ip)
    return None


def find_folder(box, token):
    with inbox(box.mail_settings) as connection:
        inspected = False
        typ, entries = connection.list()
        folders = {"INBOX":"Caixa principal"}
        if typ == "OK":
            for entry in entries[:150]:
                if not isinstance(entry,bytes):
                    continue
                path = entry.decode(errors="replace").split(' "/" ')[-1].strip('"')
                if not re.fullmatch(r"[\w /&.\[\]-]+",path):
                    continue
                if re.search("junk|spam|lixo",path,re.I):
                    folders[path]="Spam"
                elif re.search("promo",path,re.I):
                    folders[path]="Promoções"
        for path, label in sorted(folders.items(),key=lambda p:p[0]=="INBOX"):
            if connection.select('"'+path+'"',readonly=True)[0]!="OK":
                continue
            status, matches = connection.search(None,"HEADER","Subject",token)
            if status!="OK":
                continue
            if path=="INBOX":
                inspected = True
            if matches and matches[0]:
                try:
                    ip = origin_ip(connection,matches)
                except (IndexError, OSError, ValueError, AttributeError, TypeError, imaplib.IMAP4.error):
                    ip = None
                if path == "INBOX" and b"X-GM-EXT-1" in connection.capabilities:
                    ok, result = connection.search(None,"X-GM-RAW",'"category:promotions subject:'+token+'"')
                    if ok=="OK" and result[0]:
                        return "Promoções",ip
                return label,ip
        if not inspected:
            raise ValueError("Leitura da caixa principal inconclusiva.")
    return None, None


def refresh_inbox(workspace, senders):
    boxes = {a.id:a for a in senders}
    for row in Record.query.filter_by(workspace_id=workspace,kind="Inbox").order_by(Record.created.desc()).limit(100):
        data = dict(row.data)
        if data["folder"] not in ("Aguardando","Erro IMAP") or data.get("attempt",0)>=6:
            continue
        data["attempt"] += 1
        if not data.get("sent") or data.get("mailbox") not in boxes or boxes[data["mailbox"]].address!=row.subject:
            row.data = dict(data,folder="Acesso revogado")
            db.session.commit()
            continue
        try:
            folder, observed = find_folder(boxes[data["mailbox"]],data["token"])
            if observed:
                data["ip"] = observed
            if folder:
                data["found_at"] = now().isoformat()+"Z"
            data["folder"] = folder or ("Não localizado" if (now()-row.created).total_seconds()>=1800 or data["attempt"]>=6 else "Aguardando")
        except Exception:
            data["folder"] = "Erro IMAP"
        row.data = data
        db.session.commit()


def dmarc_report(raw, workspace):
    if raw.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if len(archive.infolist()) != 1 or archive.infolist()[0].file_size > 4000000:
                raise ValueError("Use um ZIP com apenas um XML de até 4 MB.")
            raw = archive.read(archive.infolist()[0])
    doc = ElementTree.fromstring(raw)
    domain = (doc.findtext("policy_published/domain") or "").strip().lower()
    if not Asset.query.filter_by(workspace_id=workspace,kind="domain",name=domain).first():
        raise ValueError("Cadastre o domínio da política neste workspace.")
    provider = doc.findtext("report_metadata/org_name","")
    report = doc.findtext("report_metadata/report_id","")
    if not provider or not report:
        raise ValueError("Informe um relatório agregado com identificação do emissor.")
    import hashlib
    subject = hashlib.sha256((provider+domain+report).encode()).hexdigest()
    if Record.query.filter_by(workspace_id=workspace,kind="DMARC",subject=subject).first():
        raise ValueError("Este relatório já foi importado.")
    for row in doc.findall("record/row"):
        ip = str(ip_address(row.findtext("source_ip","")))
        count = int(row.findtext("count","0"))
        if not 0<count<10**10:
            raise ValueError("Quantidade inválida.")
        detail = dict(domain=domain, ip=ip, count=count, provider=provider, report=report,
                      spf=row.findtext("policy_evaluated/spf"), dkim=row.findtext("policy_evaluated/dkim"),
                      action=row.findtext("policy_evaluated/disposition"), begin=doc.findtext("report_metadata/date_range/begin"),
                      end=doc.findtext("report_metadata/date_range/end"))
        db.session.add(Record(workspace_id=workspace,kind="DMARC",subject=subject,data=detail))
    if not doc.findall("record/row"):
        raise ValueError("O relatório não contém resultados.")


def feedback(workspace, rows):
    changed = 0
    for item in rows:
        if not isinstance(item,dict):
            raise ValueError("Confira o formato dos eventos.")
        token = re.fullmatch(r"<?sendra-(?:drip-)?([0-9a-f]{32})@[^>]+>?",str(item.get("message_id","")))
        if not token:
            continue
        outcome = Outcome.query.filter_by(workspace_id=workspace,token=token[1]).first()
        if not outcome:
            continue
        event = item.get("event")
        if event=="complaint":
            from app.saturation import complaint
            complaint(workspace, token[1])
            outcome.complaint = True
        elif event in ("hard","soft","rejected") and outcome.state!="hard":
            outcome.state = event
            outcome.response = str(item.get("response",""))[:4096]
            outcome.reason = explain(outcome.response)[0]
        elif event=="accepted" and outcome.state in ("sent","pending","soft"):
            outcome.state = event
            outcome.response = outcome.reason = None
        elif event=="accepted" and outcome.state=="accepted":
            pass
        else:
            continue
        if item.get("ip"):
            ip = ip_address(item["ip"])
            if ip.is_global and not ip.is_multicast and not ip.is_reserved:
                outcome.ip = str(ip)
        changed += 1
    return changed


def import_events(raw, workspace):
    content = raw.decode("utf-8-sig")
    from .connectors import provider_events
    rows = provider_events(content) if content.lstrip().startswith(("[","{")) else csv.DictReader(io.StringIO(content))
    try:
        imported = feedback(workspace,rows)
    except (TypeError, AttributeError, IndexError, KeyError, OverflowError, RecursionError, csv.Error) as error:
        raise ValueError("Formato de evento inválido. Confira os dados exportados pelo provedor.") from error
    if not imported:
        raise ValueError("Nenhum Message-ID do workspace corresponde ao arquivo.")
