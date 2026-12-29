"""Mailbox credentials and per-account delivery. Keep secrets out of browser payloads."""
import base64
import hashlib
import ipaddress
import re
import secrets
import smtplib
import socket
import ssl
from email import policy
from email.parser import BytesParser

import nh3
from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

from app.extensions import db
from ..drip.models import SendingAccount
from ..contacts.validators import normalize_email
from .message import clean_text


API_PROVIDERS = {"sendgrid": "SendGrid", "resend": "Resend", "postal": "Postal"}


def cipher():
    secret = current_app.secret_key
    if not secret or (not current_app.testing and len(secret) < 32):
        raise ValueError("Configure SECRET_KEY com pelo menos 32 caracteres.")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("mailbox:" + secret).encode()).digest()))


def password(settings, prefix):
    try:
        return cipher().decrypt(settings[prefix + "_password"].encode()).decode()
    except InvalidToken:
        raise ValueError("Informe a senha novamente.") from None


def hostname(value):
    host = value.strip().lower().encode("idna").decode()
    if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
        raise ValueError("Informe um domínio válido, sem porta ou caminho.")
    return host


def public_socket(host, port, timeout):
    # Pin the connection to the validated address while keeping the hostname for TLS.
    records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [row[4][0] for row in records]
    if not addresses or any(not ipaddress.ip_address(ip).is_global or ipaddress.ip_address(ip).is_multicast
                            for ip in addresses):
        raise ValueError("Use um servidor de e-mail público.")
    for ip in addresses:
        try:
            return socket.create_connection((ip, port), timeout=timeout)
        except OSError as exc:
            last = exc
    raise last


class SecureSMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        sock = public_socket(host, port, timeout)
        if self.implicit_tls:
            return self.context.wrap_socket(sock, server_hostname=host)
        return sock


def send_account(raw, settings):
    if settings.get("provider") == "postal":
        from .postal import send
        return send(raw, settings)
    if settings.get("provider") == "resend":
        from .resend import send
        return send(raw, settings)
    if settings.get("provider") == "sendgrid":
        from .sendgrid import send
        return send(raw, settings)
    host = settings["smtp_host"]
    client = SecureSMTP(timeout=18)
    client._host = host
    client.context = ssl.create_default_context()
    client.implicit_tls = settings["smtp_security"] == "ssl"
    try:
        code, _ = client.connect(host, settings["smtp_port"])
        if code != 220:
            raise ValueError("Servidor SMTP indisponível.")
        if not client.implicit_tls:
            client.starttls(context=client.context)
        client.login(settings["smtp_username"], password(settings, "smtp"))
        message = BytesParser(policy=policy.default).parsebytes(raw)
        refused = client.send_message(message)
        if message["To"].addresses[0].addr_spec in refused:
            raise ValueError("Destinatário recusado pelo SMTP.")
    finally:
        client.close()


def find_account(address):
    return SendingAccount.query.filter_by(address=address.strip().lower()).first() if address else None


def deliver_via(raw, account, fallback):
    if account and account.outgoing_service:
        send_account(raw, account.mail_settings)
    else:
        fallback(raw)


def configured(account):
    return bool((account and account.outgoing_service) or current_app.config.get("SMTP_HOST"))


def tracking_base(account):
    from .tracking import TrackingDomain, active_domain
    domain = (getattr(account, "mail_settings", None) or {}).get("tracking_domain")
    if domain:
        result = db.session.scalar(db.select(TrackingDomain.result).where(
            TrackingDomain.domain == domain
        ).limit(1))
        if result and active_domain(result) == domain:
            return "https://" + domain
    return current_app.config["CAMPAIGN_PUBLIC_URL"]


