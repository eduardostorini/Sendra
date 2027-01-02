import json
from copy import deepcopy
from email import policy
from email.parser import BytesParser
from io import BytesIO

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact
from app.modules.emails.catalog import BLOCKS, TEMPLATES, block
from app.modules.emails.models import EmailDraft
from app.modules.segments.models import SegmentAttributes


@pytest.fixture()
def client():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
    return app.test_client()


def draft_data():
    return dict(**deepcopy(TEMPLATES["welcome"]), from_name="Studio", from_address="studio@example.org",
                reply_to="reply@example.org", bcc="team@example.org, partner@example.org",
                headers=[{"name": "X-Group", "value": "Design"}], use_owner=True)


def save(client, data, path="/s/emails/save", **extras):
    return client.post(path, data={"message": json.dumps(data), **extras})


def test_custom_field_campaign_variables(client):
    from app.modules.segments.models import SegmentAttributes
    from app.modules.drip.routes import validate_steps
    from app.modules.drip.delivery import compose
    from types import SimpleNamespace

    url = "/s/settings/custom-fields"
    page = client.post(url, data={"label": "Código VIP 2"}, follow_redirects=True)
    assert "{codigo_vip_2}" in page.text
    assert "already exists" in client.post(url, data={"label": "Codigo VIP 2"}, follow_redirects=True).text
    assert "reserved" in client.post(url, data={"label": "First name"}, follow_redirects=True).text
    assert 'value="codigo_vip_2"' in client.get("/s/campaigns/new").text
    assert "codigo_vip_2" in client.get("/s/drip-campaign?new=1").text
    assert 'name="custom.codigo_vip_2"' in client.get("/s/contacts/new").text
    person = {"email": "abel@example.org", "custom.codigo_vip_2": "VIP <A>"}
    created = client.post("/s/contacts/new", data=person)
    assert "VIP &lt;A&gt;" in client.get(created.location).text
    with client.application.app_context():
        contact = Contact.query.one()
        key = contact.id
        attributes = db.session.get(SegmentAttributes, key)
        attributes.attributes = {**attributes.attributes, "owner_name":"Owner"}
        db.session.commit()
        step = validate_steps([dict(day=1, subject="Code {codigo_vip_2}", body="Plan {codigo_vip_2}")])[0]
        raw = compose(SimpleNamespace(sender="Studio",address="studio@example.org"), step, contact)
        assert BytesParser(policy=policy.default).parsebytes(raw)["Subject"] == "Code VIP <A>"
    data = draft_data()
    data["subject"] = "Code {codigo_vip_2|guest}"
    data["preheader"] = "Hello {codigo_vip_2|there}"
    data["design"]["blocks"] = [block("text", text="Plan {codigo_vip_2|none}")]
    preview = client.post("/s/campaigns/preview", json={**data, "contact":key}).json
    assert preview["subject"] == "Code VIP <A>" and preview["preheader"] == "Hello VIP <A>"
    assert "Plan VIP &lt;A&gt;" in preview["html"]
    assert client.post("/s/campaigns/preview", json=data).json["subject"] == "Code guest"
    draft = save(client, data, "/s/campaigns/save").json
    raw = client.get(draft["url"] + "/export/eml?contact=" + key).data
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    assert msg["Subject"] == "Code VIP <A>" and "Plan VIP <A>" in msg.get_body(("plain",)).get_content()
    client.post(f"/s/contacts/{key}/edit", data={"email":person["email"], "custom.codigo_vip_2":""})
    assert client.post("/s/campaigns/preview", json={**data, "contact":key}).json["subject"] == "Code guest"
    with client.application.app_context():
        assert db.session.get(SegmentAttributes, key).attributes == {"owner_name":"Owner"}
    space = client.post("/s/settings/workspaces", data={"name":"Second"}, headers={"Accept":"application/json"}).json
    client.post("/s/settings/workspaces/switch", data={"workspace_id":space["id"]})
    assert "codigo_vip_2" not in client.get("/s/campaigns/new").text
    assert client.post("/s/campaigns/preview", json={**data, "contact":key}).status_code == 404
    assert client.post(url, data={"label":"Código VIP 2"}, follow_redirects=True).text.count("Field added.") == 1


