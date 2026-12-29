from datetime import timedelta
import json
import pytest
from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact
from app.modules.drip.models import Sequence, Enrollment, SendingAccount
from app.modules.emails.models import CampaignDelivery, EmailDraft
from app.modules.segments.models import Membership, Segment
from app.queue_data import now, QueueEvent


@pytest.fixture
def client(monkeypatch):
    app = create_app(TestConfig)
    from app.modules.emails.delivery import dispatch_scheduled
    monkeypatch.setattr(dispatch_scheduled, "delay", lambda: None)
    with app.app_context():
        db.create_all()
        for workspace in ["default","other"]:
            person = Contact(workspace_id=workspace,email=workspace+"@example.org",first_name="Alex")
            draft = EmailDraft(workspace_id=workspace, internal_name="Campaign "+workspace,
                              subject="Hello",design={},is_campaign=True,from_address=workspace+"@sender.org")
            segment = Segment(workspace_id=workspace,name=workspace)
            account = SendingAccount(address=draft.from_address, sender="Team",daily_limit=10)
            db.session.add_all([person,draft,segment,account])
            db.session.flush()
            seq = Sequence(name="Sequence "+workspace,account_id=account.id,list_id=segment.id,
                           status="Active",steps=[{"day":1,"subject":"First","body":"Hello"}])
            db.session.add(seq)
            db.session.flush()
            db.session.add_all([Membership(segment_id=segment.id,contact_id=person.id),
                CampaignDelivery(campaign_id=draft.id, contact_id=person.id,address=person.email,
                    revision=1,status="Queued",batch=workspace,segment_id=segment.id),
                Enrollment(sequence_id=seq.id,contact_id=person.id,address=person.email,due=now().date())])
        db.session.commit()
        yield app.test_client()


def test_live_status(client):
    assert client.get("/s/status").status_code==200
    rows=client.get("/s/status/rows?q=alex").json
    assert rows["total"]==2
    assert client.get("/s/status/rows?q=other").json["total"]==0
    assert client.get("/s/status/rows?kind=drip&step=1").json["rows"][0]["subject"]=="First"
    assert "other@example.org" not in client.get("/s/status/export").text
    page=client.get("/s/status/stream?period=today")
    assert page.mimetype=="text/event-stream"
    data=json.loads(page.text.split("data: ")[1].splitlines()[0])
    assert len(data["chart"])==24 and len(data["campaigns"])==2


def test_queue_controls(client):
    for action in ("pause","resume","schedule","now","cancel"):
        path="/s/status/actions/"+action
        args={"all":"yes","when":(now()+timedelta(days=2)).isoformat()}
        assert client.post(path,data=args).json["count"]==2
        result=client.post(path,data=dict(args,confirm="yes",expected=2))
        assert result.json["affected"]==2
    assert client.get("/s/status/rows?state=Cancelled").json["total"]==2
    assert db.session.query(QueueEvent).count()==10
    assert client.post("/s/status/actions/now",data={"all":"yes"}).json["count"]==0
    assert CampaignDelivery.query.filter_by(batch="other").one().status=="Queued"


def test_queue_filter_and_claim_safety(client, monkeypatch):
    from app.modules.emails.delivery import deliver_list
    # No provider call is permitted during status control tests.
    from app.modules.emails import delivery
    calls = []
    monkeypatch.setattr(delivery, "deliver_via", lambda *args: calls.append(True))
    row = client.get("/s/status/rows?kind=campaign").json["rows"][0]
    key = row["key"]
    action_url = "/s/status/actions/"
    payload = dict(ids=key,confirm="yes",expected=1)
    assert client.post(action_url+"schedule",data=dict(payload,when=(now()-timedelta(days=1)).isoformat())).status_code==400
    assert client.post(action_url+"pause",data=dict(payload,expected=9)).status_code==409
    assert client.post(action_url+"schedule",data=dict(payload,when=(now()+timedelta(days=1)).isoformat())).json["affected"]==1
    with client.application.app_context():
        deliver_list.run("default")
    assert client.get("/s/status/rows?state=Scheduled&kind=campaign").json["total"]==1
    assert client.post(action_url+"cancel",data=payload).json["affected"]==1
    with client.application.app_context():
        deliver_list.run("default")
    assert not calls
    assert client.get("/s/status/rows?state=Cancelled").json["total"]==1
    assert client.get("/s/status/detail", query_string={"key":key}).status_code==200
    assert client.get("/s/status/detail", query_string={"key":key,"preview":1}).status_code==200
    assert len(client.get("/s/status/logs?level=ADMIN").json)==2


def test_worker_cannot_reclaim_cancelled_or_ineligible(client, monkeypatch):
    from app.modules.emails import delivery
    calls = []
    monkeypatch.setattr(delivery,"deliver_via",lambda *args: calls.append(True))
    with client.application.app_context():
        contact = Contact.query.filter_by(workspace_id="default").one()
        contact.subscription_status="Unsubscribed"
        db.session.commit()
        delivery.deliver_list.run("default")
        db.session.expire_all()
        assert CampaignDelivery.query.filter_by(batch="default").one().status=="Failed"
    assert calls==[]
    assert not client.post("/s/status/actions/pause",data={"all":"yes","kind":"campaign"}).json["count"]


def test_drip_schedule_queue(client):
    step = client.get("/s/status/rows?kind=drip").json["rows"][0]
    key, other = step["campaign"], Sequence.query.filter(Sequence.id!=step["campaign"]).one().id
    path = "/s/drip-campaign/queue"
    assert path in client.get("/s/drip-campaign").text
    page = client.get(path+"?sequence="+str(key))
    assert page.status_code==200 and 'Drip sending queue' in page.text
    assert client.get(path+"?sequence="+str(other)).status_code==404
    assert client.get(path+"?sequence=no").status_code==404
    filters=dict(kind="drip",queue="drip",state="Open",group=f"drip:{key}")
    result=client.get("/s/status/rows",query_string=filters).json
    assert result["total"]==1 and result["rows"][0]["step"]==1
    assert sum(result["counts"].values())==1
    planned = (now()+timedelta(days=3)).replace(second=0,microsecond=0)
    change = dict(filters,all="yes",when=planned.isoformat(),confirm="yes",expected=1)
    assert client.post("/s/status/actions/schedule",data=change).json["affected"]==1
    page=client.get("/s/status/rows",query_string=filters).json
    assert page["counts"]=={"Scheduled":1}
    assert page["rows"][0]["scheduled"].startswith(planned.isoformat()[:16])
    assert client.get("/s/drip-campaign").status_code==200
    assert client.post("/s/status/actions/pause",data=change).json["affected"]==1
    assert client.get("/s/status/rows",query_string=filters).json["counts"]=={"Paused":1}
    assert client.post("/s/status/actions/cancel",data=change).json["affected"]==1
    assert not client.get("/s/status/rows",query_string=filters).json["rows"]
    assert client.get("/s/status/rows?kind=campaign").json["total"]==1
