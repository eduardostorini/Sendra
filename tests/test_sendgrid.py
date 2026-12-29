import json
from email.message import EmailMessage
from unittest.mock import Mock

import pytest
from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.drip.models import SendingAccount
from app.modules.emails import mailbox, sendgrid


url = "/s/settings/email-accounts"
key = "SG.unit_test.fake-key"
form = dict(sender="Equipe", address="team@example.org", reply_to="reply@example.org",
            daily_limit=500, provider="sendgrid", sendgrid_api_key=key, mailbox="1",
            signature="<strong>Equipe</strong>", unsubscribe="Cancelar inscrição",
            tracking_domain="links.example.org", imap_host="imap.example.org",
            imap_username="team@example.org", imap_password="only-for-tests")


@pytest.fixture()
def setup(monkeypatch):
    app = create_app(TestConfig)
    app.config["SMTP_HOST"] = ""
    api = Mock()
    api.getresponse.return_value.status = 202
    connect = Mock(return_value=api)
    monkeypatch.setattr(sendgrid, "HTTPSConnection", connect)
    with app.app_context():
        db.create_all()
        yield app.test_client(), api, connect


def test_sendgrid_create_edit_and_test(setup):
    client, api, connect = setup
    html = client.get(url+"/new?provider=sendgrid").text
    assert 'value="sendgrid" selected' in html and 'name="sendgrid_api_key"' in html
    assert client.post(url, data=dict(form,sendgrid_api_key="")).status_code == 400
    assert client.post(url, data=dict(form,sendgrid_api_key="invalid")).status_code == 400
    recipient = "test@example.org"
    preview = dict(form,test_recipient=recipient)
    response = client.post(url+"/test",data=preview)
    assert response.status_code == 200 and "SendGrid" in response.json["message"]
    assert SendingAccount.query.count() == 0
    connect.assert_called_once_with("api.sendgrid.com",timeout=20)
    args, kwargs = api.request.call_args
    assert args == ("POST","/v3/mail/send")
    assert kwargs["headers"]["Authorization"] == "Bearer "+key
    body = json.loads(kwargs["body"])
    assert body["from"] == {"name":"Equipe","email":"team@example.org"}
    assert body["reply_to"]["email"] == form["reply_to"]
    assert body["personalizations"] == [{"to":[{"email":recipient}]}]
    assert [item["type"] for item in body["content"]] == ["text/plain","text/html"]
    assert key not in str(body)
    assert client.post(url,data=form).status_code == 303
    account = SendingAccount.query.one()
    assert mailbox.configured(account) and not account.smtp_host
    assert key not in str(account.mail_settings)
    assert "smtp_password" not in account.mail_settings
    edit = url+f"/{account.id}/edit"
    assert key not in client.get(edit).text
    assert "SendGrid API" in client.get(url).text
    assert client.post(edit,data=dict(form,sendgrid_api_key="",imap_password="",daily_limit=700)).status_code == 303
    db.session.expire_all()
    assert mailbox.password(account.mail_settings,"sendgrid") == key
    assert mailbox.password(account.mail_settings,"imap") == form["imap_password"]
    assert account.daily_limit == 700
    api.getresponse.return_value.status = 401
    rejected = client.post(url+"/test",data=dict(preview,account_id=account.id,sendgrid_api_key=""))
    assert rejected.status_code == 502 and "SendGrid" in rejected.json["error"] and key not in rejected.text
    assert not api.request.call_args.kwargs["headers"]["Authorization"].endswith(" ")


def test_sendgrid_delivery_preserves_thread_html_and_attachments(setup):
    client, api, connect = setup
    client.post(url,data=form)
    account = SendingAccount.query.one()
    msg = EmailMessage()
    msg["Subject"], msg["To"], msg["From"] = "Olá", "person@example.org", account.address
    msg["Message-ID"], msg["In-Reply-To"] = "<abc@example.org>", "<parent@example.org>"
    msg["Bcc"] = "copy@example.org"
    msg.set_content("Teste")
    msg.add_alternative('<a href="https://links.example.org/a">Link</a>',subtype="html")
    msg.add_attachment(b"hello",maintype="text",subtype="plain",filename="sample.txt")
    fallback = Mock()
    mailbox.deliver_via(msg.as_bytes(),account,fallback)
    fallback.assert_not_called()
    packet = json.loads(api.request.call_args.kwargs["body"])
    assert packet["headers"]["In-Reply-To"] == "<parent@example.org>"
    assert packet["personalizations"][0]["bcc"][0]["email"] == "copy@example.org"
    assert packet["attachments"][0]["content"] == "aGVsbG8="
    assert packet["tracking_settings"]["click_tracking"]["enable"] is False
    assert "https://links.example.org/a" in packet["content"][1]["value"]