def test_campaign_test_email(client, monkeypatch):
    from app.modules.emails import delivery
    from app.modules.emails.models import CampaignDelivery

    messages = []
    monkeypatch.setattr(delivery, "send_smtp", messages.append)
    saved = save(client, dict(draft_data(), subject="Hello {first_name}"), "/s/campaigns/save",
                 attachments=(BytesIO(b"test"), "sample.txt")).json
    assert 'id="send-test"' in client.get(saved["url"]).text
    path = saved["url"] + "/send-test"
    data = dict(email="tester@example.org", revision=saved["revision"])
    client.application.config["SMTP_HOST"] = ""
    assert client.post(path, data=data).status_code == 503
    client.application.config["SMTP_HOST"] = "smtp.example.org"
    assert client.post(path, data=dict(data, email="bad")).status_code == 400
    assert client.post(path, data=dict(data, revision=0)).status_code == 409
    assert client.post(path, data=data).status_code == 200
    raw, = messages
    message = BytesParser(policy=policy.default).parsebytes(raw)
    assert message["To"] == data["email"] and "Bcc" not in message
    assert message["Subject"] == "Hello Alex"
    assert next(message.iter_attachments()).get_payload(decode=True) == b"test"
    with client.application.app_context():
        assert CampaignDelivery.query.count() == 0


def test_send_group_across_campaigns_and_lists(client, monkeypatch):
    from app.modules.emails import delivery
    from app.modules.emails.models import CampaignDelivery, SendGroup
    from app.modules.segments.models import Membership, Segment

    client.application.config["SMTP_HOST"] = "mock"
    batches = []
    monkeypatch.setattr(delivery.deliver_list, "delay", batches.append)
    for name in ("Launch", "Other"):
        assert client.post("/s/send-group", data={"name": name}).status_code == 303
    assert "Launch" in client.get("/s/send-group").text
    first, second = [save(client, draft_data(), "/s/campaigns/save").json for _ in range(2)]
    with client.application.app_context():
        group, other = [g.id for g in SendGroup.query.order_by(SendGroup.id)]
        hidden = SendGroup(workspace_id="another", name="Private")
        a, b = Segment(name="A"), Segment(name="B")
        one, two = Contact(email="one@example.org"), Contact(email="two@example.org")
        db.session.add_all([a, b, one, two, hidden])
        db.session.flush()
        for segment, person in ((a, one), (b, one), (b, two)):
            db.session.add(Membership(segment_id=segment.id, contact_id=person.id))
        source, target, foreign = a.id, b.id, hidden.id
        db.session.commit()

    def review(draft, segment, key, **extra):
        return client.post(draft["url"] + "/send-list", data=dict(
            revision=draft["revision"], segment=segment, send_group=key, **extra))

    assert "Private" not in client.get(first["url"]).text
    assert review(first, source, foreign).status_code == 400
    preview = review(first, source, group).json
    assert review(first, source, other, confirmation=preview["confirmation"]).status_code == 409
    assert review(first, source, group, confirmation=preview["confirmation"]).status_code == 202
    assert len(batches) == 1
    for state in ("Queued", "Paused", "Sending", "Sent", "Failed", "Cancelled"):
        with client.application.app_context():
            job = CampaignDelivery.query.one()
            assert job.send_group_id == group
            job.status = state
            db.session.commit()
        result = review(second, target, group).json
        excluded = int(state not in ("Failed", "Cancelled"))
        assert (result["count"], result["group_skipped"]) == (2 - excluded, excluded)
        assert review(second, target, other).json["count"] == 2
    assert len(batches) == 1
    with client.application.app_context():
        assert db.session.get(SendGroup, group).duplicates_avoided == 0
        CampaignDelivery.query.one().status = "Sent"
        db.session.commit()
    preview = review(second, target, group).json
    assert preview["group_skipped"] == 1
    assert review(second, target, group, confirmation="stale").status_code == 409
    assert review(second, target, group, confirmation=preview["confirmation"]).status_code == 202
    table = client.get("/s/send-group").text
    assert "Duplicates avoided" in table and '<span class="duplicates-avoided">1</span>' in table
    with client.application.app_context():
        assert db.session.get(SendGroup, group).duplicates_avoided == 1
        assert db.session.get(SendGroup, other).duplicates_avoided == 0


