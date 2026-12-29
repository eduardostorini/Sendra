"""Private OpenWA gateway. The browser never supplies a provider session ID or API key."""
import base64
import hashlib
import json
import mimetypes
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from flask import Blueprint, Response, abort, g, render_template, request, url_for
from sqlalchemy import func, or_
from werkzeug.utils import secure_filename

from .extensions import db
from .modules.contacts.models import Contact, ContactActivity

bp = Blueprint("whatsapp", __name__, url_prefix="/s/whatsapp")
MAX_FILE = 50 * 1024 * 1024


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


@bp.before_request
def scope():
    if not g.get("user") or not any(w.id == g.workspace_id for w in g.user.workspaces):
        abort(403)
    g.wa_name = "sendra-" + digest(g.workspace_id)
    if request.view_args.get("space", g.wa_name) != g.wa_name:
        abort(403)


@bp.after_request
def private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    return response


class GatewayError(Exception):
    def __init__(self, status):
        self.status = status


@bp.errorhandler(GatewayError)
def error(exc):
    message = {
        400: "O WhatsApp não aceitou esta operação. Confira o número, o formato e a conexão.",
        404: "Item não disponível no WhatsApp.",
        409: "A sessão mudou. Atualize a página.",
        413: "Arquivo acima do limite permitido.",
        429: "Muitas solicitações. Aguarde alguns segundos.",
        501: "Esta operação não está disponível no WhatsApp conectado.",
        504: "A resposta demorou. Confira a conversa antes de tentar novamente.",
    }.get(exc.status, "Não foi possível acessar o OpenWA. Verifique a conexão.")
    return {"error": message}, exc.status


def api(path="", body=None, binary=False):
    key = os.getenv("SENDRA_OPENWA_KEY")
    if not key:
        raise GatewayError(503)
    req = Request("http://openwa:2785/api/sessions" + path,
                  data=None if body is None else json.dumps(body).encode(),
                  headers={"X-API-Key": key, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=55 if binary or body else 18) as res:
            if binary:
                return res.read(MAX_FILE + 1), res.headers.get_content_type()
            return json.loads(res.read() or b"{}")
    except HTTPError as e:
        raise GatewayError(e.code if e.code in (400, 404, 409, 413, 429, 501, 504) else 502) from e
    except TimeoutError as e:
        raise GatewayError(504) from e
    except (URLError, OSError, ValueError) as e:
        raise GatewayError(502) from e


def session_for_workspace():
    db.session.remove()
    offset = 0
    while True:
        rows = api(f"?limit=1000&offset={offset}")
        for row in rows:
            if row["name"] == g.wa_name:
                return row
        if len(rows) < 1000:
            return None
        offset += len(rows)


def account(row):
    return digest(row["id"] + ":" + str(row.get("phone") or ""))


def connected(token):
    row = session_for_workspace()
    if not row or row["status"] != "ready" or token != account(row):
        raise GatewayError(409)
    return "/" + row["id"]


@bp.get("")
def page():
    return render_template("whatsapp.html", title="WhatsApp", active="whatsapp", space=g.wa_name, destination=destination())


@bp.post("/<space>/state")
def state(space):
    row = session_for_workspace()
    if not row:
        try:
            row = api("", {"name": space})
        except GatewayError as e:
            if e.status not in (400, 409):
                raise
            row = session_for_workspace()
            if not row:
                raise
    path = "/" + row["id"]
    if row["status"] in ("created", "disconnected", "failed") and not row.get("engineLoaded"):
        row = api(path + "/start", {})
    result = {"status": row["status"]}
    if row["status"] == "qr_ready":
        result["qr"] = api(path + "/qr")["qrCode"]
    if row["status"] == "ready":
        result.update(token=account(row), phone=row.get("phone"), name=row.get("pushName"))
    return result


def chat_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w.:-]{1,180}@(c\.us|s\.whatsapp\.net|lid|g\.us|newsletter|broadcast)", value):
        raise GatewayError(400)
    return value


def component(value):
    if not isinstance(value, str) or not value or len(value) > 600 or value in (".", ".."):
        raise GatewayError(400)
    return quote(value, safe="")


@bp.get("/<space>/<token>/media")
def media(space, token):
    prefix = connected(token)
    chat = component(chat_id(request.args.get("chat")))
    mid = component(request.args.get("id"))
    path = f"{prefix}/messages/{chat}/{mid}/media"
    try:
        data, mime = api(path, binary=True)
    except GatewayError as exc:
        if exc.status != 404:
            raise
        api(path, {})
        data, mime = api(path, binary=True)
    if len(data) > MAX_FILE:
        raise GatewayError(413)
    safe = re.fullmatch(r"(image/(png|jpeg|webp|gif)|audio/(ogg|mpeg|mp4|webm|wav|aac)|video/(mp4|webm|ogg))", mime)
    filename = secure_filename(request.args.get("name", "")) or "whatsapp" + (mimetypes.guess_extension(mime) or ".bin")
    disposition = "inline" if safe and not request.args.get("download") else "attachment"
    return Response(data, content_type=mime if safe else "application/octet-stream",
                    headers={"Content-Disposition": f'{disposition}; filename="{filename}"',
                             "Content-Security-Policy": "default-src 'none'; sandbox"})


