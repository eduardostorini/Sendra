import base64
import binascii
import json
import mimetypes
import re
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from html import escape
from urllib.parse import urlsplit

from flask import render_template
from markupsafe import Markup

from .catalog import BLOCKS, THEME
from ..contacts.custom_fields import definitions, field_directory
from ..segments.filters import IMPORT_FIELDS
from ..contacts.validators import normalize_email


FONTS = ("Arial", "Georgia", "Verdana", "Tahoma", "Trebuchet MS", "Courier New")
RANGES = {"width": (360, 760), "padding": (0, 70), "space": (0, 100),
          "size": (10, 80), "radius": (0, 60), "height": (1, 150)}
TOKENS = ("first_name", "last_name", "email", "company_name")
# Drafts can contain either {first_name} or the shorter {firstname}.
TOKEN_FIELDS = {key.replace("_", ""): key for key in TOKENS}
TOKEN_FIELDS.update({key: key for key in TOKENS})
VARIABLE = re.compile(r"\{([a-zA-Z_][a-zA-Z_0-9]*)(?:\|([^{}\r\n]*))?\}")
SAMPLE = dict(first_name="Alex", last_name="Morgan", email="alex@example.org", company_name="Acme")
MAX_BYTES = 20 * 1024 * 1024
MAX_FILES = 10


def clean_text(value, limit=255):
    if not isinstance(value, str) or len(value) > limit or re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError(f"Use one line with at most {limit} characters.")
    return value.strip()


def clean_url(value, image=False):
    if not value:
        return ""
    if image and value.startswith("data:image/"):
        match = re.fullmatch(r"data:image/(png|gif|jpeg|webp);base64,([a-zA-Z0-9+/=]+)", value)
        if not match or len(value) > 2800000:
            raise ValueError("Use a PNG, JPG, GIF or WebP image up to 2 MB.")
        try:
            data = base64.b64decode(match[2], validate=True)
        except binascii.Error as error:
            raise ValueError("Invalid image.") from error
        signatures = {"png": b"\x89PNG\r\n\x1a\n", "jpeg": b"\xff\xd8\xff", "gif": b"GIF8", "webp": b"RIFF"}
        if not data.startswith(signatures[match[1]]) or (match[1] == "webp" and data[8:12] != b"WEBP"):
            raise ValueError("Invalid image format.")
        return value
    value = clean_text(value, 2048)
    url = urlsplit(value)
    if url.scheme in ("http", "https") and url.hostname:
        return value
    if not image and url.scheme in ("tel", "mailto") and url.path:
        return value
    raise ValueError("Use an absolute HTTP or HTTPS URL.")


def fields(values, defaults):
    if not isinstance(values, dict):
        raise ValueError("Invalid design fields.")
    result = {}
    for key, default in defaults.items():
        value = values.get(key, default)
        if key in RANGES:
            low, high = (10, 100) if key == "width" and "kind" in values else RANGES[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key.title()} must be between {low} and {high}.")
        elif key in ("ink", "paper", "background", "accent", "color"):
            if not isinstance(value, str) or not re.fullmatch(r"#[a-fA-F0-9]{6}", value):
                raise ValueError("Choose a valid color.")
        elif key == "font":
            if value not in FONTS:
                raise ValueError("Choose a supported font.")
        elif key == "align":
            if value not in ("left", "center", "right"):
                raise ValueError("Choose an alignment.")
        elif key in ("url", "link"):
            if not isinstance(value, str):
                raise ValueError("Invalid link.")
            value = clean_url(value, image=values.get("kind") == "image" and key == "url")
        elif not isinstance(value, str) or len(value) > 12000 or "\x00" in value:
            raise ValueError("Use at most 12,000 characters per text block.")
        result[key] = value
    return result


def clean_design(data):
    if not isinstance(data, dict) or not isinstance(data.get("blocks"), list) or len(data["blocks"]) > 80:
        raise ValueError("Use up to 80 content blocks.")
    if len(json.dumps(data)) > 12000000:
        raise ValueError("Design exceeds 12 MB. Use hosted images or smaller files.")
    blocks = []
    for item in data["blocks"]:
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str) or item["kind"] not in BLOCKS:
            raise ValueError("Unknown block type.")
        kind = item["kind"]
        blocks.append(dict(kind=kind, **fields(item, BLOCKS[kind])))
    return {"theme": fields(data.get("theme", {}), THEME), "blocks": blocks}


def clean_headers(rows):
    if not isinstance(rows, list) or len(rows) > 30:
        raise ValueError("Use up to 30 custom headers.")
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid header.")
        name = clean_text(row.get("name"), 70)
        value = clean_text(row.get("value"), 900)
        if not name and not value:
            continue
        if not re.fullmatch(r"X-[A-Z0-9-]+|List-(?:ID|Help|Archive|Subscribe|Unsubscribe|Unsubscribe-Post)|Feedback-ID",
                            name, re.IGNORECASE | re.ASCII) or not value:
            raise ValueError("Use an X-, List-Unsubscribe, List-ID or Feedback-ID header and a value.")
        result.append(dict(name=name, value=value))
    return result


def campaign_fields():
    fields, _ = field_directory()
    return {key: label for key, label in fields.items() if key not in TOKEN_FIELDS}


def recipient_values(contact, attributes=None, *, custom_keys=None):
    if contact is None:
        return {**dict.fromkeys(definitions(), ""), **SAMPLE}
    if custom_keys is None:
        custom_keys = definitions(contact.workspace_id)
    attributes = attributes or {}
    values = {key: attributes.get(key) for key in custom_keys}
    values.update({key: value for key, value in attributes.items() if key in IMPORT_FIELDS})
    values.update({key: getattr(contact, key) for key in TOKENS})
    return values


