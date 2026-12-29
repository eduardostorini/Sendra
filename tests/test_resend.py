import json
from email.message import EmailMessage
from unittest.mock import Mock

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.drip.models import SendingAccount
from app.modules.emails import mailbox, resend


url = "/s/settings/email-accounts"
key = "re_example_test-key"
form = dict(sender="Equipe", address="team@example.org", reply_to="reply@example.org",
            daily_limit=500, provider="resend", resend_api_key=key, mailbox="1",
            signature="<strong>Equipe</strong>", unsubscribe="Cancelar inscrição",
            tracking_domain="links.example.org", imap_host="imap.example.org",
            imap_username="team@example.org", imap_password="only-for-tests")


@pytest.fixture()
def setup(monkeypatch):
    app = create_app(TestConfig)
    app.config["SMTP_HOST"] = ""
    api = Mock()
    api.getresponse.return_value.status = 200
    connect = Mock(return_value=api)
    monkeypatch.setattr(resend, "HTTPSConnection", connect)
    with app.app_context():
        db.create_all()
        yield app.test_client(), api, connect


def test_resend_account(setup):
    client, api, connect = setup
    page = client.get(url + "/new?provider=resend").text
    assert 'value="resend" selected' in page and 'name="resend_api_key"' in page
    for invalid in ("", "SG.wrong.provider", "re_bad key"):
        assert client.post(url, data=dict(form, resend_api_key=invalid)).status_code == 400
    preview = dict(form, test_recipient="test@example.org")
    result = client.post(url + "/test", data=preview)
    assert result.status_code == 200 and "Resend" in result.json["message"]
    assert SendingAccount.query.count() == 0
    connect.assert_called_once_with("api.resend.com", timeout=20)
    args, kwargs = api.request.call_args
    assert args == ("POST", "/emails")
    assert kwargs["headers"]["Authorization"] == "Bearer " + key
    body = json.loads(kwargs["body"])
    assert body["from"] == "Equipe <team@example.org>"
    assert body["to"] == [preview["test_recipient"]]
    assert body["reply_to"] == form["reply_to"]
    assert "text" in body and "html" in body and key not in str(body)
    assert client.post(url, data=form).status_code == 303
    account = SendingAccount.query.one()
    edit = url + f"/{account.id}/edit"
    assert key not in str(account.mail_settings) and key not in client.get(edit).text
    assert "Resend API" in client.get(url).text
    update = dict(form, resend_api_key="", imap_password="", daily_limit=700)
    assert client.post(edit, data=update).status_code == 303
    db.session.expire_all()
    assert mailbox.password(account.mail_settings, "resend") == key
    assert mailbox.password(account.mail_settings, "imap") == form["imap_password"]
    assert account.daily_limit == 700
    api.getresponse.return_value.status = 403
    result = client.post(url + "/test", data=dict(update, account_id=account.id, test_recipient="test@example.org"))
    assert result.status_code == 502 and "Resend" in result.json["error"] and key not in result.text
    assert client.post(edit, data=dict(update, provider="sendgrid")).status_code == 400


def test_resend_delivery(setup):
    client, api, connect = setup
    assert client.post(url, data=form).status_code == 303
    account = SendingAccount.query.one()
    assert mailbox.configured(account) and not account.smtp_host
    message = EmailMessage()
    message["From"] = account.address
    message["To"] = "Cliente <person@example.org>"
    message["Subject"] = "Olá"
    message["In-Reply-To"] = "<parent@example.org>"
    message["Bcc"] = "copy@example.org"
    message.set_content("Teste")
    message.add_alternative('<a href="https://links.example.org/a">Link</a>', subtype="html")
    message.add_attachment(b"hello", maintype="text", subtype="plain", filename="sample.txt")
    fallback = Mock()
    mailbox.deliver_via(message.as_bytes(), account, fallback)
    fallback.assert_not_called()
    body = json.loads(api.request.call_args.kwargs["body"])
    assert body["headers"]["In-Reply-To"] == "<parent@example.org>"
    assert body["bcc"] == ["copy@example.org"]
    assert body["attachments"][0]["content"] == "aGVsbG8="
    assert "https://links.example.org/a" in body["html"]
