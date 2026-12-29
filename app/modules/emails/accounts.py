from email.message import EmailMessage
from email.utils import formataddr

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy.exc import IntegrityError

from app.extensions import db, workspace_key
from .tracking import TrackingDomain, active_domain
from ..drip.models import SendingAccount
from ..contacts.validators import normalize_email
from .message import clean_text, TOKENS
from .mailbox import API_PROVIDERS, parse_settings, send_account, signature_html
from .postal import PostalError
from .resend import ResendError
from .footer import decorate
from .sendgrid import SendGridError


accounts = Blueprint("mail_accounts", __name__, url_prefix="/s/settings/email-accounts")


def form(account, error=None):
    settings = account.mail_settings or {}
    domains = TrackingDomain.query.filter_by(workspace_id=workspace_key()).order_by(TrackingDomain.domain)
    tracking_options = {row.domain: active_domain(row.result) == row.domain for row in domains}
    selected_domain = request.form.get("tracking_domain", settings.get("tracking_domain") or "")
    if selected_domain:
        tracking_options.setdefault(selected_domain, False)
    webhook = None
    if settings.get("postal_token") and account.id:
        base = current_app.config["CAMPAIGN_PUBLIC_URL"] or request.url_root
        webhook = f"{base.rstrip('/')}/campaign-events/postal/{account.id}/{settings['postal_token']}"
    return render_template("settings/mailbox.html", postal_webhook=webhook, account=account, saved=settings, tokens=TOKENS,
                           title="Editar conta de e-mail" if account.id else "Adicionar conta de e-mail",
                           active="settings", section="email-accounts", error=error,
                           tracking_options=tracking_options, selected_domain=selected_domain,
                           default_domain=current_app.config["CAMPAIGN_PUBLIC_URL"] or request.url_root.rstrip("/"))


@accounts.get("/new")
def new():
    return form(SendingAccount(daily_limit=500, mail_settings={}))


@accounts.get("/<int:key>/edit")
def edit(key):
    return form(db.get_or_404(SendingAccount, key))


def identity():
    sender = clean_text(request.form.get("sender"), 180)
    if not sender:
        raise ValueError("Informe o nome do remetente.")
    address = normalize_email(clean_text(request.form.get("address"), 320))
    return sender, address


@accounts.post("")
@accounts.post("/<int:key>/edit")
def save(key=None):
    from app.settings import page_url
    account = db.get_or_404(SendingAccount, key, with_for_update=True) if key else SendingAccount()
    try:
        sender, address = identity()
        limit = request.form.get("daily_limit", type=int)
        if not limit or not 1 <= limit <= 100000:
            raise ValueError("Informe um limite diário de 1 a 100.000.")
        settings = parse_settings(request.form, account.mail_settings or {})
        if settings.get("tracking_domain"):
            from .tracking import register
            register(settings["tracking_domain"])
        if settings.get("provider") not in API_PROVIDERS and not settings.get("smtp_host") and not current_app.config["SMTP_HOST"] and request.form.get("mailbox"):
            raise ValueError("Configure o servidor SMTP para enviar por esta conta.")
        if not key:
            preferred = SendingAccount.query.filter_by(is_default=True).with_for_update().first()
            account.is_default = preferred is None or request.form.get("default") == "yes"
            if preferred and account.is_default:
                preferred.is_default = False
                db.session.flush()
            db.session.add(account)
        account.sender, account.address = sender, address
        if account.daily_limit != limit or not (settings.get("smtp_host") or settings.get("provider") in API_PROVIDERS):
            account.next_send = None
        account.daily_limit, account.mail_settings = limit, settings
        db.session.commit()
    except (ValueError, IntegrityError) as exc:
        db.session.rollback()
        error = "Este e-mail já está cadastrado." if isinstance(exc, IntegrityError) else str(exc)
        if request.form.get("mailbox"):
            return form(account, error), 400
        flash(error, "error")
    else:
        flash("Conta de e-mail atualizada." if key else "Conta de e-mail adicionada.", "success")
        if settings.get("provider") == "postal":
            return redirect(url_for("mail_accounts.edit", key=account.id), code=303)
    return redirect(page_url("email-accounts"), code=303)


@accounts.post("/preview")
def preview():
    try:
        return jsonify(html=signature_html(request.form.get("signature", "")))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


@accounts.post("/test")
def test_send():
    key = request.form.get("account_id", type=int)
    saved = db.get_or_404(SendingAccount, key).mail_settings if key else {}
    try:
        sender, address = identity()
        recipient = normalize_email(request.form.get("test_recipient"))
        options = parse_settings({**request.form, "clear_imap":"1"}, saved or {})
        if options.get("provider") not in API_PROVIDERS and not options.get("smtp_host"):
            raise ValueError("Informe o servidor SMTP para testar a conexão.")
        account = SendingAccount(sender=sender, address=address, mail_settings=options)
        message = EmailMessage()
        message["From"] = formataddr((sender, address))
        message["To"] = recipient
        message["Subject"] = "Teste de envio · Sendra"
        message.set_content("Esta é uma mensagem de teste do Sendra.")
        decorate(message, account, None)
        raw = message.as_bytes()
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    db.session.rollback()
    try:
        send_account(raw, options)
    except (SendGridError, ResendError, PostalError) as exc:
        return jsonify(error=str(exc)), 502
    except Exception as exc:
        if options.get("provider") in API_PROVIDERS:
            name = API_PROVIDERS[options["provider"]]
            return jsonify(error=f"Não foi possível conectar à API do {name}."), 502
        current_app.logger.warning("Mailbox SMTP test failed (%s)", type(exc).__name__)
        return jsonify(error="Falha no envio. Confira servidor, porta, usuário, senha e criptografia SMTP."), 502
    provider = API_PROVIDERS.get(options.get("provider"), "SMTP")
    return jsonify(message=provider + " aceitou a mensagem para " + recipient + ".")


@accounts.post("/test-imap")
def test_imap():
    from ..drip.inbox import inbox
    key = request.form.get("account_id", type=int)
    saved = db.get_or_404(SendingAccount, key).mail_settings if key else {}
    try:
        options = parse_settings(request.form, saved or {}, imap_only=True)
        if not options.get("imap_host"):
            raise ValueError("Informe o servidor IMAP.")
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    db.session.rollback()
    try:
        with inbox(options):
            return jsonify(message="Conexão IMAP confirmada. Caixa de entrada acessível.")
    except Exception as exc:
        current_app.logger.warning("Mailbox IMAP test failed (%s)", type(exc).__name__)
        return jsonify(error="Não foi possível acessar o IMAP. Confira as credenciais e a criptografia."), 502
