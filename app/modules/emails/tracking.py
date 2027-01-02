"""DNS and HTTPS checks shared by the dashboard and the certificate agent."""
import http.client
import ssl
import time
from urllib.parse import urlsplit

import dns.resolver
from flask import Blueprint, current_app, flash, redirect, render_template, request, session
from sqlalchemy import select

from app.extensions import db, workspace_key
from sqlalchemy.exc import IntegrityError
from ..drip.models import SendingAccount
from .mailbox import hostname, public_socket

tracking = Blueprint("tracking", __name__, url_prefix="/s/tracking")
REFRESH = 3600
MAX_AGE = 86400


def target():
    return urlsplit(current_app.config["CAMPAIGN_PUBLIC_URL"]).hostname or "app.sendra.lat"


class TrackingDomain(db.Model):
    __tablename__ = "tracking_domains"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key)
    domain = db.Column(db.String(253), nullable=False, index=True)
    result = db.Column(db.JSON, nullable=False, default=dict)
    __table_args__ = (db.UniqueConstraint("workspace_id", "domain", name="uq_tracking_workspace_domain"),)


def active_domain(check):
    domain = check.get("domain")
    if (domain and check.get("target") == target()
            and check.get("https") and time.time() < check["checked"] + MAX_AGE):
        return domain


def cname_matches(domain, destination):
    if not destination or domain == destination:
        return False
    answer = dns.resolver.resolve(domain + ".", "CNAME", lifetime=4)
    return answer[0].target.to_text().lower().rstrip(".") == destination


def probe(domain, result):
    # Keep SNI and hostname verification while connecting only to a public address.
    with public_socket(domain, 443, 4) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=domain) as sock:
            expiry = ssl.cert_time_to_seconds(sock.getpeercert()["notAfter"])
            result["ssl"] = True
            sock.sendall(f"GET /campaign-events/health HTTP/1.1\r\nHost: {domain}\r\nConnection: close\r\n\r\n".encode())
            with http.client.HTTPResponse(sock) as response:
                response.begin()
                if response.status != 200 or response.read(64) != b"sendra-tracking-v1":
                    raise ValueError("Resposta inesperada do tracking.")
            return time.strftime("%d/%m/%Y", time.gmtime(expiry))


def inspect_domain(domain):
    result = dict(domain=domain, target=target(), checked=int(time.time()), dns=False, ssl=False, https=False)
    try:
        if len(domain) > 253 or hostname(domain) != domain or not cname_matches(domain, result["target"]):
            result["message"] = "Confira o destino do CNAME."
            return result
        result["dns"] = True
        result["expires"] = probe(domain, result)
        result.update(https=True, message="Tracking ativo")
    except dns.exception.DNSException:
        result["message"] = "CNAME indisponível. Confira o DNS e aguarde a propagação."
    except (ssl.SSLError, OSError):
        result["message"] = ("Falha ao consultar a rota HTTPS." if result["ssl"] else
                             "AutoSSL pendente. A emissão e a verificação serão repetidas automaticamente.")
    except (ValueError, http.client.HTTPException):
        result["message"] = "Verifique se o domínio responde na rota de tracking do Sendra."
    return result


def register(domain):
    row = TrackingDomain.query.filter_by(workspace_id=workspace_key(), domain=domain).first()
    if not row:
        db.session.add(TrackingDomain(domain=domain))


@tracking.get("")
def index():
    key = workspace_key()
    domains = TrackingDomain.query.filter_by(workspace_id=key).order_by(TrackingDomain.domain).all()
    latest = max(domains, key=lambda row: row.id, default=None)
    selected = session.get("tracking_form", {})
    saved = next((row for row in domains if selected.get("workspace") == key
                  and row.id == selected.get("id")), latest)
    return render_template("tracking.html", title="Tracking", active="settings", target=target(),
                           domains=domains, saved_domain=saved.domain if saved else "",
                           active_domain=active_domain)


@tracking.post("", defaults={"key": None})
@tracking.post("/<int:key>")
def configure(key):
    account = db.get_or_404(SendingAccount, key, with_for_update=True) if key else None
    try:
        value = "" if request.form.get("reset") else request.form["domain"].strip().lower().rstrip(".")
        domain = hostname(value) if value else ""
        if (not domain and not account) or (domain and (domain == target() or len(domain) > 253)):
            raise ValueError
    except (UnicodeError, ValueError):
        flash("Informe um subdomínio válido, como links.empresa.com.", "error")
        return redirect("/s/tracking", 303)
    if account:
        account.mail_settings = {**(account.mail_settings or {}), "tracking_domain": domain}
    if domain:
        register(domain)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("O domínio já foi cadastrado. Verifique novamente.", "error")
        return redirect("/s/tracking", 303)
    if domain:
        if key is None and not request.form.get("recheck"):
            row = TrackingDomain.query.filter_by(workspace_id=workspace_key(), domain=domain).one()
            session["tracking_form"] = {"workspace": workspace_key(), "id": row.id}
        publish(domain, inspect_domain(domain))
    return redirect("/s/tracking", 303)


def publish(domain, result):
    db.session.execute(db.update(TrackingDomain).where(
        TrackingDomain.domain == domain
    ).values(result=result))
    db.session.commit()


def refresh():
    rows = db.session.execute(select(TrackingDomain.domain, TrackingDomain.result)).all()
    db.session.commit()
    seen = set()
    for domain, check in rows:
        if domain in seen or time.time() - check.get("checked", 0) < (REFRESH if active_domain(check) else 60):
            continue
        seen.add(domain)
        result = inspect_domain(domain)
        publish(domain, result)
        if result["dns"]:
            print(domain, flush=True)
