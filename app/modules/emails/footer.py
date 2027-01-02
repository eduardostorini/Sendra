"""Shared signature, tracked links and recipient-specific opt-out."""
import re
import hashlib
from html import escape, unescape
from html.parser import HTMLParser

from flask import current_app
from itsdangerous import URLSafeSerializer
from markupsafe import Markup

from .mailbox import signature_html, tracking_base
from .message import personalize, SAMPLE


def unsubscribe_signer():
    return URLSafeSerializer(current_app.secret_key, salt="sendra-mail-unsubscribe-v1")


def track_link(url, job, base):
    if job is None or not base or not url.startswith(("http://", "https://")):
        return url
    job.links = [*(job.links or []), url]
    return f"{base}/campaign-events/{job.token}/{len(job.links)-1}"


class PlainSignature(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("div", "br", "p", "li", "blockquote", "hr"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def footer(message, account, values, contact=None, job=None, *, utm=None):
    options = getattr(account, "mail_settings", None) or {}
    if not options:
        return "", ""
    if options.get("reply_to") and not message.get("Reply-To"):
        message["Reply-To"] = options["reply_to"]
    base = tracking_base(account)
    safe_values = {key: escape(str(value), quote=True) if value is not None else "" for key,value in values.items()}
    from app.utm import tag_html
    signature = tag_html(signature_html(personalize(options.get("signature", ""), safe_values)), utm)
    if base and job is not None:
        def link(match):
            return 'href="' + escape(track_link(unescape(match[1]), job, base)) + '"'
        signature = re.sub(r'href="(https?://[^"]+)"', link, signature)
    parser = PlainSignature()
    parser.feed(signature)
    text = "".join(parser.parts).strip()
    if base and "unsubscribe" in options:
        token = unsubscribe_signer().dumps([contact.id, hashlib.sha256((contact.id + contact.email).encode()).hexdigest()] if contact and contact.email else [])
        url = f"{base}/campaign-events/unsubscribe/{token}"
        if contact and not message.get("List-Unsubscribe"):
            message["List-Unsubscribe"] = "<" + url + ">"
            if not message.get("List-Unsubscribe-Post"):
                message["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        phrase = personalize(options["unsubscribe"], values).strip()
        first = re.search(r"\bdescadastrar-se\b", phrase, re.I)
        if first:
            phrase = phrase[:first.end()] + re.sub(r"\bdescadastrar-se\b", "", phrase[first.end():], flags=re.I)
        if not re.search("descadastrar-se", phrase, re.I):
            phrase = (phrase + " Descadastrar-se").strip()
        html = re.sub("descadastrar-se", lambda m:f'<a href="{escape(url)}">{m[0]}</a>', escape(phrase), count=1, flags=re.I)
        signature += '<p style="font-size:12px;color:#666">' + html + '</p>'
        text += "\n\n" + phrase + " " + url
    return text, Markup(signature)


def decorate(message, account, contact, values=None, job=None, *, rich_body=None, utm=None):
    if not rich_body and not getattr(account, "mail_settings", None) and job is None:
        return
    base = tracking_base(account)
    open_job = job if getattr(job, "track_opens", True) is not False else None
    if getattr(job, "track_clicks", True) is False:
        job = None
    text, html = footer(message, account, values or SAMPLE, contact, job, utm=utm)
    body = message.get_content().rstrip("\n")
    if not rich_body and not html and not (base and (job or open_job)):
        return
    if rich_body:
        content = re.sub(r'href="(https?://[^"]+)"',
                         lambda m: 'href="' + escape(track_link(unescape(m[1]), job, base)) + '"',
                         rich_body)
    else:
        chunks = re.split(r"(https?://[^\s<>]+)", body)
        content = "".join(
            f'<a href="{escape(track_link(part, job, base))}">{escape(part)}</a>' if index % 2 else escape(part)
            for index, part in enumerate(chunks)
        ).replace("\n", "<br>")
    message.set_content((body + "\n\n" + text).strip())
    pixel = f'<img src="{base}/campaign-events/{open_job.token}/open.gif" width="1" height="1" alt="">' if base and open_job else ""
    message.add_alternative('<html><body>'+content+'<br><br>'+str(html)+pixel+'</body></html>', subtype="html")