def test_campaign_list_delivery(client, monkeypatch):
    client.application.config.update(CAMPAIGN_PUBLIC_URL="https://example.org", CAMPAIGN_EVENT_TOKEN="test")
    from app.modules.emails import delivery
    from app.modules.segments.models import Membership, Segment, SegmentAttributes

    client.post("/s/settings/custom-fields", data={"label":"Plan code"})
    saved = save(client, dict(draft_data(), subject="Welcome to {plan_code|our list}"), "/s/campaigns/save").json
    with client.application.app_context():
        segment = Segment(name="Newsletter")
        db.session.add(segment)
        db.session.flush()
        for status in ["Subscribed", "Blocked", "Unsubscribed"]:
            contact = Contact(email=status.lower()+"@example.org", subscription_status=status)
            db.session.add(contact)
            db.session.flush()
            db.session.add(SegmentAttributes(contact_id=contact.id, attributes={"plan_code":"Gold"}))
            db.session.add(Membership(segment_id=segment.id, contact_id=contact.id))
        data = dict(segment=segment.id, revision=saved["revision"])
        db.session.commit()
    assert "Newsletter" in client.get(saved["url"]).text
    url = saved["url"] + "/send-list"
    client.application.config["SMTP_HOST"] = ""
    review = client.post(url, data=data).json
    assert review["count"] == 1 and "SMTP" in review["problem"]
    client.application.config["SMTP_HOST"] = "mock"
    jobs, messages = [], []
    monkeypatch.setattr(delivery.deliver_list, "delay", jobs.append)
    monkeypatch.setattr(delivery, "send_smtp", messages.append)
    assert client.post(url, data={**data, "confirmation": "stale"}).status_code == 409
    assert not jobs
    data["confirmation"] = review["confirmation"]
    queued = client.post(url, data=data)
    assert queued.status_code == 202
    progress = saved["url"] + "/progress?batch=" + queued.json["batch"]
    assert "Delivery progress" in client.get(progress).text
    live = progress + "&live=1"
    assert client.get(live).json["counts"] == {"Queued": 1}
    assert client.get(saved["url"] + "/progress?batch=missing").status_code == 404
    assert client.post(url, data=data).status_code == 400
    assert "Queued or sending: 1" in client.post(url, data={"revision": data["revision"], "segment": data["segment"]}).json["problem"]
    control = saved["url"] + "/control/"
    assert client.post(control + "pause", data=data).status_code == 303
    assert client.get(live).json["counts"] == {"Paused": 1}
    with client.application.app_context():
        delivery.deliver_list.run(jobs[0])
    assert not messages and "Paused" in client.get("/s/campaigns").text
    edited = save(client, dict(draft_data(), revision=data["revision"], subject="Welcome to {plan_code|our list}"),
                  saved["url"] + "/save").json
    data["revision"] = edited["revision"]
    assert client.post(control + "resume", data=data).status_code == 303
    with client.application.app_context():
        delivery.deliver_list.run(jobs[0])
        delivery.deliver_list.run(jobs[0])
    preview = client.post(url, data={"revision": data["revision"], "segment": data["segment"]}).json
    assert preview["count"] == 0 and "Already sent: 1" in preview["problem"]
    report = client.get(live)
    assert report.json["counts"] == {"Sent": 1}
    assert report.json["recipients"] == [{"email": "subscribed@example.org", "status": "Sent"}]
    assert "no-store" in report.headers["Cache-Control"]
    assert len(messages) == 1 and b"To: subscribed@example.org" in messages[0]
    assert b"Subject: Welcome to Gold" in messages[0]
    message = BytesParser(policy=policy.default).parsebytes(messages[0])
    html = message.get_body(("html",)).get_content()
    path = "/campaign-events/" + message["Message-ID"].split("@")[0].split("-")[1]
    assert path + "/open.gif" in html
    for _ in range(2):
        assert client.get(path + "/open.gif").status_code == 200
        assert client.get(path + "/0").status_code == 302
    monkeypatch.setenv("SENDRA_IP_PROXY", "192.168.1.10")
    assert client.get(path + "/open.gif", environ_base={"REMOTE_ADDR": "8.8.8.8"},
                      headers={"X-Real-IP": "9.9.9.9"}).status_code == 200
    assert client.get(path + "/0", environ_base={"REMOTE_ADDR": "192.168.1.10"},
                      headers={"X-Real-IP": "2001:4860:4860::8888"}).status_code == 302
    with client.application.app_context():
        person = Contact.query.filter_by(email="subscribed@example.org").one()
        key = person.id
        recorded = [a.metadata_json["ip"] for a in person.activities if a.type.startswith("tracking_")]
        assert set(recorded) == {"8.8.8.8", "2001:4860:4860::8888"}
    history = client.get("/s/contacts/" + key).text
    assert "8.8.8.8" in history and "United States" in history and "country-flag" in history
    assert "2001:4860:4860::8888" in client.get("/s/contacts").text
    for event in ("reply", "bounce"):
        payload = dict(event=event, message_id=message["Message-ID"], recipient="subscribed@example.org")
        assert client.post("/campaign-events/feedback", json=payload).status_code == 403
        assert client.post("/campaign-events/feedback", json=payload,
                           headers={"Authorization": "Bearer test"}).status_code == 204
    table = client.get("/s/campaigns").text
    assert '<td>1</td><td>1</td><td>0</td>' in table
    assert table.count('title="1 / 1">100.0%</td>') == 4


