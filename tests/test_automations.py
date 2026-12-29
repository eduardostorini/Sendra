import json
from datetime import timedelta
from unittest.mock import Mock

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db, celery_app
from app.modules.automations.routes import Automation, AutomationRun
from app.modules.automations import tasks
from app.modules.contacts.models import Contact, ContactActivity, ContactNote, utcnow
from app.modules.forms.models import PublishedForm
from app.modules.segments.models import Membership, Segment


@pytest.fixture
def client():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        yield app.test_client()


def flow(*blocks):
    nodes = [dict(id=i, kind=kind, values=values, x=0, y=i*120)
             for i, (kind, *values) in enumerate(blocks, 1)]
    edges = [{"from": i, "to": i+1, "port": "Next"} for i in range(1, len(nodes))]
    return dict(name="Welcome", graph=dict(nodes=nodes, edges=edges))


def test_automatic_checks_and_pause(client, monkeypatch):
    url = "/s/automations"
    assert "Automatic checks every 15 minutes" in client.get(url).text
    schedule = celery_app.conf.beat_schedule["check-automations"]
    assert schedule["schedule"].minute == {0, 15, 30, 45}
    assert schedule["task"] == tasks.check_automations.name
    assert celery_app.amqp.router.route({}, tasks.run_automation.name)["queue"].name == "automations"
    segment = Segment(name="Test list")
    person = Contact(email="one@example.org")
    other = Contact(workspace_id="other", email="two@example.org")
    db.session.add_all([segment, person, other])
    db.session.flush()
    for contact in (person, other):
        db.session.add(Membership(segment_id=segment.id, contact_id=contact.id))
    db.session.commit()
    data = flow(("list", str(segment.id)), ("note", "Welcome"), ("delay", "15", "Minutes"), ("note", "Second"))
    saved = client.post(url, json=data).json
    job = Mock()
    monkeypatch.setattr(tasks.run_automation, "delay", job)
    tasks.check_automations.run()
    job.assert_not_called()
    active = client.post(url, json={**data, **saved, "enabled": True}).json
    assert active["enabled"]
    key = active["id"]
    tasks.check_automations.run()
    job.assert_called_once_with(key)
    tasks.run_automation.run(key)
    tasks.run_automation.run(key)
    assert ContactNote.query.one().body == "Welcome"
    run = AutomationRun.query.one()
    assert run.status == "Waiting"
    run.due_at = utcnow() - timedelta(seconds=1)
    db.session.commit()
    paused = client.post(f"{url}/{key}/pause", json={"revision": active["revision"]}).json
    assert not paused["enabled"]
    tasks.run_automation.run(key)
    assert ContactNote.query.count() == 1
    assert client.post(url, json={**data, **paused, "enabled": True}).json["enabled"]
    tasks.run_automation.run(key)
    tasks.run_automation.run(key)
    assert ContactNote.query.count() == 2
    assert client.get(f"{url}/{key}").json["completed"] == 1


def test_form_and_decision(client):
    form = PublishedForm(definition={"name": "Signup"})
    contact = Contact(email="first@example.org", city="Recife")
    db.session.add_all([form, contact])
    db.session.commit()
    assert "Signup" in client.get("/s/automations").text
    data = flow(("form", str(form.id)), ("condition", "City", "Equals", "Recife"),
                ("note", "Local"), ("end",))
    data["graph"]["edges"][1:] = [{"from": 2, "to": 3, "port": "Yes"}, {"from": 2, "to": 4, "port": "No"}]
    result = client.post("/s/automations", json=dict(data, enabled=True)).json
    tasks.run_automation.run(result["id"])
    assert AutomationRun.query.count() == 0
    db.session.add(ContactActivity(contact_id=contact.id, type="form_submitted", description="Signup",
                                   metadata_json={"form_id": form.id}))
    db.session.commit()
    tasks.run_automation.run(result["id"])
    assert ContactNote.query.one().body == "Local"


def test_deal_created_once_and_workspace_scoped(client):
    from app.modules.deals.models import Deal, Pipeline, Stage

    segment = Segment(name="Leads")
    contact = Contact(email="lead@example.org")
    stage = Stage(name="Open", position=0, pipeline=Pipeline(name="Sales"))
    db.session.add_all([segment, contact, stage])
    db.session.flush()
    db.session.add(Membership(segment_id=segment.id, contact_id=contact.id))
    db.session.commit()
    data = flow(("list", str(segment.id)), ("create", "Renewal", str(stage.id), "250.25"), ("end",))
    key = client.post("/s/automations", json=dict(data, enabled=True)).json["id"]
    tasks.run_automation.run(key)
    tasks.run_automation.run(key)
    assert Deal.query.one().contacts == [contact]
    assert str(Deal.query.one().amount) == "250.25"


