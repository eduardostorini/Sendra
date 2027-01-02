from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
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
    monkeypatch.setattr(delivery, "local_now", lambda: datetime.combine(
        delivery.today(), datetime.min.time(), ZoneInfo("America/Sao_Paulo")).replace(hour=9))
    monkeypatch.setattr("app.modules.drip.routes.today", lambda: delivery.today())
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
    assert "second@example.org (Default)" in client.get(drip + "?new=1").text
    assert client.post(drip, json={**payload, "account_id":999}).status_code == 400
    other = client.post(drip, json=payload).json
    assert other["account_id"] == second.id
    for draft in [original, other]:
        result = client.post(f"{drip}/{draft['id']}/status", json=dict(status="Active", revision=draft["revision"]))
        assert result.status_code == 200
    delivery.dispatch()
    assert [m["From"].addresses[0].addr_spec for m in messages] == ["first@example.org", "second@example.org"]


def test_account_imap_and_footer(studio, monkeypatch):
    from app.modules.drip import inbox
    from app.modules.drip.models import DripMessage
    from app.modules.emails import mailbox
    from urllib.parse import urlsplit
    client, payload, messages = studio
    payload.pop("account")
    endpoint = "/s/drip-campaign"
    config = dict(sender="Support", address="hello@example.org", daily_limit=500,
                  smtp_host="smtp.example.org", smtp_username="apikey", smtp_password="smtp-test-password",
                  imap_host="imap.example.org", imap_username="user", imap_password="imap-test-password",
                  reply_to="answers@example.org", tracking_domain="click.example.org",
                  signature='<b>Signature {first_name}</b>', unsubscribe="Para sair, Descadastrar-se")
    assert client.post("/s/settings/email-accounts",data=config).status_code == 303
    from app.modules.emails import tracking
    client.application.config["CAMPAIGN_PUBLIC_URL"] = "https://app.example.org"
    monkeypatch.setattr(tracking, "cname_matches", lambda domain, target: True)
    monkeypatch.setattr(tracking, "probe", lambda domain, result: "01/01/2030")
    client.post(f"/s/tracking/{SendingAccount.query.one().id}", data={"domain": "click.example.org"})
    payload["steps"][0]["body"] = "Welcome! https://shop.example.org/welcome"
    saved = client.post(endpoint,json=payload).json
    active = client.post(f"{endpoint}/{saved['id']}/status",json=dict(status="Active",revision=saved["revision"]))
    assert active.status_code == 200
    sent = []
    monkeypatch.setattr(mailbox, "send_account", lambda raw, settings: sent.append(
        BytesParser(policy=policy.default).parsebytes(raw)))
    delivery.dispatch()
    assert not messages and len(sent)==1
    email = sent[0]
    account = SendingAccount.query.one()
    assert account.used == 1 and account.next_send
    assert str(email["Reply-To"]) == "answers@example.org"
    html = email.get_body(("html",)).get_content()
    assert "Signature Ava" in html and html.count("Descadastrar-se") == 1
    entry = Enrollment.query.filter_by(step=1).one()
    event = DripMessage.query.one()
    path = f"/campaign-events/{event.token}"
    assert "https://click.example.org"+path in html
    assert client.get(path + "/open.gif", environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code == 200
    assert "8.8.8.8" in client.get("/s/contacts/" + entry.contact_id).text
    assert client.get(path + "/0").location == "https://shop.example.org/welcome?utm_source=email&utm_medium=sequence"
    monkeypatch.setattr(inbox, "read_replies", lambda config, since: [(entry.address.lower(), str(email["Message-ID"]))])
    assert inbox.sync_replies() == []
    db.session.expire_all()
    assert entry.status=="Replied"
    target = urlsplit(str(email["List-Unsubscribe"]).strip("<>")).path
    assert client.get(target).status_code == 200
    assert client.post(target).status_code == 200
    assert db.session.get(Contact,entry.contact_id).subscription_status == "Unsubscribed"


def test_daily_sequence(studio, monkeypatch):
    client, payload, messages = studio
    endpoint = "/s/drip-campaign"
    assert "Readers" in client.get(endpoint + "?new=1").text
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
    table = client.get(endpoint + "?q=Readers").text
    assert 'class="dr-table"' in table and 'id="dr-editor"' not in table
    assert 'data-metric="total">2<' in table and 'data-metric="pending">2<' in table
    assert 'data-metric="sent">1<' in table and "Due today" in table
    assert "Welcome" not in client.get(endpoint + "?q=NoMatch").text
    body = messages[0].get_body(preferencelist=("plain",))
    assert body.get_content().splitlines()[0] == "Hello friend"
    start = delivery.today()
    assert client.post(endpoint, json=active.json).status_code == 409
    paused = client.post(url, json=dict(status="Paused", revision=active.json["revision"]))
    changes = paused.json
    assert client.post(endpoint, json=dict(changes, steps=changes["steps"][:1])).status_code == 400
    changes["steps"][1].update(subject="Updated", body="New message")
    saved = client.post(endpoint, json=changes)
    assert saved.status_code == 200 and saved.json["status"] == "Paused"
    assert client.post(endpoint, json=changes).status_code == 409
    monkeypatch.setattr(delivery, "today", lambda: start + timedelta(days=1))
    delivery.dispatch()
    assert len(messages) == 1
    assert client.post(url, json=dict(status="Active", revision=saved.json["revision"])).status_code == 200
    delivery.dispatch()
    assert len(messages) == 2 and messages[1]["Subject"] == "Hi Ava"
    assert messages[1]["To"] != messages[0]["To"]
    Contact.query.filter_by(email=str(messages[1]["To"])).update(dict(subscription_status="Unsubscribed"))
    db.session.commit()
    monkeypatch.setattr(delivery, "today", lambda: start + timedelta(days=2))
    delivery.dispatch()
    assert messages[2].get_body(preferencelist=("plain",)).get_content().startswith("New message")
    assert messages[2]["Subject"] == "Updated" and messages[2]["To"] == messages[0]["To"]
    monkeypatch.setattr(delivery, "today", lambda: start + timedelta(days=3))
    delivery.dispatch()
    assert len(messages) == 3 and Enrollment.query.filter_by(status="Skipped").count() == 1
    assert db.session.get(Sequence, draft.json["id"]).status == "Completed"
    table = client.get(endpoint).text
    assert 'data-metric="sent">3<' in table and 'data-metric="pending">0<' in table
    assert 'data-metric="Completed">1<' in table and 'data-metric="Skipped">1<' in table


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
    hour = 9
    monkeypatch.setattr(delivery, "local_now", lambda: datetime.combine(
        delivery.today(), datetime.min.time(), ZoneInfo("America/Sao_Paulo")).replace(hour=hour))
    delivery.dispatch()
    assert len(messages) == 1
    hour = 18
    delivery.dispatch()
    Contact.query.update(dict(first_name="Changed"))
    db.session.commit()
    for offset in (2, 3, 4):
        monkeypatch.setattr(delivery, "today", lambda: start + timedelta(days=offset))
        for hour in (9, 18):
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
    assert data["steps"][1]["subject"] in client.get(f"{url}?id={saved['id']}").text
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


def test_queue_first_send_respects_exact_start(studio,monkeypatch):
    from app.queue_data import now
    client,data,messages = studio
    base="/s/drip-campaign"
    draft=client.post(base,json=data).json
    route=base+"/"+str(draft["id"])+"/status"
    body=dict(status="Active",revision=draft["revision"])
    for value in ("bad",(now()-timedelta(days=1)).isoformat(),"2029-12-01T00:00"):
        assert client.post(route,json=dict(body,start_at=value)).status_code==400
    assert not Enrollment.query.count()
    start=(now()+timedelta(hours=53)).replace(microsecond=0)
    preview=client.post(route,json=dict(body,preview=True,start_at=start.isoformat()))
    assert preview.status_code==200 and preview.json["impact"]["total"]==2
    assert not Enrollment.query.count()
    assert client.post(route,json=dict(body,start_at=start.isoformat())).status_code==200
    assert client.get(base+"/queue?sequence="+str(draft["id"])).status_code==200
    assert client.get(base).status_code==200
    assert Enrollment.query.count()==2
    # A delayed step may be due by calendar day, but not yet due by time of day.
    monkeypatch.setattr(delivery,"today",lambda:start.date()+timedelta(days=1))
    monkeypatch.setattr(delivery,"local_now",lambda: (start-timedelta(seconds=1)).astimezone(ZoneInfo("America/Sao_Paulo")))
    delivery.dispatch()
    assert not messages
    for job in Enrollment.query:
        assert job.scheduled_at.replace(tzinfo=start.tzinfo)==start
        assert job.step==0


def test_drip_domain(studio):
    client, payload, messages = studio
    endpoint = "/s/drip-campaign"
    assert "example.org" in client.get(endpoint + "?new=1").text
    payload["steps"][0].update(subject="Hello {domain}", body="Visit {domain}")
    assert client.post(endpoint, json=payload).status_code == 200
    contact = Contact.query.first()
    account = SendingAccount.query.first()
    for company, website, expected in [
        (None, None, "example.org"),
        (None, "https://www.site.test/path", "site.test"),
        ("company.test", "https://site.test", "company.test"),
    ]:
        contact.company_domain, contact.website = company, website
        raw, _ = delivery.compose_with_thread(account, payload["steps"][0], contact, None)
        message = BytesParser(policy=policy.default).parsebytes(raw)
        assert message["Subject"] == "Hello " + expected
        assert message.get_content().strip() == "Visit " + expected


def test_formatted_drip(studio):
    client, payload, messages = studio
    payload["steps"][0]["body_html"] = (
        '<b>Hello {first_name}</b><div><a href="https://example.org">{domain}</a></div>'
        '<script>bad()</script><img src=x onerror="bad()">')
    saved = client.post("/s/drip-campaign", json=payload)
    assert saved.status_code == 200
    step = saved.json["steps"][0]
    assert "bad()" not in step["body_html"]
    contact = Contact.query.first()
    contact.first_name = "<Ava>"
    raw, _ = delivery.compose_with_thread(SendingAccount.query.first(), step, contact, None)
    message = BytesParser(policy=policy.default).parsebytes(raw)
    html = message.get_body(preferencelist=("html",)).get_content()
    assert "<b>Hello &lt;Ava&gt;</b>" in html and ">example.org</a>" in html
    assert "Hello <Ava>" in message.get_body(preferencelist=("plain",)).get_content()
    payload["steps"][0]["body_html"] = "<div><br></div>"
    assert client.post("/s/drip-campaign", json=payload).status_code == 400


def test_copy_paused_drip(studio):
    client, payload, messages = studio
    endpoint = "/s/drip-campaign"
    payload["steps"][0]["body_html"] = "<b>{domain}</b>"
    original = client.post(endpoint, json=payload).json
    base = f"{endpoint}/{original['id']}"
    active = client.post(base + "/status", json=dict(status="Active", revision=original["revision"])).json
    assert base + "/copy" not in client.get(endpoint).text
    client.post(base + "/copy", data=dict(revision=active["revision"]))
    paused = client.post(base + "/status", json=dict(status="Paused", revision=active["revision"])).json
    assert base + "/copy" in client.get(endpoint).text
    client.post(base + "/copy", data=dict(revision=active["revision"]))
    assert Sequence.query.count() == 1
    result = client.post(base + "/copy", data=dict(revision=paused["revision"]))
    draft = Sequence.query.filter_by(status="Draft").one()
    assert result.status_code == 303 and result.location == f"{endpoint}?id={draft.id}"
    assert draft.name == "Copy of Welcome" and draft.steps == paused["steps"]
    assert draft.account_id == paused["account_id"] and draft.list_id == paused["list_id"]
    assert Enrollment.query.filter_by(sequence_id=draft.id).count() == 0
    assert Enrollment.query.filter_by(sequence_id=original["id"]).count() == 2
    assert db.session.get(Sequence, original["id"]).status == "Paused" and not messages


def test_drip_lists_exclusions_and_paused_review(studio):
    import json
    client, data, messages = studio
    endpoint = "/s/drip-campaign"
    extra, exclude, other = Segment(name="Extra"), Segment(name="Do not send"), Segment(name="Private", workspace_id="other")
    person = Contact(email="new@example.org")
    db.session.add_all([extra, exclude, other, person])
    db.session.flush()
    first, second = Contact.query.filter(Contact.email.like("member%")).order_by(Contact.email).limit(2)
    for group, member in [(extra, first), (extra, person), (exclude, first)]:
        db.session.add(Membership(segment_id=group.id, contact_id=member.id))
    db.session.commit()
    base = data["list_id"]
    assert client.post(endpoint, json=dict(data, exclude_ids=[other.id])).status_code == 400
    assert client.post(endpoint, json=dict(data, list_ids=[])).status_code == 400
    audience = dict(list_ids=[base, extra.id], exclude_ids=[exclude.id])
    assert client.post(endpoint+"/audience", json=audience).json["new"] == 2
    assert client.post(endpoint+"/audience", json=dict(audience, exclude_ids=[])).json["new"] == 3
    draft = client.post(endpoint, json=dict(data, exclude_ids=[exclude.id])).json
    path = endpoint + "/" + str(draft["id"])
    def change(item, state="Active", **kw):
        return client.post(path+"/status", json=dict(status=state, revision=item["revision"], **kw))
    active = change(draft).json
    assert Enrollment.query.one().contact_id == second.id
    paused = change(active, "Paused").json
    saved = client.post(endpoint, json=dict(paused, **audience)).json
    assert saved["added_ids"] == [extra.id]
    assert change(saved).status_code == 409
    review = [json.loads(line) for line in change(saved, preview=True, live=True).data.splitlines()]
    assert review[0]["processed"] == 0 and review[-2]["processed"] == 1
    assert review[-1]["continuing"] == review[-1]["new"] == 1
    assert change(saved, review=review[-1]["review"]).status_code == 200
    assert client.get(path+"/progress").json["counts"] == {"Pending": 2}
    db.session.add(Membership(segment_id=exclude.id, contact_id=second.id))
    db.session.add(Membership(segment_id=exclude.id, contact_id=person.id))
    db.session.commit()
    delivery.dispatch()
    assert not messages and Enrollment.query.filter_by(status="Skipped").count() == 2


def test_stop_on_reply_is_per_sequence_and_contact(studio, monkeypatch):
    from app.modules.drip import inbox
    client, payload, _ = studio
    url = "/s/drip-campaign"
    assert client.post(url, json=dict(payload, stop_on_reply="false")).status_code == 400
    first = client.post(url, json=payload).json
    assert first["stop_on_reply"] is True
    account = SendingAccount.query.one()
    account.mail_settings = {"imap_host": "mail.example.org"}
    db.session.commit()
    second = client.post(url, json=dict(payload, account_id=account.id, stop_on_reply=False)).json
    for draft in (first, second):
        result = client.post(f"{url}/{draft['id']}/status", json=dict(status="Active", revision=draft["revision"]))
        assert result.status_code == 200
    for job in Enrollment.query.all():
        job.step = 1
        job.thread = {"sent_ids": [f"<{job.sequence_id}@example.org>"]}
    db.session.commit()
    monkeypatch.setattr(inbox, "read_replies", lambda *_: [
        ("member0@example.org", f"<{draft['id']}@example.org>") for draft in (first, second)])
    assert inbox.sync_replies() == []
    db.session.expire_all()
    stopped = Enrollment.query.filter_by(status="Replied").one()
    assert stopped.sequence_id == first["id"] and stopped.address == "member0@example.org"
    assert stopped.finished_at and Enrollment.query.filter_by(status="Pending").count() == 3
    path = f"{url}/{second['id']}/status"
    paused = client.post(path, json=dict(status="Paused", revision=2)).json
    assert paused["stop_on_reply"] is False
    saved = client.post(url, json=dict(paused, stop_on_reply=True)).json
    assert saved["stop_on_reply"] is True and saved["status"] == "Paused"


def test_calendar_hours_scope_and_paused_changes(studio):
    from app.modules.drip.models import DripCalendar
    client, data, _ = studio
    url = "/s/settings/calendars"
    endpoint = "/s/drip-campaign"
    assert "Sunday" in client.get(url).text
    assert client.post(url, data={"name": "Empty"}).status_code == 400
    fields = dict(name="Sales", open_0="on", start_0=["09:00","13:00"], end_0=["12:00","16:00"],
                  open_6="on", start_6="15:00", end_6="18:00")
    assert client.post(url, data=dict(fields, end_0=["13:30","16:00"])).status_code == 400
    assert client.post(url, data=fields).status_code == 303
    cal = DripCalendar.query.one()
    assert cal.windows["0"][1][0] == "13:00"
    assert "Sales" in client.get(endpoint+"?new=1").text
    other = DripCalendar(name="Private",workspace_id="other",windows=cal.windows)
    db.session.add(other)
    db.session.commit()
    assert client.get(url+"?id="+str(other.id)).status_code == 404
    assert client.post(endpoint,json=dict(data,calendar_id=other.id)).status_code == 400
    saved = client.post(endpoint,json=data).json
    route = f"{endpoint}/{saved['id']}/status"
    active = client.post(route,json=dict(status="Active",revision=saved["revision"])).json
    paused = client.post(route,json=dict(status="Paused",revision=active["revision"])).json
    changed = client.post(endpoint,json=dict(paused,calendar_id=cal.id)).json
    assert changed["calendar_id"] == cal.id and changed["status"] == "Paused"
    assert client.post(url,data=dict(fields,id=cal.id,name="Adjusted")).status_code == 303
    assert db.session.get(Sequence, saved["id"]).calendar.name == "Adjusted"


def test_paced_calendar_no_sends_in_break_or_closed_days(studio, monkeypatch):
    from app.modules.drip.models import DripCalendar
    from app.modules.drip.calendars import daily_windows, pacing, next_open
    client, payload, messages = studio
    zone = ZoneInfo("America/Sao_Paulo")
    monday = datetime(2026,12,28,9,0,tzinfo=zone)
    cal = DripCalendar(name="Sales", workspace_id="default", windows={"0":[["09:00","12:00"],["13:00","16:00"]]})
    db.session.add(cal)
    db.session.commit()
    windows = daily_windows(cal.windows,monday.date(),zone)
    assert next_open(cal.windows,monday+timedelta(hours=7)) == monday+timedelta(days=7)
    assert pacing(windows,monday,3000,3000,3000) == monday+timedelta(seconds=7.2)
    assert pacing(windows,monday,2,3000,3000) == monday+timedelta(hours=4)
    payload["account"]["daily_limit"] = 3000
    saved = client.post("/s/drip-campaign",json=dict(payload,calendar_id=cal.id)).json
    seq = db.session.get(Sequence,saved["id"])
    seq.status = "Active"
    for person in Contact.query.filter_by(subscription_status="Subscribed"):
        db.session.add(Enrollment(sequence_id=seq.id,contact_id=person.id,address=person.email,due=monday.date()))
    db.session.commit()
    monkeypatch.setattr(delivery,"today",lambda: clock.date())
    monkeypatch.setattr(delivery,"local_now",lambda: clock)
    for minutes, expected in [(-1440,0),(-1,0),(0,1),(1,1),(180,1),(239,1),(240,2),(420,2),(3000,2)]:
        clock = monday + timedelta(minutes=minutes)
        delivery.dispatch()
        assert len(messages) == expected
    assert seq.account.used == 2
