import base64
import json
import re
from datetime import date
from email import policy
from email.parser import BytesParser
from unittest.mock import Mock

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact
from app.modules.drip.models import DripMessage, Enrollment, SendingAccount, Sequence
from app.modules.emails import mailbox, postal
from app.modules.emails.models import CampaignDelivery, EmailDraft


url = "/s/settings/email-accounts"
key = "only-for-postal-tests"
form = dict(sender="Equipe", address="team@example.org", reply_to="reply@example.org",
            daily_limit=500, provider="postal", postal_api_key=key, mailbox="1",
            postal_host="https://postal.example.org/", signature="<strong>Equipe</strong>",
            unsubscribe="Cancelar inscrição", tracking_domain="links.example.org",
            imap_host="imap.example.org", imap_username="team@example.org", imap_password="imap-test")


@pytest.fixture()
def setup(monkeypatch):
    app = create_app(TestConfig)
    app.config["SMTP_HOST"] = ""
    api = Mock()
    api.getresponse.return_value.status = 200
    api.getresponse.return_value.read.return_value = b'{"status":"success","data":{"messages":{}}}'
    connect = Mock(return_value=api)
    monkeypatch.setattr(postal, "PostalConnection", connect)
    with app.app_context():
        db.create_all()
        yield app.test_client(), api, connect


def test_postal_account(setup):
    client, api, connect = setup
    page = client.get(url + "/new?provider=postal").text
    assert 'value="postal" selected' in page and 'name="postal_api_key"' in page
    for invalid in (dict(postal_host=""), dict(postal_host="http://mail.example.org"),
                    dict(postal_host="127.0.0.1"), dict(postal_api_key="")):
        assert client.post(url, data=dict(form, **invalid)).status_code == 400
    preview = dict(form, test_recipient="test@example.org")
    result = client.post(url + "/test", data=preview)
    assert result.status_code == 200 and "Postal" in result.json["message"]
    assert SendingAccount.query.count() == 0
    connect.assert_called_once_with("postal.example.org", timeout=20)
    args, kwargs = api.request.call_args
    assert args == ("POST", "/api/v1/send/raw")
    assert kwargs["headers"]["X-Server-API-Key"] == key
    body = json.loads(kwargs["body"])
    assert body["mail_from"] == form["address"] and body["rcpt_to"] == ["test@example.org"]
    message = BytesParser(policy=policy.default).parsebytes(base64.b64decode(body["data"]))
    assert message["Reply-To"] == form["reply_to"]
    assert "Equipe" in message.get_body(("html",)).get_content()
    api.getresponse.return_value.read.return_value = b'{"status":"error","data":{"message":"private"}}'
    failure = client.post(url + "/test", data=preview)
    assert failure.status_code == 502 and "private" not in failure.text
    result = client.post(url, data=form)
    assert result.status_code == 303
    account = SendingAccount.query.one()
    assert mailbox.configured(account) and not account.smtp_host
    assert key not in str(account.mail_settings)
    page = client.get(result.location).text
    assert key not in page and 'id="mb-webhook"' in page
    update = dict(form, postal_api_key="", imap_password="", daily_limit=600)
    assert client.post(result.location, data=update).status_code == 303
    db.session.expire_all()
    assert mailbox.password(account.mail_settings, "postal") == key
    assert mailbox.password(account.mail_settings, "imap") == form["imap_password"]
    assert client.post(result.location, data=dict(update, postal_host="other.example.org")).status_code == 400


def test_postal_bounces(setup):
    client, api, connect = setup
    result = client.post(url, data=form)
    link = re.search(r'id="mb-webhook"[^>]+value="([^"]+)"', client.get(result.location).text)[1]
    account = SendingAccount.query.one()
    person = Contact(email="person@example.org")
    draft = EmailDraft(internal_name="Postal", from_address=account.address, design={})
    sequence = Sequence(name="Postal", list_id=1, account_id=account.id, steps=[])
    db.session.add_all([person, draft, sequence])
    db.session.flush()
    job = CampaignDelivery(campaign_id=draft.id, contact_id=person.id, segment_id=1, revision=1,
                           address=person.email, status="Sent", batch="batch", token="a"*32)
    drip = DripMessage(token="b"*32, contact_id=person.id, sequence_id=sequence.id, links=[])
    enrollment = Enrollment(contact_id=person.id, sequence_id=sequence.id, address=person.email, due=date.today())
    db.session.add_all([job, drip, enrollment])
    db.session.commit()
    message = {"from":account.address, "to":person.email, "message_id":f"sendra-{job.token}@example.org"}
    event = {"event":"MessageBounced", "payload":{"original_message":message}}
    assert client.post(link+"bad", json=event).status_code == 403
    assert client.post(link, json={"event":"MessageDelayed","payload":{"message":message}}).status_code == 200
    message["to"] = "wrong@example.org"
    assert client.post(link, json=event).status_code == 200
    db.session.expire_all()
    assert not job.bounced and person.email_status != "Bounced"
    message["to"] = person.email
    for _ in range(2):
        assert client.post(link, json=event).status_code == 200
    db.session.expire_all()
    assert job.bounced and person.email_status == "Bounced"
    message["message_id"] = f"<sendra-drip-{drip.token}@example.org>"
    failed = {"event":"MessageDeliveryFailed", "payload":{"message":message}}
    assert client.post(link, json=failed).status_code == 200
    db.session.expire_all()
    assert enrollment.status == "Failed"
