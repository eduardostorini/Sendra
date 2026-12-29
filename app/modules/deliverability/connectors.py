"""Fixed HTTPS endpoints, workspace credentials and event normalization."""
import csv
import io
import json
import re
from ipaddress import ip_address

from app.extensions import db
from ..emails.postal import PostalConnection
from ..emails.mailbox import hostname
from .models import Record


def request_json(host, path, key, payload=None):
    if not re.fullmatch(r"[!-~]{6,4096}", key):
        raise ValueError("Credencial inválida")
    client = PostalConnection(host,timeout=6)
    try:
        headers = {"Authorization":"Bearer "+key, "Accept":"application/json", "User-Agent":"Sendra/1.0"}
        if payload is None:
            client.request("GET",path,headers=headers)
        else:
            headers["Content-Type"]="application/json"
            client.request("POST",path,body=json.dumps(payload).encode(),headers=headers)
        response = client.getresponse()
        if response.status!=200:
            raise ValueError("Acesso indisponível")
        raw = response.read(524289)
        if len(raw)>524288:
            raise ValueError("Resposta excedeu o limite")
        value = json.loads(raw)
        if not isinstance(value,dict):
            raise ValueError("Resposta desconhecida")
        return value
    finally:
        client.close()


def ipinfo(ip, token):
    """IPinfo Core endpoint. Lite responses may omit city and coordinates."""
    address = ip_address(ip)
    if not address.is_global or address.is_multicast:
        raise ValueError
    raw = request_json("api.ipinfo.io", "/lookup/"+str(address),token)
    if raw.get("ip")!=str(address):
        raise ValueError
    geo = raw.get("geo") or {}
    network = raw.get("as") or {}
    values = dict(country=geo.get("country"), code=geo.get("country_code"), region=geo.get("region"),
                  city=geo.get("city"), org=network.get("name"), asn=network.get("asn"), location_source="IPinfo")
    if isinstance(geo.get("latitude"),(int,float)) and isinstance(geo.get("longitude"),(int,float)):
        if -90<=geo["latitude"]<=90 and -180<=geo["longitude"]<=180:
            values.update(lat=geo["latitude"],lon=geo["longitude"])
    return {key:value for key,value in values.items() if value is not None}


def postmaster(workspace, name, key):
    from .models import Asset
    if not Asset.query.filter_by(workspace_id=workspace,name=name,kind="domain").first():
        raise ValueError("Domínio fora do workspace.")
    from datetime import date, timedelta
    def calendar(day):
        return {"year":day.year,"month":day.month,"day":day.day}

    end = date.today()-timedelta(days=1)
    metrics = [{"name":"spam","baseMetric":{"standardMetric":"SPAM_RATE"}}]
    for method in ("spf","dkim","dmarc"):
        metrics.append(dict(name=method,baseMetric=dict(standardMetric="AUTH_SUCCESS_RATE"),
                            filter=f'auth_type = "{method}"'))
    body = dict(metricDefinitions=metrics,aggregationGranularity="DAILY",pageSize=100,
                timeQuery={"dateRanges":{"dateRanges":[{"start":calendar(end-timedelta(days=29)),"end":calendar(end)}]}})
    days = {}
    for _ in range(4):
        response = request_json("gmailpostmastertools.googleapis.com",
                                "/v2/domains/"+hostname(name)+"/domainStats:query",key,body)
        for point in response.get("domainStats",[]):
            stamp = point.get("date",{})
            if not stamp:
                continue
            day=date(stamp["year"],stamp["month"],stamp["day"]).isoformat()
            metric = str(point.get("metric","")).split("/")[-1]
            number = point.get("value",{}).get("doubleValue")
            if metric in ("spam","spf","dkim","dmarc") and isinstance(number,(int,float)) and 0<=number<=1:
                days.setdefault(day,{})[metric] = round(number*100,4)
        if not response.get("nextPageToken"):
            break
        body["pageToken"]=response["nextPageToken"]
    for day, values in days.items():
        subject = name+" · "+day
        row = Record.query.filter_by(workspace_id=workspace,kind="Postmaster",subject=subject).first()
        if not row:
            row = Record(workspace_id=workspace,kind="Postmaster",subject=subject)
            db.session.add(row)
        row.data = dict(values,domain=name,provider="Gmail",date=day)
    return len(days)