def signature_html(value):
    if len(value) > 32000:
        raise ValueError("A assinatura deve ter até 32.000 caracteres.")
    return nh3.clean(value, tags={"p","br","div","b","strong","i","em","u","strike","s","ul","ol","li",
                                  "blockquote","a","hr","span","h2","h3","pre","code","img"},
                     attributes={"a":{"href","title"}, "img":{"src","alt","width","height"},
                                 "*":{"style","align"}},
                     filter_style_properties={"text-align","font-weight","font-style","text-decoration","color"},
                     url_schemes={"https","http","mailto","tel"})


def parse_settings(form, saved, *, imap_only=False):
    domain = form.get("tracking_domain", "").strip()
    reply = form.get("reply_to", "").strip()
    settings = dict(reply_to=normalize_email(reply) if reply else "",
                    tracking_domain=hostname(domain.removeprefix("https://").rstrip("/")) if domain else "",
                    signature=signature_html(form.get("signature", "")),
                    unsubscribe=clean_text(form.get("unsubscribe", ""), 600))
    provider = form.get("provider", "smtp")
    if provider != "smtp" and provider not in API_PROVIDERS:
        raise ValueError("Escolha SMTP, SendGrid API, Resend API ou Postal API.")
    if provider in API_PROVIDERS and not imap_only:
        name = API_PROVIDERS[provider]
        secret_field = provider + "_password"
        if provider == "postal":
            host = hostname(form.get("postal_host", "").strip().removeprefix("https://").rstrip("/"))
            settings["postal_host"] = host
            if saved.get("postal_host") != host:
                if not form.get("postal_api_key", "").strip():
                    raise ValueError("Informe a chave de API para este servidor Postal.")
                settings["postal_token"] = secrets.token_urlsafe(32)
            else:
                settings["postal_token"] = saved["postal_token"]
        api_key = form.get(provider + "_api_key", "").strip()
        if api_key:
            pattern = {
                "postal": r"[!-~]+",
                "resend": r"re_[A-Za-z0-9_-]+",
                "sendgrid": r"SG\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+",
            }[provider]
            if len(api_key) > 256 or not re.fullmatch(pattern, api_key):
                raise ValueError(f"Confira a chave de API do {name}.")
            settings[secret_field] = cipher().encrypt(api_key.encode()).decode()
        elif saved.get("provider") == provider and saved.get(secret_field):
            settings[secret_field] = saved[secret_field]
        else:
            raise ValueError(f"Informe a chave de API do {name}.")
        settings["provider"] = provider
    for prefix, port in (("smtp", 587), ("imap", 993)):
        if prefix == "smtp" and (imap_only or provider != "smtp"):
            continue
        if prefix == "imap" and form.get("clear_imap"):
            continue
        def field(key):
            return form.get(prefix + "_" + key, "")
        if not field("host").strip():
            if field("username") or field("password") or saved.get(prefix + "_host") and not form.get("clear_" + prefix):
                raise ValueError("Informe o servidor " + prefix.upper() + " ou confirme a remoção.")
            continue
        host = hostname(field("host"))
        username = clean_text(field("username"), 320)
        try:
            number = int(form.get(prefix + "_port", port))
        except ValueError:
            raise ValueError("Porta inválida.") from None
        method = field("security") or ("ssl" if prefix == "imap" else "starttls")
        if not number or not 1 <= number <= 65535 or method not in ("ssl", "starttls") or not username:
            raise ValueError("Confira porta, usuário e criptografia " + prefix.upper() + ".")
        values = {prefix + "_host":host, prefix + "_username":username, prefix + "_port":number,
                  prefix + "_security":method}
        secret = field("password")
        if secret:
            if len(secret) > 2048 or any(c in secret for c in "\r\n\x00"):
                raise ValueError("Senha inválida.")
            encrypted = cipher().encrypt(secret.encode()).decode()
        else:
            encrypted = saved.get(prefix + "_password")
            if not encrypted or any(saved.get(k) != v for k,v in values.items()):
                raise ValueError("Informe a senha " + prefix.upper() + " para esta conexão.")
        settings.update(values)
        settings[prefix + "_password"] = encrypted
    return settings