def test_failure_rolls_back_contact_actions(client, monkeypatch):
    segment = Segment(name="Leads")
    person = Contact(email="test@example.org")
    db.session.add_all([segment, person])
    db.session.flush()
    db.session.add(Membership(segment_id=segment.id, contact_id=person.id))
    db.session.commit()
    data = flow(("list", str(segment.id)), ("note", "Before failure"), ("note", "After failure"))
    key = client.post("/s/automations", json=dict(data, enabled=True)).json["id"]
    action = tasks.action

    def fail_second(kind, values, contact, attributes):
        if values[0] == "After failure":
            raise ValueError("Unavailable")
        action(kind, values, contact, attributes)

    monkeypatch.setattr(tasks, "action", fail_second)
    tasks.run_automation.run(key)
    assert AutomationRun.query.one().status == "Failed"
    assert not ContactNote.query.count()


def test_activation_rejects_foreign_resources_and_simulation_blocks(client):
    db.session.add_all([Segment(name="Local"), Segment(name="Private", workspace_id="other")])
    db.session.commit()
    for graph in (flow(("list", "2"), ("note", "Private")), flow(("list", "1"), ("webhook", "url", "POST"))):
        assert client.post("/s/automations", json=dict(graph, enabled=True)).status_code == 400
    assert not Automation.query.count()


def test_automation_table_and_management_actions(client):
    segment = Segment(name="Leads")
    db.session.add(segment)
    db.session.commit()
    data = flow(("list", str(segment.id)), ("end",))
    saved = client.post("/s/automations", json=data).json
    page = client.get("/s/automations").text
    assert "Contacts" in page and "Pending" in page and "Completed" in page
    assert "Welcome" in page

    renamed = client.post(f"/s/automations/{saved['id']}/rename",
                          json={"revision": saved["revision"], "name": "Onboarding"}).json
    assert renamed["name"] == "Onboarding"
    resumed = client.post(f"/s/automations/{saved['id']}/resume",
                          json={"revision": renamed["revision"]}).json
    assert resumed["enabled"]
    paused = client.post(f"/s/automations/{saved['id']}/pause",
                         json={"revision": resumed["revision"]}).json
    cancelled = client.post(f"/s/automations/{saved['id']}/cancel",
                            json={"revision": paused["revision"]}).json
    assert cancelled["cancelled"] and not cancelled["enabled"]
    assert client.post(f"/s/automations/{saved['id']}/resume",
                       json={"revision": cancelled["revision"]}).status_code == 409


def test_property_enrollment_and_company_filter(client):

    br = Contact(email="one@example.org", country="Brazil", company_name="Acme",
                 company_domain="acme.org", industry="Technology")
    later = Contact(email="two@example.org", country="Argentina", company_name="Bravo")
    foreign = Contact(email="other@example.net", country="Brazil", workspace_id="other")
    db.session.add_all([br, later, foreign])
    db.session.commit()
    start = json.dumps([dict(field="country", operator="equals", value="Brazil"),
                        dict(field="email", operator="is not empty", value="")])
    branch = json.dumps([dict(field="industry", operator="equals", value="Technology"),
                         dict(field="company_domain", operator="equals", value="other.org")])
    data = flow(("properties", "all", start), ("filter", "any", branch), ("note", "Matched"), ("note", "Other"))
    data["graph"]["edges"][1:] = [{"from":2, "to":3, "port":"Yes"}, {"from":2, "to":4, "port":"No"}]
    response = client.post("/s/automations",json=dict(data,enabled=True))
    assert response.status_code == 200, response.text
    key = response.json["id"]
    tasks.run_automation.run(key)
    assert ContactNote.query.one().body == "Matched"
    later.country = "Brazil"
    db.session.commit()
    tasks.run_automation.run(key)
    tasks.run_automation.run(key)
    assert sorted(note.body for note in ContactNote.query.all()) == ["Matched","Other"]
    assert {run.contact_id for run in AutomationRun.query.all()} == {br.id, later.id}


def test_property_filters_require_valid_rules(client):

    private = Segment(name="Private", workspace_id="other")
    db.session.add(private)
    db.session.commit()
    bad_rules = [
        [], [{}], [dict(field="country",operator="equals",value="  ")],
        [dict(field="segment",operator="is in",value=str(private.id))],
        [dict(field="points",operator="contains",value="10")],
        [dict(field="country",operator="is empty",value="")]*21,
    ]
    for group in bad_rules:
        payload = flow(("properties","all",json.dumps(group)),("end",))
        assert client.post("/s/automations",json=dict(payload,enabled=True)).status_code==400
    assert not Automation.query.count()