def digits(value):
    return re.sub(r"\D", "", str(value or ""))


@bp.app_template_global()
def whatsapp_phone(value):
    raw = str(value or "").strip()
    if not re.fullmatch(r"[+()0-9.\s-]+", raw):
        return ""
    phone = digits(raw)
    if phone.startswith("00"):
        phone = phone[2:]
    elif not raw.startswith("+"):
        if phone.startswith("0") and len(phone) in (11, 12):
            phone = phone[1:]
        if len(phone) in (10, 11):
            phone = "55" + phone
    return phone if re.fullmatch(r"[1-9]\d{7,14}", phone) else ""


def destination():
    key = request.args.get("contact")
    if not key:
        return None
    contact = Contact.query.filter_by(workspace_id=g.workspace_id, id=key, deleted_at=None).first_or_404()
    phone = whatsapp_phone(contact.mobile_phone if request.args.get("field") == "mobile_phone" else contact.phone)
    if not phone:
        abort(404)
    return dict(phone=phone, name=contact.full_name, url=url_for("contacts.detail", contact_id=contact.id))


def card(c):
    return dict(id=c.id, name=c.full_name, company=c.company_name,
                phone=c.mobile_phone or c.phone, url=url_for("contacts.detail", contact_id=c.id))


def crm(token, chat, data):
    if chat.endswith(("@g.us", "@broadcast", "@newsletter")):
        return {"contacts": []}
    people = Contact.query.filter_by(workspace_id=g.workspace_id, deleted_at=None)
    ref = digest(token + ":" + chat)
    if "link" in data:
        person = people.filter_by(id=data["link"]).first_or_404()
        db.session.add(ContactActivity(contact_id=person.id, type="whatsapp_link",
            source="WhatsApp", description="WhatsApp chat linked",
            metadata_json={"ref": ref}))
        db.session.commit()
        return {"contact": card(person)}
    term = str(data.get("q") or "").strip()[:100]
    if term:
        fields = (Contact.first_name, Contact.last_name, Contact.email, Contact.company_name,
                  Contact.phone, Contact.mobile_phone)
        return {"contacts": [card(c) for c in people.filter(or_(*[
            field.icontains(term, autoescape=True) for field in fields
        ])).limit(20)]}
    previous = people.join(ContactActivity).filter(
        ContactActivity.type == "whatsapp_link",
        ContactActivity.metadata_json["ref"].as_string() == ref
    ).order_by(ContactActivity.id.desc()).first()
    if previous:
        return {"contact": card(previous)}
    phone = digits(data.get("phone") if chat.endswith("@lid") else chat.split("@")[0].split(":")[0])
    if not 8 <= len(phone) <= 15:
        return {"contacts": []}
    variants = {phone}
    if phone.startswith("55") and len(phone) in (12, 13):
        variants.add(phone[2:])
    numbers = []
    for column in (Contact.mobile_phone, Contact.phone):
        if db.engine.dialect.name == "postgresql":
            column = func.regexp_replace(column, "[^0-9]", "", "g")
        else:
            for separator in "+() -./":
                column = func.replace(column, separator, "")
        numbers.append(column)
    matches = people.filter(or_(*(number.in_(variants) for number in numbers))).limit(20).all()
    if len(matches) == 1:
        return {"contact": card(matches[0]), "matched": True}
    return {"contacts": [card(c) for c in matches]}


def stored_messages(prefix, chat, limit):
    # Baileys syncs to OpenWA's message store and does not implement engine history.
    items = []
    offset = 0
    seen = set()
    while offset < limit:
        size = min(100, limit - offset)
        page = api(f"{prefix}/messages?chatId={component(chat)}&limit={size}"
                   f"&offset={offset}&inlineMedia=false")
        rows = page["messages"]
        for row in rows:
            mid = row.get("waMessageId") or row["id"]
            if mid in seen:
                continue
            seen.add(mid)
            metadata = row.get("metadata") or {}
            item = {k: row.get(k) for k in ("author", "timestamp", "body", "type", "status")}
            item.update(id=mid, fromMe=row.get("direction") == "outgoing")
            for key in ("quotedMessage", "location", "poll", "contact"):
                if metadata.get(key):
                    item[key] = metadata[key]
            media = metadata.get("media") or {}
            if media or row.get("mediaMimetype") or row.get("mediaPath"):
                item["media"] = {"filename": media.get("filename"),
                                 "mimetype": media.get("mimetype") or row.get("mediaMimetype")}
            items.append(item)
        offset += len(rows)
        if not rows or offset >= page["total"]:
            break
    return list(reversed(items))