def test_cancel_campaign_keeps_history(client):
    assert '<td>0</td><td>0</td><td>0</td>' not in client.get("/s/campaigns").text
    saved = save(client, draft_data(), "/s/campaigns/save").json
    assert '<td>0</td><td>0</td><td>0</td>' in client.get("/s/campaigns").text
    url = saved["url"]
    data = dict(revision=saved["revision"])
    assert client.post(url + "/control/cancel", data=data).status_code == 303
    assert "Cancelled" in client.get("/s/campaigns").text
    assert client.post(url + "/send-list", data={"revision": data["revision"] + 1}).status_code == 409


def test_campaign_builder_and_separate_drafts(client):
    library = client.get("/s/campaigns")
    assert library.status_code == 200 and '/s/campaigns/new' in library.text
    editor = client.get("/s/campaigns/new?template=welcome").text
    for label in ("Advanced", "Custom headers", "Attachments", "Campaign details", "Audience", "Review &amp; send"):
        assert label in editor
    assert 'name="include_unsubscribed" role="switch" checked' not in editor
    data = draft_data()
    data["internal_name"] = "Campaign draft only"
    response = save(client, data, "/s/campaigns/save", attachments=(BytesIO(b"sample"), "notes.txt"))
    assert response.status_code == 200
    saved = response.json
    assert saved["url"].startswith("/s/campaigns/")
    assert client.get(saved["attachments"][0]["url"]).data == b"sample"
    assert data["internal_name"] in client.get("/s/campaigns").text
    assert data["internal_name"] not in client.get("/s/emails").text
    assert client.get(saved["url"].replace("/campaigns/", "/emails/")).status_code == 404
    assert client.get(saved["export"]).status_code == 200
    table = client.get("/s/campaigns").text
    assert f'action="{saved["url"]}/duplicate"' in table and ">Copy</button>" in table
    copied = client.post(saved["url"] + "/duplicate")
    assert copied.location.startswith("/s/campaigns/") and copied.location != saved["url"]
    assert "Campaign draft only (copy)" in client.get(copied.location).text


def test_templates_and_blocks(client):
    library = client.get("/s/emails")
    assert library.status_code == 200 and "/s/emails/new" in library.text
    for key, template in TEMPLATES.items():
        response = client.get("/s/emails/new?template=" + key)
        assert response.status_code == 200 and template["internal_name"] in response.text
        assert save(client, template).status_code == 200
    data = draft_data()
    data["design"]["blocks"] = [block(key) for key in BLOCKS]
    preview = client.post("/s/emails/preview", json={**data, "editing": True})
    assert preview.status_code == 200 and preview.json["html"].count("data-block=") == len(BLOCKS)
    assert save(client, data).status_code == 200


