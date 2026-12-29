import copy
import pytest
from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, ContactActivity
from app.saturation import (Event, Policy, Profile, SaturationService, feedback, timeline, now,
                            DAY, HOUR, DEFAULTS, weight, import_history)


@pytest.fixture
def studio():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        db.session.add_all([Contact(email=f"p{i}@samplecorp.com",first_name=f"Person {i}") for i in range(5)])
        db.session.add(Contact(email="private@gmail.com",workspace_id="second"))
        db.session.commit()
        yield app.test_client(), Contact.query.filter_by(workspace_id="default").order_by(Contact.email).all()


def test_scoring(studio):
    client,people = studio
    svc = SaturationService("default")
    at = now()
    entries = [Event(kind="marketing",seller=x,state="sent",stamp=at) for x in ("a","b","b")]
    result,sends,streak,parts = timeline(entries,at,DEFAULTS,svc.zone)
    assert result==100 and len(sends)==3 and streak==3
    assert len(parts[0]["points"])==1
    assert weight(4,DEFAULTS["weights"])==pytest.approx(.725)
    assert weight(30,DEFAULTS["weights"])==0
    entries.append(Event(kind="meeting",state="response",stamp=at))
    assert timeline(entries,at,DEFAULTS,svc.zone)[2]==0
    assert timeline(entries,at+31*DAY,DEFAULTS,svc.zone)[0]==0


def test_reservation(studio):
    client,people = studio
    a,b,c,d,e=people
    svc = SaturationService("default")
    decision=svc.reserve(a,"campaign:one")
    assert decision.allowed
    db.session.commit()
    assert not svc.reserve(a,"campaign:two").allowed
    svc.complete(decision.token, True)
    db.session.commit()
    assert not svc.reserve(a,"campaign:one").allowed
    svc.config={**DEFAULTS,"mode":"smart"}
    check = svc.reserve(a,"other")
    assert not check.allowed and check.due>now()+47*HOUR
    for contact in (b,c):
        d1=svc.reserve(contact,"company:"+contact.id)
        assert d1.allowed
        svc.complete(d1.token,True)
    assert not svc.reserve(d,"company:4").allowed
    db.session.rollback()


def test_unsubscribe(studio):
    client,people=studio
    person=people[0]
    feedback(person.id,"unsubscribe")
    db.session.commit()
    for mode in ("monitor","prevent","smart"):
        svc=SaturationService("default")
        svc.config={**DEFAULTS,"mode":mode}
        assert svc.reserve(person,mode).hard
    assert client.get("/s/saturation/data/person/"+person.id).json["blocked"]
    assert client.get("/s/saturation/data/contacts?q=private").json["total"]==0
    assert client.post("/s/saturation/manage",json=dict(action="stop",ids=["missing"])).status_code==404


def test_controls_and_pages(studio):
    client,people=studio
    for tab in ("overview","contacts","companies","waiting","conflicts","history","rules"):
        assert client.get("/s/saturation/"+tab).status_code==200
    config = copy.deepcopy(DEFAULTS)
    config["mode"]="smart"
    assert client.post("/s/saturation/policy",json=config).status_code==200
    config["limits"]["day"]=0
    assert client.post("/s/saturation/policy",json=config).status_code==400
    person=people[0]
    for action in ("whatsapp","reply","meeting","conversion"):
        assert client.post("/s/saturation/manage",json=dict(action=action,ids=[person.id],nonce=action)).status_code==200
    for view in ("contacts","companies","waiting","conflicts","history","overview","person/"+person.id):
        assert client.get("/s/saturation/data/"+view).status_code==200
    assert client.get("/s/saturation/data/contacts").json["total"]==5
    assert client.get("/s/saturation/data/overview").json["stats"]["total"]==5


def test_legacy(studio):
    client,people=studio
    db.session.add(ContactActivity(contact_id=people[0].id, type="email_sent",source="Campaigns",
        description="Legacy message",created_at=now()-DAY))
    db.session.commit()
    assert import_history("default",now())==1
    assert import_history("default",now())==0
    assert Event.query.count()==1


def test_public_domain_and_strictest_rule(studio):
    client,people=studio
    svc = SaturationService("default")
    contact=people[0]
    contact.email="test@gmail.com"
    assert not svc.context(contact)["company"]
    ctx=svc.context(contact,campaign="campaign:5")
    svc.config={**DEFAULTS,"rules":[dict(field="campaign",value="campaign:5",limits=dict(day=3,interval=76))]}
    assert svc.limits(ctx)["day"]==1
    assert svc.limits(ctx)["interval"]==76


def test_rules_filters_and_queue(studio):
    from app.modules.drip.models import Enrollment, Sequence, SendingAccount
    from app.modules.emails.models import EmailDraft, CampaignDelivery
    from app.modules.segments.models import Membership, Segment
    from app.saturation_views import summary
    client,people=studio
    person=people[0]
    segment=Segment(name="Testing")
    draft=EmailDraft(internal_name="One",subject="Check",design={},is_campaign=True,from_address="seller@example.org")
    account=SendingAccount(address="second@example.org",sender="Sender",daily_limit=10)
    db.session.add_all([segment,draft,account])
    db.session.flush()
    seq=Sequence(account_id=account.id,list_id=segment.id,name="Two",status="Active",
                 steps=[dict(day=1,subject="Hi",body="Test")])
    db.session.add(seq)
    db.session.flush()
    db.session.add_all([Membership(segment_id=segment.id,contact_id=person.id),
        CampaignDelivery(campaign_id=draft.id,contact_id=person.id,address=person.email,segment_id=segment.id,
                         revision=1,batch="demo",status="Queued",scheduled_at=now()),
        Enrollment(sequence_id=seq.id,contact_id=person.id,address=person.email,due=now().date())])
    db.session.commit()
    feedback(person.id,"marketing",campaign="campaign:1")
    db.session.commit()
    snapshot=summary(SaturationService("default"),{},force=True)
    assert snapshot["stats"]["total"]==5
    assert client.get("/s/saturation/data/contacts?sort=score&level=0").json["rows"][0]["id"]==person.id
    assert client.get("/s/saturation/data/overview?segment="+str(segment.id)).json["stats"]["total"]==1
    assert client.get("/s/saturation/export").data.startswith(b"\xef\xbb\xbf")
    data=client.get("/s/saturation/data/conflicts").json
    assert len(data["rows"])==2
    assert client.post("/s/saturation/manage",json=dict(action="resolve",ids=[person.id])).status_code==200
    assert Enrollment.query.one().scheduled_at or CampaignDelivery.query.one().scheduled_at.replace(tzinfo=now().tzinfo)>now()+DAY
    row=data["rows"][0]
    assert client.post("/s/saturation/manage",json=dict(action="pause",key=row["key"],ids=[person.id])).status_code==200
    assert client.get("/s/saturation/data/waiting").json["total"]>=1
    assert client.post("/s/saturation/manage",json=dict(action="cancel",key=row["key"],ids=[person.id])).status_code==200
    assert client.get("/s/saturation/data/person/"+person.id).status_code==200


def test_mandatory_manual_pause(studio):
    client,people=studio
    contact=people[0]
    r=client.post("/s/saturation/manage",json=dict(ids=[contact.id],action="hold",value=(now()+DAY).isoformat()))
    assert r.status_code==200
    assert not SaturationService("default").reserve(contact,"manual").allowed
    assert client.get("/s/saturation/data/overview").status_code==200