@bp.post("/<space>/<token>/<action>")
def operate(space, token, action):
    prefix = connected(token)
    data = request.get_json() if request.is_json else request.form
    if not isinstance(data, dict):
        raise GatewayError(400)
    if action == "logout":
        api(prefix + "/logout", {})
        return {"ok": True}
    if action in ("chats", "contacts"):
        offset = data.get("offset", 0)
        if not isinstance(offset, int) or offset < 0:
            raise GatewayError(400)
        return {"items": api(f"{prefix}/{action}?limit=1000&offset={offset}")}
    if action == "avatars":
        ids = data.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 5:
            raise GatewayError(400)
        ids = list(dict.fromkeys(chat_id(value) for value in ids))
        pictures = api(prefix + "/contacts/profile-pictures?ids=" +
                       ",".join(component(value) for value in ids))["pictures"]
        return {"pictures": {key: url if isinstance(url, str) and re.match(
            r"^https://(?:[a-z0-9-]+\.)+(?:whatsapp\.net|fbcdn\.net)/", url, re.I
        ) else None for key, url in pictures.items() if key in ids}}
    if action == "resolve":
        phone = str(data.get("phone", ""))
        if not re.fullmatch(r"[1-9]\d{7,14}", phone):
            raise GatewayError(400)
        result = api(prefix + "/contacts/check/" + phone)
        if not result.get("exists"):
            return {"error": "Este número não está registrado no WhatsApp."}, 422
        return {"id": chat_id(result.get("whatsappId") or phone + "@c.us")}
    if action == "directory":
        term = str(data.get("q", "")).strip()[:100]
        q = Contact.query.filter(Contact.workspace_id == g.workspace_id, Contact.deleted_at.is_(None),
            or_(Contact.phone != "", Contact.mobile_phone != ""))
        if term:
            q = q.filter(or_(*(field.icontains(term, autoescape=True) for field in
                (Contact.first_name, Contact.last_name, Contact.company_name, Contact.email, Contact.phone, Contact.mobile_phone))))
        return {"items": [card(c) for c in q.order_by(Contact.updated_at.desc()).limit(50)]}
    chat = chat_id(data.get("chatId"))
    if action == "crm":
        return crm(token, chat, data)
    if action == "history":
        limit = data.get("limit", 80)
        if not isinstance(limit, int) or not 1 <= limit <= 2000:
            raise GatewayError(400)
        return {"items": stored_messages(prefix, chat, limit)}
    payload = {"chatId": chat}
    if action == "read":
        if isinstance(data.get("messageIds"), list):
            payload["messageIds"] = data["messageIds"][-100:]
        api(prefix + "/chats/read", payload)
        return {"ok": True}
    if action == "forward":
        return api(prefix + "/messages/forward", dict(fromChatId=chat,
            toChatId=chat_id(data.get("to")), messageId=data.get("messageId")))
    if action == "edit":
        return api(prefix + "/messages/edit", dict(chatId=chat,
            messageId=data.get("messageId"), body=str(data.get("text", ""))[:4096]))
    if action == "react":
        payload.update(messageId=data.get("messageId"), emoji=data.get("emoji"))
        return api(prefix + "/messages/react", payload)
    if action != "send":
        abort(404)
    kind = data.get("kind", "text")
    if data.get("reply"):
        payload["quotedMessageId"] = data["reply"]
    if kind == "text":
        payload["text"] = str(data.get("text") or "").strip()
        if not 1 <= len(payload["text"]) <= 4096:
            raise GatewayError(400)
    elif kind in ("location", "contact", "poll"):
        keys = {"location": ["latitude", "longitude", "description"],
                "contact": ["contactName", "contactNumber"], "poll": ["name", "options", "allowMultipleAnswers"]}
        payload.update({k: data[k] for k in keys[kind] if k in data})
    elif kind == "album":
        photos = request.files.getlist("file")
        if not 2 <= len(photos) <= 30:
            raise GatewayError(400)
        payload.pop("quotedMessageId", None)
        payload["items"] = []
        remaining = MAX_FILE
        for photo in photos:
            if not photo.mimetype.startswith("image/"):
                raise GatewayError(400)
            raw = photo.read(remaining + 1)
            remaining -= len(raw)
            if remaining < 0:
                raise GatewayError(413)
            payload["items"].append(dict(mimetype=photo.mimetype, base64=base64.b64encode(raw).decode()))
        if data.get("caption"):
            payload["items"][0]["caption"] = data["caption"][:1024]
    elif kind in ("audio", "voice", "video", "image", "document", "sticker"):
        upload = request.files.get("file")
        if not upload:
            raise GatewayError(400)
        raw = upload.read(MAX_FILE + 1)
        if len(raw) > MAX_FILE:
            raise GatewayError(413)
        name = secure_filename(upload.filename or "")[:255] or "arquivo"
        payload.update(filename=name, mimetype=upload.mimetype or mimetypes.guess_extension(name)[0]
                       or "application/octet-stream", base64=base64.b64encode(raw).decode())
        if kind == "voice" or (kind == "video" and upload.mimetype != "video/mp4"):
            converted = api(prefix + "/media/convert/" + kind, {"base64": payload["base64"]})
            payload.update(base64=converted["base64"], mimetype=converted["mimetype"])
            if kind == "voice":
                kind = "audio"
                payload.update(ptt=True, filename="audio.ogg")
            else:
                payload["filename"] = "video.mp4"
        if data.get("caption"):
            payload["caption"] = data["caption"][:1024]
    else:
        raise GatewayError(400)
    return api(prefix + "/messages/send-" + kind, payload)
