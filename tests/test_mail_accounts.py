from email import policy
from email.parser import BytesParser
from unittest.mock import Mock

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.drip.models import SendingAccount
from app.modules.emails import accounts, mailbox


@pytest.fixture()
def client():
    app = create_app(TestConfig)
    app.config["CAMPAIGN_PUBLIC_URL"] = "https://app.example.org"
    with app.app_context():
        db.create_all()
        yield app.test_client()


url = "/s/settings/email-accounts"
data = dict(sender="Studio", address="team@example.org", daily_limit=500, reply_to="reply@example.org",
            smtp_host="smtp.example.org", smtp_port=587, smtp_security="starttls",
            smtp_username="apikey", smtp_password="secret-smtp-demo", imap_host="imap.example.org",
            imap_port=993, imap_security="ssl", imap_username="team@example.org", imap_password="secret-imap-demo",
            signature='<p>Studio {first_name}</p><script>alert(1)</script>', mailbox="1",
            unsubscribe="Não quer receber? Descadastrar-se", tracking_domain="mail.example.org")


def test_tracking_domain_dropdown(client):
    from app.modules.emails.tracking import TrackingDomain

    db.session.add_all([TrackingDomain(domain="links.example.org"),
                        TrackingDomain(domain="private.example.org", workspace_id="other")])
    db.session.commit()
    page = client.get(url + "/new").text
    assert '<select id="mb-domain" name="tracking_domain">' in page
    assert 'value="links.example.org"' in page and "private.example.org" not in page
    assert '<input name="tracking_domain"' not in page
    assert client.post(url, data=dict(data, tracking_domain="links.example.org")).status_code == 303
    edit = f"{url}/{SendingAccount.query.one().id}/edit"
    assert 'value="links.example.org" selected' in client.get(edit).text
    assert client.post(edit, data=dict(data, tracking_domain="")).status_code == 303
    db.session.expire_all()
    assert not SendingAccount.query.one().mail_settings.get("tracking_domain")


def test_mailbox_editor_and_test_without_saving(client, monkeypatch):
    send = Mock()
    monkeypatch.setattr(accounts, "send_account", send)
    assert client.get(url + "/new").status_code == 200
    assert client.post(url, data=data).status_code == 303
    item = SendingAccount.query.one()
    edit = f"{url}/{item.id}/edit"
    assert item.smtp_host == data["smtp_host"] and item.reply_to == data["reply_to"]
    assert '<script>' not in item.mail_settings["signature"]
    for service in ("smtp","imap"):
        assert mailbox.password(item.mail_settings, service) == data[service + "_password"]
        assert data[service+"_password"] not in str(item.mail_settings)
        assert data[service+"_password"] not in client.get(edit).text
    changed = dict(data, smtp_password="", imap_password="", sender="New sender", daily_limit=321)
    assert client.post(edit, data=changed).status_code == 303
    db.session.expire_all()
    assert item.daily_limit == 321
    assert mailbox.password(item.mail_settings, "imap") == data["imap_password"]
    assert client.post(edit, data=dict(changed, smtp_host="other.example.org")).status_code == 400
    test = dict(changed, account_id=item.id, sender="Only test", test_recipient="example@example.org")
    assert client.post(url+"/test", data=test).status_code == 200
    raw, opts = send.call_args.args
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    assert str(msg["From"]) == "Only test <team@example.org>"
    assert str(msg["Reply-To"]) == "reply@example.org"
    assert str(msg["To"]) == test["test_recipient"]
    assert "Studio" in msg.get_body(("html",)).get_content()
    assert "imap_password" not in opts
    assert SendingAccount.query.one().sender == "New sender"
    assert client.post(url+"/test", data=dict(test, smtp_host="127.0.0.1")).status_code == 400
    send.assert_called_once()


def test_imap_preview_does_not_save(client,monkeypatch):
    from app.modules.drip import inbox
    from contextlib import nullcontext
    connect = Mock(return_value=nullcontext())
    monkeypatch.setattr(inbox, "inbox", connect)
    result = client.post(url+"/test-imap", data=data)
    assert result.status_code == 200
    settings = connect.call_args.args[0]
    assert mailbox.password(settings, "imap") == data["imap_password"]
    assert "smtp_password" not in settings
    assert SendingAccount.query.count() == 0


def test_smtp_tls_and_login(client, monkeypatch):
    smtp = Mock()
    smtp.connect.return_value = (220, b"ok")
    smtp.send_message.return_value = {}
    monkeypatch.setattr(mailbox, "SecureSMTP", lambda **kw: smtp)
    result = client.post(url+"/test", data=dict(data, test_recipient="test@example.org"))
    assert result.status_code == 200
    smtp.connect.assert_called_once_with("smtp.example.org", 587)
    smtp.starttls.assert_called_once()
    smtp.login.assert_called_once_with("apikey", "secret-smtp-demo")
    assert SendingAccount.query.count() == 0
    smtp.login.side_effect = ValueError(data["smtp_password"])
    result = client.post(url+"/test", data=dict(data, test_recipient="test@example.org"))
    assert result.status_code == 502 and data["smtp_password"] not in result.text