def test_draft_lifecycle_and_stale_save(client):
    data = draft_data()
    file = (BytesIO(b"content"), "notes.txt")
    created = save(client, data, attachments=file).json
    url = created["url"]
    assert data["subject"] in client.get(url).text
    assert data["internal_name"] in client.get("/s/emails?q=Welcome").text
    assert client.get(created["attachments"][0]["url"]).data == b"content"
    duplicate = client.post(url + "/duplicate")
    assert duplicate.status_code == 303
    data.update(revision=created["revision"], subject="Updated subject")
    response = save(client, data, created["save"], remove=str(created["attachments"][0]["id"]))
    assert response.json["attachments"] == []
    assert save(client, data, created["save"]).status_code == 409
    assert client.post(url + "/delete", data=dict(revision=response.json["revision"])).status_code == 303
    assert client.get(url).status_code == 404
    with client.application.app_context():
        copy = EmailDraft.query.one()
        assert copy.subject != "Updated subject"
        assert copy.attachments[0].content == b"content"


def test_export_contact_settings_and_inline_images(client):
    with client.application.app_context():
        person = Contact(first_name="Ana", email="ana@example.org", subscription_status="Unsubscribed")
        db.session.add(person)
        db.session.flush()
        key = person.id
        db.session.add(SegmentAttributes(contact_id=key, attributes={"owner": "Elle <elle@example.org>"}))
        db.session.commit()
    data = draft_data()
    data["design"]["blocks"].append(block("image", url="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="))
    created = save(client, data, attachments=(BytesIO(b"hello"), "hello.txt")).json
    export = created["url"] + "/export/eml?contact=" + key
    assert client.get(export).status_code == 400
    data.update(revision=created["revision"], include_unsubscribed=True)
    assert save(client, data, created["save"]).status_code == 200
    response = client.get(export)
    assert response.status_code == 200
    msg = BytesParser(policy=policy.default).parsebytes(response.data)
    assert "Ana" in msg["Subject"] and "elle@example.org" in msg["From"]
    assert msg["Reply-To"] == "reply@example.org"
    assert "partner@example.org" in msg["Bcc"] and msg["X-Group"] == "Design"
    assert next(msg.iter_attachments()).get_payload(decode=True) == b"hello"
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "cid:" in html and data["preheader"] in html and "data-block=" not in html
    assert b"data:image/gif" in client.get(created["url"] + "/export/html").data
    with client.application.app_context():
        db.session.get(Contact, key).email_status = "Bounced"
        db.session.commit()
    assert client.get(export).status_code == 400


def test_editor_rejects_bad_values_and_escapes_content(client):
    data = draft_data()
    assert save(client, {**data, "headers": [{"name":"X-Info","value":"hi\r\nTo: person@example.org"}]}).status_code == 400
    assert save(client, {**data, "from_address":"bad"}).status_code == 400
    data["design"]["blocks"] = [block("button", url="javascript:alert(1)")]
    assert save(client, data).status_code == 400
    data["design"]["blocks"] = [block("text", text="**Hello** <script>alert(1)</script>")]
    html = client.post("/s/emails/preview", json=data).json["html"]
    assert "<strong>Hello</strong>" in html and "<script>" not in html
    with client.application.app_context():
        db.session.add(EmailDraft(internal_name="Private", design=data["design"], workspace_id="other"))
        db.session.commit()
        key = EmailDraft.query.one().id
    assert client.get(f"/s/emails/{key}").status_code == 404


def test_builder_upload_and_concurrent_file_edits(client):
    data = draft_data()
    large = json.dumps(data, indent=8000).encode()
    assert len(large) > 512000
    response = client.post("/s/emails/save", data={
        "message": (BytesIO(large), "design.json"), "attachments": (BytesIO(b"invoice"), "invoice.pdf")
    })
    assert response.status_code == 200
    saved = response.json
    data["revision"] = saved["revision"]
    data["headers"].append({"name":"List-Unsubscribe","value":"<mailto:remove@example.org>"})
    assert save(client, data, saved["save"]).status_code == 200
    assert save(client, data, saved["save"], remove=str(saved["attachments"][0]["id"])).status_code == 409
    assert client.get(saved["attachments"][0]["url"]).data == b"invoice"
    page = client.get(saved["url"])
    assert page.text.count("data-kind=") == len(BLOCKS)
    assert all(f'data-kind="{key}"' in page.text for key in BLOCKS)


