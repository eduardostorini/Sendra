from copy import deepcopy
from datetime import date, timedelta
from email import policy
from email.parser import BytesParser

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact
from app.modules.drip import delivery
from app.modules.drip.models import Enrollment, SendingAccount, Sequence
from app.modules.segments.models import Membership, Segment


@pytest.fixture()
def studio(monkeypatch):
    app = create_app(TestConfig)
    app.config["SMTP_HOST"] = "mock"
    messages = []
    monkeypatch.setattr(delivery, "send_smtp", lambda raw: messages.append(BytesParser(policy=policy.default).parsebytes(raw)))
    monkeypatch.setattr(delivery, "today", lambda: date(2026, 12, 28))
    with app.app_context():
        db.create_all()
        group = Segment(name="Readers")
        db.session.add(group)
        db.session.flush()
        for number, status in enumerate(["Subscribed", "Subscribed", "Blocked", "Unsubscribed"]):
            contact = Contact(first_name="Ava", email=f"member{number}@example.org", subscription_status=status)
            db.session.add(contact)
            db.session.flush()
            db.session.add(Membership(segment_id=group.id, contact_id=contact.id))
        db.session.commit()
        data = dict(name="Welcome", list_id=group.id,
                    account=dict(address="team@example.org", sender="Studio", daily_limit=1),
                    steps=[dict(day=1, subject="Hi {first_name}", body="Hello {last_name|friend}"),
                           dict(day=3, subject="Follow-up", body="{email}")])
        yield app.test_client(), data, messages


def test_shared_accounts_and_independent_daily_limits(studio):
    client, payload, messages = studio
    url = "/s/settings/email-accounts"
    for address in ["first@example.org", "second@example.org"]:
        response = client.post(url, data=dict(sender="Team", address=address, daily_limit=1), follow_redirects=True)
        assert response.status_code == 200 and address in response.text
        assert "Drip sending account" not in response.text
    first, second = SendingAccount.available()
    assert first.is_default and not second.is_default
    payload.pop("account")
    drip = "/s/drip-campaign"
    original = client.post(drip, json=payload).json
    assert original["account_id"] == first.id
    client.post(f"{url}/{second.id}/default")
    db.session.expire_all()
    assert SendingAccount.query.filter_by(is_default=True).one().id == second.id
    for editor in ("/s/emails/new", "/s/campaigns/new"):
        html = client.get(editor).text
        assert 'value="second@example.org"' in html and 'first@example.org' in html
        assert 'id="sender-account"' in html and 'name="from_address"' in html
    assert "second@example.org (Default)" in client.get(drip).text
    assert client.post(drip, json={**payload, "account_id":999}).status_code == 400
    other = client.post(drip, json=payload).json
    assert other["account_id"] == second.id
    for draft in [original, other]:
        result = client.post(f"{drip}/{draft['id']}/status", json=dict(status="Active", revision=draft["revision"]))
        assert result.status_code == 200
    delivery.dispatch()
    assert [m["From"].addresses[0].addr_spec for m in messages] == ["first@example.org", "second@example.org"]


def test_daily_sequence(studio, monkeypatch):
    client, payload, messages = studio
    endpoint = "/s/drip-campaign"
    assert "Readers" in client.get(endpoint).text
    draft = client.post(endpoint, json=payload)
    assert draft.status_code == 200
    delivery.dispatch()
    assert not messages
    url = endpoint + "/" + str(draft.json["id"]) + "/status"
    active = client.post(url, json=dict(status="Active", revision=draft.json["revision"]))
    assert active.status_code == 200
    assert Enrollment.query.count() == 2
    delivery.dispatch()
    delivery.dispatch()
    assert len(messages) == 1 and messages[0]["Subject"] == "Hi Ava"
    assert messages[0].get_content().strip() == "Hello friend"
    start = delivery.today()
    paused = client.post(url, json=dict(status="Paused", revision=active.json["revision"]))
    monkeypatch.setattr(delivery, "today", lambda: start + timedelta(days=1))
    delivery.dispatch()
    assert len(messages) == 1
    assert client.post(url, json=dict(status="Active", revision=paused.json["revision"])).status_code == 200
    delivery.dispatch()
    assert len(messages) == 2 and messages[1]["Subject"] == "Hi Ava"
    assert messages[1]["To"] != messages[0]["To"]
    Contact.query.filter_by(email=str(messages[1]["To"])).update(dict(subscription_status="Unsubscribed"))
    db.session.commit()
    monkeypatch.setattr(delivery, "today", lambda: start + timedelta(days=2))
    delivery.dispatch()
    assert messages[2]["Subject"] == "Follow-up" and messages[2]["To"] == messages[0]["To"]
    monkeypatch.setattr(delivery, "today", lambda: start + timedelta(days=3))
    delivery.dispatch()
    assert len(messages) == 3 and Enrollment.query.filter_by(status="Skipped").count() == 1
    assert db.session.get(Sequence, draft.json["id"]).status == "Completed"


