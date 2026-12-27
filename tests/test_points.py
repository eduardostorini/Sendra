import json
from unittest.mock import MagicMock, Mock

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, ContactActivity, Tag
from app.modules.emails.catalog import TEMPLATES
from app.modules.emails.models import EmailDraft
from app.modules.points import tasks
from app.modules.points.models import PointEntry, PointRun, PointTrigger
from app.modules.points.routes import contact_balance
from app.modules.points.scoring import ACTIONS, ADJUST
from app.modules.segments.filters import matching_contacts
from app.modules.segments.models import Membership, Segment, SegmentAttributes


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr("app.modules.points.routes.contacts_changed", Mock())
    monkeypatch.setattr(tasks, "contacts_changed", Mock())
    app = create_app(TestConfig)
    app.config.update(POINTS_EVENT_TOKEN="unit-key", POINTS_WEBHOOK_URL="", SMTP_HOST="")
    with app.app_context():
        db.create_all()
        contact = Contact(first_name="Lia", email="lia@example.org")
        db.session.add(contact)
        db.session.commit()
        yield app.test_client(), contact.id


base = "/s/points"


def trigger(client, action, target="", threshold=25, **others):
    path = base + "/triggers/events/new?type=" + action
    assert client.get(path).status_code == 200
    response = client.post(
        path, data=dict(name=action, threshold=threshold, target=target, enabled="on", **others)
    )
    assert response.status_code == 303, response.text[:250]


def activity(client, key, kind, **fields):
    response = client.post(base + "/contacts/" + key, data=dict(type=kind, **fields))
    assert response.status_code == 303
    return contact_balance(key)


def test_actions_and_imported_balance(setup):
    client, key = setup
    page = client.get(base)
    assert page.status_code == 200 and page.text.count('role="switch"') == len(ACTIONS)
    assert client.get(base + "/triggers/events/new").status_code == 200
    db.session.add(SegmentAttributes(contact_id=key, attributes={"points": "7", "owner": "A"}))
    db.session.add(ContactActivity(contact_id=key, type="email_read", description="Opened"))
    db.session.commit()
    assert contact_balance(key) == "12"
    rules = {name: info[2] for name, info in ACTIONS.items()}
    rules.update(email_read=13, active=["email_read"])
    assert client.post(base + "/actions", data=rules).status_code == 303
    assert activity(client, key, "email_opened") == "25"
    assert activity(client, key, "asset_downloaded") == "25"
    client.post(base + "/actions", data={"reset": 1})
    assert activity(client, key, ADJUST, previous="25", total=-2) == "-2"
    assert activity(client, key, ADJUST, previous="25", total=30) == "-2"
    assert db.session.get(SegmentAttributes, key).attributes["owner"] == "A"
    assert len(PointEntry.query.all()) == 4
    assert "Edit score" in client.get("/s/contacts/" + key).text
    assert "lia@example.org" in client.get(base + "?tab=history").text
    assert "lia@example.org" not in client.get(base + "?tab=history&q=other").text


def test_stage_is_unavailable_in_trigger_picker_and_direct_requests(setup):
    client, _ = setup
    path = base + "/triggers/events/new"
    for page in [base, path]:
        assert "lead.changestage" not in client.get(page).text
    assert client.get(path + "?type=lead.changestage").status_code == 400
    assert client.post(path, data={"action": "lead.changestage"}).status_code == 400


def test_threshold_actions_and_idempotent_ingestion(setup):
    client, key = setup
    segment = Segment(name="Qualified")
    db.session.add(segment)
    db.session.commit()
    trigger(client, "lead.changelists", segment.id)
    trigger(client, "lead.changetags", new_tag="Hot lead")
    trigger(client, "campaign.changecampaign", "Spring")
    trigger(client, "plugin.leadpush")
    event = {"event_id": "form-1", "type": "form_submitted", "contact_id": key}
    auth = {"Authorization": "Bearer unit-key"}
    assert client.post(base + "/events", json=event).status_code == 401
    response = client.post(base + "/events", json=event, headers=auth)
    assert response.json["points"] == "25" and response.json["applied"]
    assert not client.post(base + "/events", json=event, headers=auth).json["applied"]
    person = db.session.get(Contact, key)
    assert [tag.name for tag in person.tags] == ["Hot lead"]
    assert Membership.query.count() == 1
    assert db.session.get(SegmentAttributes, key).attributes["campaign"] == "Spring"
    assert PointRun.query.count() == 4
    assert "Needs setup" in client.get(base + "?tab=runs").text
    assert client.get(base + "?tab=triggers").status_code == 200
    assert activity(client, key, "unsubscribed") == "0"
    assert activity(client, key, "form_submitted") == "25"
    assert PointRun.query.count() == 4
    dynamic = Segment(
        name="Scored",
        workspace_id="default",
        match="all",
        rules=[{"field": "points", "operator": "greater than", "value": "20"}],
    )
    assert key in db.session.scalars(matching_contacts(dynamic)).all()