@pytest.mark.parametrize("name, expected", [("Ana", "Ana"), ("", "amigo"), ("   ", "amigo")])
def test_personalized_subject_and_text_with_fallback(client, name, expected):
    with client.application.app_context():
        contact = Contact(first_name=name, email="person@example.org")
        db.session.add(contact)
        db.session.commit()
        key = contact.id
    data = draft_data()
    data["subject"] = "Olá, {firstname|amigo}!"
    data["preheader"] = "{lastname|Boas-vindas}"
    data["design"]["blocks"] = [block("text", text="Oi **{firstname|amigo}** · {company_name|Minha empresa}")]
    created = save(client, data).json
    preview = client.post("/s/emails/preview", json={**data, "contact":key}).json
    assert preview["subject"] == f"Olá, {expected}!"
    assert preview["preheader"] == "Boas-vindas"
    text = f"Oi <strong>{expected}</strong> · Minha empresa"
    assert text in preview["html"]
    url = created["url"] + "/export/"
    assert text in client.get(url + "html?contact=" + key).text
    raw = client.get(url + "eml?contact=" + key).data
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    assert msg["Subject"] == preview["subject"]
    assert text in msg.get_body(preferencelist=("html",)).get_content()
    assert f"Oi **{expected}**" in msg.get_body(preferencelist=("plain",)).get_content()
    assert "{firstname|amigo}" in client.get(created["url"]).text


def test_token_aliases_and_literal_fallback(client):
    from app.modules.emails.message import personalize
    values = dict(first_name="Rita", last_name=None, company_name="Sendra", email="rita@example.org")
    assert personalize("{firstname} {first_name} {lastname|da Silva}", values) == "Rita Rita da Silva"
    assert personalize("{companyname} · {email}", values) == "Sendra · rita@example.org"
    assert personalize("{lastname}/{unknown|test}", values) == "/{unknown|test}"
    data = draft_data()
    data["design"]["blocks"] = [block("text", text="{lastname|<img src=x>}")]
    with client.application.app_context():
        contact = Contact(first_name="Rita", email="rita@example.org", last_name="")
        db.session.add(contact)
        db.session.commit()
        data["contact"] = contact.id
    body = client.post("/s/emails/preview", json=data).json["html"]
    assert "&lt;img src=x&gt;" in body and "<img src=x>" not in body


def test_campaign_recipients(client):
    from app.modules.emails.models import CampaignDelivery
    from app.modules.segments.models import Membership

    url = save(client, draft_data(), "/s/campaigns/save").json["url"] + "/recipients"
    with client.application.app_context():
        draft = EmailDraft.query.one()
        for name, opened in [("unknown", None), ("read", True), ("unread", False), ("changed", False)]:
            person = Contact(email=name+"@example.org")
            db.session.add(person)
            db.session.flush()
            db.session.add(CampaignDelivery(campaign_id=draft.id, contact_id=person.id, segment_id=1,
                revision=1, address=person.email if name != "changed" else "old@example.org",
                status="Sent", batch="batch", opened=opened, clicked=opened, replied=opened))
        db.session.commit()
    assert url in client.get("/s/campaigns").text
    for event in ("opened", "clicked", "replied"):
        html = client.get(url+"?event="+event).text
        assert "read@example.org" in html and "unread@example.org" not in html
    html = client.get(url+"?event=unopened").text
    assert "unread@example.org" in html and "unknown@example.org" not in html
    assert client.post(url+"?event=invalid").status_code == 404
    response = client.post(url+"?event=unopened")
    assert response.status_code == 303 and "/new?prospect_list=" in response.location
    with client.application.app_context():
        member = Membership.query.one()
        assert db.session.get(Contact, member.contact_id).email == "unread@example.org"
        assert f'value="{member.segment_id}" selected' in client.get(response.location).text