def personalize(text, values):
    def replace(match):
        name = match[1].lower()
        key = TOKEN_FIELDS.get(name, name)
        if key not in values and key not in TOKEN_FIELDS and key not in IMPORT_FIELDS:
            return match[0]
        value = values.get(key)
        if value is None or not str(value).strip():
            return match[2] or ""
        return str(value)

    return VARIABLE.sub(replace, text)


def rich(text, values):
    # Escape user content before adding the editor's inline formatting.
    text = escape(personalize(text, values))
    for token, tag in (("**", "strong"), ("__", "u"), ("*", "em")):
        text = re.sub(re.escape(token) + r"(.+?)" + re.escape(token), rf"<{tag}>\1</{tag}>", text)
    return Markup(text.replace("\n", "<br>"))


def render_body(design, preheader, values, editing=False, tracking_url=None):
    return render_template("emails/body.html", theme=design["theme"], blocks=design["blocks"], tracking_url=tracking_url,
                           preheader=personalize(preheader, values), editing=editing,
                           rich=lambda text: rich(text, values))


def delivery_options(draft, contact, attributes):
    sender = draft.from_address
    name = draft.from_name
    if contact:
        if contact.email_status in ("Bounced", "Invalid") or contact.subscription_status in ("Blocked", "Blacklisted"):
            raise ValueError("This contact is blocked or has bounced.")
        if contact.subscription_status in ("Unsubscribed", "Manually Unsubscribed") and not draft.include_unsubscribed:
            raise ValueError("This contact has unsubscribed.")
        if draft.use_owner:
            owner = attributes.get("owner_email") or attributes.get("owner") or ""
            label, address = parseaddr(owner if isinstance(owner, str) else "")
            if "@" in address:
                sender = normalize_email(address)
                name = clean_text(label or attributes.get("owner_name") or "", 180)
    return name, sender


def message_file(draft, contact=None, attributes=None, *, user_address=None, custom_keys=None, delivery=None, automation=None):
    name, sender = delivery_options(draft, None if user_address else contact, attributes or {})
    if not sender or not draft.subject:
        raise ValueError("Enter a subject and a From address to export the message.")
    values = recipient_values(contact, attributes, custom_keys=custom_keys)
    message = EmailMessage()
    message["Subject"] = clean_text(personalize(draft.subject, values), 1000)
    message["From"] = formataddr((name, sender))
    from .mailbox import find_account, tracking_base
    from .footer import footer
    account = find_account(draft.from_address) if contact or user_address else None
    message["To"] = normalize_email(user_address or (contact.email if contact else SAMPLE["email"]))
    if draft.reply_to:
        message["Reply-To"] = draft.reply_to
    if draft.bcc and not user_address:
        message["Bcc"] = draft.bcc
    for header in draft.headers:
        message[header["name"]] = header["value"]
    design = draft.design
    params = {}
    if automation or draft.is_campaign:
        from app.utm import parameters, tagged_design
        channel = "automation" if automation else "broadcast"
        owner = automation or draft
        params = parameters(owner.workspace_id, channel, automation.name if automation else draft.internal_name,
                            owner.id, draft.subject, design.get("utm_mode"))
        design = tagged_design(design, params)
    tracking_url = None
    if delivery:
        message["Message-ID"] = f"<sendra-{delivery.token}@{sender.rsplit('@', 1)[1]}>"
        base = tracking_base(account)
        if base.startswith(("https://", "http://")):
            tracking_url = f"{base}/campaign-events/{delivery.token}"
            delivery.opened = delivery.clicked = False
            delivery.links = []
            design = dict(design, blocks=[dict(block) for block in design["blocks"]])
            for block in design["blocks"]:
                key = "link" if block["kind"] == "image" else "url"
                if block.get(key, "").startswith(("https://", "http://")):
                    delivery.links.append(block[key])
                    block[key] = f"{tracking_url}/{len(delivery.links)-1}"
    plain = []
    for item in design["blocks"]:
        plain.append("\n".join(personalize(item[key], values) for key in (
            "label", "text", "body", "left_title", "left", "right_title", "right", "author", "alt", "link", "url"
        ) if item.get(key) and not item[key].startswith("data:")))
    plain_footer, html_footer = footer(message, account, values, contact, delivery, utm=params)
    if plain_footer:
        plain.append(plain_footer)
    message.set_content("\n\n".join(plain))
    body = render_body(design, draft.preheader, values, tracking_url=tracking_url)
    if html_footer:
        body = body.replace("</body>", str(html_footer) + "</body>", 1)
    images = []
    for item in draft.design["blocks"]:
        if item["kind"] == "image" and item["url"].startswith("data:"):
            url = item["url"]
            prefix, content = url.split(",", 1)
            cid = f"image{len(images)}@sendra.local"
            body = body.replace(url, "cid:" + cid)
            images.append((cid, prefix.split("/")[1].split(";")[0], base64.b64decode(content)))
    message.add_alternative(body, subtype="html")
    for cid, subtype, data in images:
        message.get_payload()[-1].add_related(data, maintype="image", subtype=subtype, cid=f"<{cid}>")
    for attachment in draft.attachments:
        mime = mimetypes.guess_type(attachment.filename)[0] or "application/octet-stream"
        main, subtype = mime.split("/", 1)
        message.add_attachment(attachment.content, maintype=main, subtype=subtype, filename=attachment.filename)
    return message.as_bytes()