def test_pause_remove_and_draft_notifications(setup, monkeypatch):
    client, key = setup
    tag = Tag(name="Cold")
    person = db.session.get(Contact, key)
    person.tags.append(tag)
    draft = EmailDraft(**TEMPLATES["welcome"], from_address="from@example.org", bcc="team@example.org")
    db.session.add(draft)
    db.session.commit()
    trigger(client, "lead.changetags", tag.id, operation="remove")
    trigger(client, "email.send", draft.id)
    trigger(client, "email.send_to_user", draft.id, recipient="user@example.org")
    saved = PointTrigger.query.filter_by(action="lead.changetags").one()
    path = base + f"/triggers/{saved.id}/"
    client.post(path + "toggle", data={"revision": saved.revision})
    assert activity(client, key, "form_submitted") == "25"
    assert len(person.tags) == 1
    assert PointRun.query.count() == 2
    client.post(path + "toggle", data={"revision": saved.revision})
    assert activity(client, key, "unsubscribed") == "0"
    assert activity(client, key, "form_submitted") == "25"
    assert not person.tags
    client.application.config.update(SMTP_HOST="localhost", SMTP_SECURITY="plain")
    smtp = Mock()
    server = MagicMock()
    server.__enter__.return_value = smtp
    smtp.send_message.return_value = {}
    monkeypatch.setattr(tasks.smtplib, "SMTP", lambda *a, **k: server)
    monkeypatch.setattr(tasks, "dispatch", lambda job: tasks.deliver_trigger.run(job))
    monkeypatch.setattr("app.modules.points.routes.dispatch", tasks.dispatch)
    for row in PointRun.query.filter_by(status="Needs setup").all():
        assert client.post(base + f"/runs/{row.id}/retry").status_code == 303
        tasks.deliver_trigger.run(row.id)
    assert smtp.send_message.call_count == 2
    assert {str(call.args[0]["To"]) for call in smtp.send_message.call_args_list} == {
        "user@example.org",
        "lia@example.org",
    }
    assert contact_balance(key) == "26"
    assert PointRun.query.filter_by(status="Sent").count() == 2
    assert client.post(path + "delete", data={"revision": saved.revision}).status_code == 303


def test_integration_dispatch_follows_commit_and_rollback(setup, monkeypatch):
    client, key = setup
    client.application.config["POINTS_WEBHOOK_URL"] = "https://crm.example.org/import"
    trigger(client, "plugin.leadpush")
    queued = Mock()
    monkeypatch.setattr(tasks, "dispatch", queued)
    db.session.add(ContactActivity(contact_id=key, type="form_submitted", description="Example"))
    db.session.flush()
    db.session.flush()
    queued.assert_not_called()
    db.session.rollback()
    queued.assert_not_called()
    assert PointRun.query.count() == 0
    assert contact_balance(key) == "0"
    assert activity(client, key, "form_submitted") == "25"
    row = PointRun.query.one()
    queued.assert_called_once_with(row.id)
    connection = Mock()
    connection.getresponse.return_value.status = 204
    monkeypatch.setattr(tasks, "HTTPSConnection", lambda *args, **kwargs: connection)
    tasks.deliver_trigger.run(row.id)
    tasks.deliver_trigger.run(row.id)
    connection.request.assert_called_once()
    verb, path, body, headers = connection.request.call_args.args
    assert verb == "POST" and path == "/import"
    assert json.loads(body)["points"] == "25"
    assert "Idempotency-Key" in headers
    assert PointRun.query.filter_by(status="Delivered").count() == 1


def test_two_thresholds_same_segment_and_bulk_activity(setup):
    client, key = setup
    segment = Segment(name="Interested")
    db.session.add(segment)
    db.session.commit()
    for threshold in (5, 10):
        trigger(client, "lead.changelists", segment.id, threshold=threshold)
    assert activity(client, key, "asset_downloaded") == "15"
    assert Membership.query.count() == 1 and PointRun.query.count() == 2
    db.session.add_all(
        [
            ContactActivity(contact_id=key, type="email_opened", description="View"),
            ContactActivity(contact_id=key, type="email_clicked", description="Click"),
        ]
    )
    db.session.commit()
    assert contact_balance(key) == "30"
    page = client.get("/s/contacts?sort=points&points=30")
    assert page.status_code == 200 and "contact-points" in page.text
    assert "lia@example.org" not in client.get("/s/contacts?points=99").text
    assert client.get("/s/contacts/suggestions?field=points").json == ["30"]
    assert client.get("/s/contacts?points=0").text.count('class="contact-score"') == 0
    assert page.text.index('Sort Score Point') < page.text.index('Sort Email')
    assert 'name="points"' in page.text