def test_reply_headers_per_recipient(studio, monkeypatch):
    client, data, messages = studio
    url = "/s/drip-campaign"
    data["account"]["daily_limit"] = 10
    data["steps"][0]["subject"] = "  "
    assert client.post(url, json=data).status_code == 400
    data["steps"][0]["subject"] = "Hi {first_name}"
    data["steps"][1]["subject"] = " "
    data["steps"].extend([dict(day=4, subject="", body="More"),
                          dict(day=5, subject="New topic", body="News")])
    saved = client.post(url, json=data).json
    assert saved["steps"][1]["subject"] == ""
    assert client.post(f"{url}/{saved['id']}/status",
                       json=dict(status="Active", revision=saved["revision"])).status_code == 200
    start = delivery.today()
    delivery.dispatch()
    Contact.query.update(dict(first_name="Changed"))
    db.session.commit()
    for offset in (2, 3, 4):
        monkeypatch.setattr(delivery, "today", lambda: start + timedelta(days=offset))
        delivery.dispatch()
    assert len(messages) == len({msg["Message-ID"] for msg in messages}) == 8
    for address in ("member0@example.org", "member1@example.org"):
        first, second, third, new = [msg for msg in messages if msg["To"] == address]
        assert first["Subject"] == "Hi Ava" and "In-Reply-To" not in first
        assert second["Subject"] == third["Subject"] == "Re: Hi Ava"
        assert second["In-Reply-To"] == second["References"] == first["Message-ID"]
        assert third["In-Reply-To"] == second["Message-ID"]
        assert third["References"].split() == [first["Message-ID"], second["Message-ID"]]
        assert new["Subject"] == "New topic" and "In-Reply-To" not in new and "References" not in new


def test_draft_validation_and_shared_quota(studio):
    client, data, messages = studio
    url = "/s/drip-campaign"
    invalid = deepcopy(data)
    invalid["steps"][1]["day"] = 1
    assert client.post(url, json=invalid).status_code == 400
    invalid = deepcopy(data)
    invalid["steps"][0]["body"] = "{wrong_variable}"
    assert client.post(url, json=invalid).status_code == 400
    for name in ["First", "Second"]:
        item = client.post(url, json={**data,"name":name}).json
        response = client.post(f"{url}/{item['id']}/status", json=dict(status="Active", revision=item["revision"]))
        assert response.status_code == 200
        delivery.dispatch()
    assert len(messages) == db.session.get(SendingAccount, 1).used == 1


def test_draft_round_trip_and_no_smtp(studio):
    client, data, messages = studio
    url = "/s/drip-campaign"
    client.application.config["SMTP_HOST"] = ""
    saved = client.post(url, json=data).json
    assert saved["status"] == "Draft"
    data.update(id=saved["id"], revision=saved["revision"])
    data["steps"][1]["subject"] = "Follow-up for {company_name|your team}"
    updated = client.post(url, json=data)
    assert updated.status_code == 200
    assert client.post(url, json=data).status_code == 409
    assert data["steps"][1]["subject"] in client.get(url).text
    result = client.post(f"{url}/{saved['id']}/status",
                         json=dict(status="Active", revision=updated.json["revision"]))
    assert result.status_code == 400 and "SMTP_HOST" in result.json["error"]
    assert Enrollment.query.count() == 0 and not messages


def test_smtp_failure_consumes_one_slot(studio, monkeypatch):
    client, data, messages = studio
    url = "/s/drip-campaign"
    saved = client.post(url, json=data).json
    assert client.post(f"{url}/{saved['id']}/status",
                       json=dict(status="Active", revision=saved["revision"])).status_code == 200

    def fail(raw):
        messages.append(raw)
        raise OSError("Connection interrupted")

    monkeypatch.setattr(delivery, "send_smtp", fail)
    delivery.dispatch()
    delivery.dispatch()
    assert len(messages) == 1
    assert Enrollment.query.filter_by(status="Failed").count() == 1
    assert Enrollment.query.filter_by(status="Pending").count() == 1
