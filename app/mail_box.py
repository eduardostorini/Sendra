import hashlib
import imaplib
import re
from email import policy
from email.parser import BytesParser

import nh3
from flask import Blueprint, abort, flash, redirect, render_template, request
from sqlalchemy import func, or_

from .extensions import db, workspace_key
from .modules.contacts.models import Contact, ContactActivity
from .modules.deals.models import Deal, DealEvent, Pipeline, Stage
from .modules.drip.inbox import inbox
from .modules.drip.models import SendingAccount

mail_box = Blueprint("mail_box", __name__, url_prefix="/s/mail-box")
HEADERS = "(UID BODY.PEEK[HEADER.FIELDS (FROM CONTENT-TYPE X-FAILED-RECIPIENTS SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED)])"


@mail_box.after_request
def private(response):
    response.cache_control.no_store = True
    return response


def fetch(conn, ids, fields):
    status, rows = conn.uid("fetch", ids, fields)
    if status != "OK":
        raise ValueError()
    for row in rows:
        if isinstance(row, tuple) and isinstance(row[1], bytes):
            match = re.search(rb"UID (\d+)", row[0])
            if match:
                yield match[1].decode(), BytesParser(policy=policy.default).parsebytes(row[1])


def sender(mail):
    from .mail_bounces import candidate
    if candidate(mail):
        return
    if mail.get("Auto-Submitted", "no").lower() != "no":
        return
    if not (mail.get("In-Reply-To") or mail.get("References")):
        return
    if len(mail.get_all("From", [])) == 1:
        addresses = mail["From"].addresses
        if len(addresses) == 1 and addresses[0].domain:
            return addresses[0].addr_spec.lower()


def preview(message):
    part = message.get_body(preferencelist=("plain", "html"))
    if not part:
        return "Sem texto disponível."
    try:
        body = part.get_content()
    except LookupError:
        body = part.get_payload(decode=True).decode("utf8", "replace")
    if part.get_content_type() == "text/html":
        from html import unescape
        body = unescape(nh3.clean(body, tags=set()))
    return body.strip() or "Sem texto disponível."


def matching(headers):
    addresses = {address for _, _, address in headers if address}
    result = {}
    if addresses:
        contacts = Contact.query.filter_by(workspace_id=workspace_key(), deleted_at=None).filter(
            or_(func.lower(Contact.email).in_(addresses), func.lower(Contact.secondary_email).in_(addresses)))
        for contact in contacts:
            for value in {contact.email, contact.secondary_email}:
                if value and value.lower() in addresses:
                    result.setdefault(value.lower(), {})[contact.id] = contact
    return result


def save_reply(item, deals):
    contact = item["contacts"].get(request.form.get("contact"))
    if not contact:
        abort(400)
    deal = None
    if request.form.get("deal"):
        deal = deals.filter(Deal.id == request.form.get("deal", type=int)).first_or_404()
    key = item["key"]
    previous = ContactActivity.query.filter_by(contact_id=contact.id, source="Mail Box").filter(
        ContactActivity.metadata_json["reply"].as_string() == key).first()
    summary = f'{item["address"]} · {item["subject"]} · {item["date"]}'
    if not previous:
        previous = ContactActivity(contact_id=contact.id, source="Mail Box", type="email_reply",
                                   description=summary[:500], metadata_json={"reply": key, "deals": []})
        db.session.add(previous)
    linked = previous.metadata_json["deals"]
    if deal and deal.id not in linked:
        if contact not in deal.contacts:
            deal.contacts.append(contact)
        db.session.add(DealEvent(deal_id=deal.id, kind="note", body=("Mail Box · " + summary)[:500]))
        previous.metadata_json = {"reply": key, "deals": linked + [deal.id]}
    db.session.commit()
    flash("Resposta vinculada ao contato" + (" e ao deal." if deal else "."), "success")
    return redirect(request.full_path)