def test_campaign_multiple_lists_and_workspace(client, monkeypatch):
    from app.modules.emails import delivery
    from app.modules.emails.models import CampaignDelivery
    from app.modules.segments.models import Membership, Segment

    client.application.config["SMTP_HOST"] = "mock"
    batches, sent = [], []
    monkeypatch.setattr(delivery.deliver_list, "delay", batches.append)
    monkeypatch.setattr(delivery, "send_smtp", sent.append)
    draft = save(client, draft_data(), "/s/campaigns/save").json
    with client.application.app_context():
        a, b, other = Segment(name="A"), Segment(name="B"), Segment(name="C", workspace_id="other")
        one, two, three = [Contact(email=f"person{i}@example.org") for i in range(3)]
        db.session.add_all([a,b,other,one,two,three,Contact(email="blocked@example.org", subscription_status="Blocked"),
                            Contact(email="foreign@example.org", workspace_id="other")])
        db.session.flush()
        for seg, person in [(a,one),(b,one),(b,two)]:
            db.session.add(Membership(segment_id=seg.id, contact_id=person.id))
        ids, foreign = [a.id,b.id], other.id
        db.session.commit()

    def post(**params):
        return client.post(draft["url"]+"/send-list", data=dict(revision=draft["revision"], **params))

    assert post().status_code == 400
    assert post(segment=ids+[foreign]).status_code == 400
    assert post(scope="workspace",segment=ids).status_code == 400
    assert post(segment=["bad",ids[0]]).status_code == 400
    steps = [json.loads(line) for line in post(segment=ids,live="1").data.splitlines()]
    assert steps[0]["processed"] == 0 and steps[-2]["processed"] == 2
    assert steps[-1]["planned"] == 2
    assert post(scope="workspace", exclude_segment=foreign).status_code == 400
    assert post(segment=ids, exclude_segment="bad").status_code == 400
    filtered = post(segment=ids, exclude_segment=ids[0]).json
    assert filtered["planned"] == filtered["list_excluded"] == 1
    assert post(segment=ids, exclude_segment=ids).json["planned"] == 0
    assert post(segment=ids, confirmation=filtered["confirmation"]).status_code == 409
    workspace = post(scope="workspace", exclude_segment=ids).json
    assert workspace["planned"] == 1 and workspace["list_excluded"] == 2
    assert post(scope="workspace").json["planned"] == 3
    assert post(scope="workspace",confirmation=steps[-1]["confirmation"]).status_code == 409
    assert not batches
    assert post(segment=ids, exclude_segment=ids[0], confirmation=filtered["confirmation"]).status_code == 202
    preview = post(scope="workspace", exclude_segment=ids).json
    assert preview["planned"] == 1
    assert post(scope="workspace", exclude_segment=ids, confirmation=preview["confirmation"]).status_code == 202
    with client.application.app_context():
        for batch in batches:
            delivery.deliver_list.run(batch)
        assert CampaignDelivery.query.filter_by(status="Sent").count() == len(sent) == 2
        assert CampaignDelivery.query.filter_by(address="person0@example.org").count() == 0

def test_campaign_rate(client, monkeypatch):
    from app.modules.emails import delivery
    from app.modules.contacts.models import Contact
    from datetime import timedelta
    client.application.config["SMTP_HOST"] = "mock"
    draft = save(client, draft_data(), "/s/campaigns/save").json
    with client.application.app_context():
        db.session.add_all([Contact(email=f"pace{i}@example.org") for i in range(2)])
        db.session.commit()
    sent, waits = [], []
    monkeypatch.setattr(delivery.deliver_list, "delay", lambda batch: None)
    monkeypatch.setattr(delivery.deliver_list, "apply_async", lambda args,countdown: waits.append(countdown))
    monkeypatch.setattr(delivery, "send_smtp", sent.append)
    def post(rate, **kw):
        return client.post(draft["url"]+"/send-list", data=dict(scope="workspace", revision=draft["revision"], per_minute=rate, **kw))
    for bad in ("0", "-1", "1.5", "1001"):
        assert post(bad).status_code == 400
    token = post("10").json["confirmation"]
    assert post("11", confirmation=token).status_code == 409
    batch = post("10", confirmation=token).json["batch"]
    with client.application.app_context():
        clock = delivery.now()
        monkeypatch.setattr(delivery, "now", lambda: clock)
        delivery.deliver_list.run(batch)
        assert len(sent)==1 and waits==[6]
        clock += timedelta(seconds=5)
        delivery.deliver_list.run(batch)
        assert len(sent)==1 and waits[-1]==1
        clock += timedelta(seconds=1)
        delivery.deliver_list.run(batch)
        assert len(sent)==2
