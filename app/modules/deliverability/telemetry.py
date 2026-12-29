import re
import smtplib
from urllib.parse import urlsplit

from flask import current_app

from app.extensions import db
from .models import Outcome, Monitor


def server_name(account):
    options = account.mail_settings if account else {}
    options = options or {}
    return options.get("smtp_host") or options.get("postal_host") or options.get("provider") or current_app.config.get("SMTP_HOST") or "SMTP"


def destination(address):
    domain = address.lower().rsplit("@", 1)[-1]
    for name, domains in (("Gmail", ("gmail.com", "googlemail.com")),
                          ("Outlook", ("outlook.com", "live.com", "hotmail.com", "msn.com")),
                          ("Yahoo", ("yahoo.com", "yahoo.com.br", "ymail.com")),
                          ("Apple", ("icloud.com", "me.com"))):
        if domain in domains:
            return name
    return domain[:160]


def explain(response):
    for pattern, category, advice in [
        (r"\b55[02]\b.*?5\.1\.1\b", "Destinatário inexistente", "Confira o endereço e remova destinatários inválidos."),
        (r"\b552\b.*?5\.2\.2\b", "Caixa de entrada cheia", "Aguarde espaço disponível e confirme o endereço."),
        (r"\b550\b.*?5\.7\.1\b", "Restrição de política", "Revise os limites do destinatário, SPF, DKIM e DMARC."),
        (r"\b451\b.*?4\.7\.1\b", "Restrição temporária", "Reduza a frequência por provedor e aguarde a nova tentativa."),
        (r"^\s*421\b", "Serviço indisponível", "Aguarde a recuperação e confira o servidor."),
        (r"5\.1\.1|unknown user|user unknown|no such (user|recipient)|mailbox unavailable",
         "Destinatário inexistente", "Confira o endereço e retire contatos inválidos."),
        (r"[45]\.2\.2|quota|mailbox full", "Caixa cheia", "Aguarde espaço disponível antes de repetir."),
        (r"4\.7\.1|throttl|rate limit", "Restrição temporária", "Reduza a frequência por provedor."),
        (r"5\.7\.|blocked|blacklist|spam|policy", "Restrição de política", "Confira a autenticação e a reputação do remetente."),
        (r"421|timed? out|unavailable", "Serviço indisponível", "Confira o servidor e aguarde a recuperação."),
        (r"\b4\d\d\b", "Falha temporária", "Aguarde e avalie uma nova tentativa."),
    ]:
        if re.search(pattern, response, re.I):
            return category, advice
    return "Falha de envio", "Consulte os registros do provedor e confira a configuração da conta."


def response_text(error):
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        code, detail = next(iter(error.recipients.values()), (0, b""))
    elif isinstance(error, smtplib.SMTPResponseException) and not isinstance(error, smtplib.SMTPAuthenticationError):
        code, detail = error.smtp_code, error.smtp_error
    else:
        return type(error).__name__
    return f"{code} {detail.decode(errors='replace') if isinstance(detail, bytes) else detail}"


def status(text):
    return "soft" if re.search(r"(^|\s)4\d\d\b|\b4\.\d\.", text) else "hard"


def paused(workspace):
    return db.session.scalar(db.select(Monitor.paused).filter_by(workspace_id=workspace)) is True


def begin(workspace, token, sender, recipient, account, name):
    if not token:
        return
    try:
        db.session.add(Outcome(workspace_id=workspace, token=token, domain=sender.rsplit("@", 1)[-1].lower(),
                               server=server_name(account), provider=destination(recipient), campaign=name[:240],
                               state="pending"))
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.warning("Delivery telemetry could not register this attempt")


def finish(token, error=None):
    # Never let telemetry retry an already transmitted message.
    try:
        values = {"state": "sent"}
        if error:
            response = response_text(error)
            state = status(response) if response[:1] in ("4", "5") else "rejected"
            values = dict(state=state, response=response, reason=explain(response)[0])
        Outcome.query.filter_by(token=token, state="pending").update(values)
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Delivery telemetry update failed")


def postal_feedback(token, event, payload, message):
    import ipaddress
    row = Outcome.query.filter_by(token=token).first()
    if not row:
        return
    try:
        address = ipaddress.ip_address(message.get("ip_address") or payload.get("ip_address"))
        if address.is_global and not address.is_multicast and not address.is_reserved:
            row.ip = str(address)
    except ValueError:
        pass
    if event == "MessageSent":
        if row.state in ("pending", "sent", "soft"):
            row.state, row.response, row.reason = "accepted", None, None
    elif row.state != "hard":
        detail = payload.get("output") or payload.get("details") or payload.get("reason") or event
        row.response = str(detail)[:4096]
        row.state = status(row.response)
        row.reason = explain(row.response)[0]