def provider_events(content):
    """Read exported event notifications without trusting an arbitrary message or workspace ID."""
    loaded = json.loads(content)
    for entry in (loaded if isinstance(loaded,list) else [loaded]):
        if not isinstance(entry,dict):
            raise ValueError("Evento inválido.")
        if entry.get("Type")=="Notification" and isinstance(entry.get("Message"),str):
            entry = json.loads(entry["Message"])
            if not isinstance(entry,dict):
                raise ValueError("Corpo de evento inválido.")
        if "event-data" in entry:
            entry = entry["event-data"]
        if not isinstance(entry,dict):
            raise ValueError("Evento inválido.")
        if "message_id" in entry:
            yield entry
            continue
        raw = entry.get("eventType") or entry.get("notificationType") or entry.get("event","")
        event = str(raw).lower()
        mail = entry.get("mail") or {}
        headers = {str(h["name"]).lower():h["value"] for h in mail.get("headers",[]) if isinstance(h,dict) and "name" in h and "value" in h}
        headers.update({str(k).lower():v for k,v in (entry["message"].get("headers",{}) if isinstance(entry.get("message"),dict) else {}).items()})
        ident = headers.get("message-id") or entry.get("smtp-id") or entry.get("smtp_id")
        if not ident:
            continue
        response = entry.get("response") or entry.get("reason") or ""
        ip = entry.get("sending-ip") or entry.get("ip")
        if event=="delivery":
            response = entry.get("delivery",{}).get("smtpResponse")
            ip = entry.get("delivery",{}).get("reportingMTA")
            if not re.fullmatch(r"[\da-fA-F:.]+",str(ip)):
                ip = None
            event = "accepted"
        elif event=="bounce" and entry.get("bounce"):
            bounce = entry["bounce"]
            event = "soft" if bounce.get("bounceType")=="Transient" else "hard"
            recipients = bounce.get("bouncedRecipients") or [{}]
            response = recipients[0].get("diagnosticCode","")
        elif event=="failed":
            details = entry.get("delivery-status",{})
            response = str(details.get("code",""))+" "+str(details.get("message",""))
            event = "soft" if entry.get("severity")=="temporary" else "hard"
        mapped = {"delivered":"accepted","spamreport":"complaint","complained":"complaint","deferred":"soft",
                  "bounce":"hard","dropped":"rejected","blocked":"rejected"}
        yield dict(event=mapped.get(event,event), message_id=ident, response=response, ip=ip)


def network_report(workspace, raw):
    """Import a licensed network report. Keep provider aggregates separate from sent messages."""
    from .models import Asset
    fields = {"ip","date","volume","complaints","reputation"}
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if not fields.issubset(reader.fieldnames or []):
        raise ValueError("Use as colunas ip, date, volume, complaints e reputation.")
    import datetime
    ips = {a.name for a in Asset.query.filter_by(workspace_id=workspace,kind="ip")}
    count = 0
    for item in reader:
        address = str(ip_address(item["ip"]))
        if address not in ips:
            raise ValueError("Informe somente IPs monitorados neste workspace.")
        day = datetime.date.fromisoformat(item["date"])
        volume, complaints = int(item["volume"]), int(item["complaints"])
        if not 0<=complaints<=volume<=10**11:
            raise ValueError("Confira os totais do relatório.")
        subject = address+" · "+day.isoformat()
        record = Record.query.filter_by(workspace_id=workspace,kind="SNDS",subject=subject).first()
        if not record:
            record = Record(workspace_id=workspace,kind="SNDS",subject=subject)
            db.session.add(record)
        record.data = dict(ip=address, date=day.isoformat(), volume=volume, complaints=complaints, reputation=item["reputation"][:80])
        count+=1
    if not count:
        raise ValueError("Nenhuma linha para importar.")