def bounce_page(accounts, account, page, q, unread, selected):
    from .mail_bounces import candidate, reports
    rows, items, detail, more, error = [], [], None, False, None
    try:
        with inbox(account.mail_settings) as conn:
            status, data = conn.uid("search", None, "UNSEEN" if unread else "ALL")
            if status != "OK":
                raise ValueError()
            ids = data[0].split()[::-1]
            more = len(ids) > page * 200
            batch = ids[(page-1)*200:page*50]
            validity = conn.response("UIDVALIDITY")[1][0]
            if batch:
                batch = [uid.encode() for uid, header in fetch(conn, b",".join(batch), HEADERS)
                         if candidate(header)]
            for start in range(0, len(batch), 10):
                for uid, mail in fetch(conn, b",".join(batch[start:start+10]), "(UID BODY.PEEK[]<0.131072>)"):
                    for row in reports(mail):
                        identity = (account.id, validity, uid, row["address"], "bounce")
                        row.update(key=hashlib.sha256(repr(identity).encode()).hexdigest(),
                                   subject=str(mail.get("Subject") or "Delivery report"),
                                   date=str(mail.get("Date", "")), uid=int(uid))
                        rows.append(row)
    except (OSError, imaplib.IMAP4.error, ValueError, KeyError, IndexError):
        error = "Could not load delivery reports. Check the IMAP account and try again."
    people = matching([(None, None, row["address"]) for row in rows])
    for row in sorted(rows, key=lambda r: r["uid"], reverse=True):
        contacts = people.get(row["address"])
        if not contacts:
            continue
        names = " ".join(c.full_name for c in contacts.values())
        if q.casefold() not in (" ".join([names, row["address"], row["subject"], row["kind"], row["code"], row["reason"]])).casefold():
            continue
        row["contacts"] = contacts
        items.append(row)
        if selected == row["key"]:
            detail = row
    return render_template("mail_box.html", active="mail-box", title="Mail Box", accounts=accounts,
                           account=account, rows=items, detail=detail, page=page, more=more, error=error,
                           deals=[], q=q, unread=int(unread), bounces=True)


@mail_box.route("", methods=["GET", "POST"])
def index():
    accounts = {a.id: a for a in SendingAccount.available() if (a.mail_settings or {}).get("imap_host")}
    account = accounts.get(request.args.get("account", type=int)) or next(iter(accounts.values()), None)
    page = max(1, request.args.get("page", 1, type=int))
    q = request.args.get("q", "").strip()[:150]
    unread = request.args.get("unread", "1") != "0"
    selected = request.args.get("key")
    if account and request.args.get("folder") == "bounces":
        if request.method != "GET":
            abort(405)
        return bounce_page(accounts, account, page, q, unread, selected)
    items, detail, more, error = [], None, False, None
    deals = Deal.query.join(Deal.stage).join(Stage.pipeline).filter(Pipeline.workspace_id == workspace_key())
    if account:
        try:
            with inbox(account.mail_settings) as conn:
                status, data = conn.uid("search", None, "UNSEEN" if unread else "ALL")
                if status != "OK":
                    raise ValueError()
                ids = data[0].split()[::-1]
                more = len(ids) > page * 100
                batch = ids[(page-1)*100:page*100]
                headers = [(uid, m, sender(m)) for uid, m in fetch(conn, b",".join(batch), HEADERS)] if batch else []
                people = matching(headers)
                validity = conn.response("UIDVALIDITY")[1][0]
                for uid, mail, address in sorted(headers, key=lambda x: int(x[0]), reverse=True):
                    if address not in people:
                        continue
                    subject = str(mail.get("Subject") or "(Sem assunto)")
                    contacts = people[address]
                    names = " ".join(c.first_name + " " + (c.last_name or "") for c in contacts.values())
                    if q.casefold() not in f"{names} {address} {subject}".casefold():
                        continue
                    identity = (account.id, validity, uid, address, str(mail.get("Message-ID")))
                    key = hashlib.sha256(repr(identity).encode()).hexdigest()
                    item = dict(key=key, subject=subject, address=address, contacts=contacts, date=str(mail.get("Date", "")))
                    items.append(item)
                    if selected == key:
                        detail = item
                        if request.method == "GET":
                            body = next(fetch(conn, uid, "(UID BODY.PEEK[]<0.262144>)"), None)
                            if not body or sender(body[1]) != address:
                                abort(404)
                            detail["body"] = preview(body[1])
        except (OSError, imaplib.IMAP4.error, ValueError, KeyError, IndexError):
            error = "Falha ao consultar o IMAP. Confira a conta e tente novamente."
            detail = None
    if selected and not detail and not error:
        error = "Resposta indisponível neste filtro. Atualize a lista."
    if request.method == "POST" and detail:
        return save_reply(detail, deals)
    return render_template("mail_box.html", active="mail-box", title="Mail Box", accounts=accounts,
                           account=account, rows=items, detail=detail, page=page, more=more, error=error,
                           deals=deals.order_by(Deal.name).all() if detail else [], q=q, unread=int(unread))
