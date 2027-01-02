import io

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.company_sync import DOMAIN_KEY
from app.modules.contacts.models import Contact, ContactActivity, ContactPreference
from app.modules.contacts.tasks import process_import
from app.modules.segments import tasks
from app.modules.segments.models import Membership, Segment


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = create_app(TestConfig)
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    for task in (tasks.build_segment, process_import):
        monkeypatch.setattr(task, "delay", task.run)
    with app.app_context():
        db.create_all()
    return app.test_client()


def create(client, name, conditions=(), match="all"):
    response = client.post("/s/segments/new", data={
        "name": name, "match": match,
        "field": [c[0] for c in conditions],
        "operator": [c[1] for c in conditions],
        "value": [c[2] for c in conditions],
    })
    assert response.status_code == 302
    assert client.get(response.location).status_code == 200
    return int(response.location.split("/")[-1])


def upload(client, segment_id):
    body = b"first_name,email,points,country\nAmy,amy@example.org,70,Brazil\nMax,max@example.org,3,Canada\nAmy,amy@example.org,70,Brazil"
    response = client.post("/s/contacts/import", data={
        "file": (io.BytesIO(body), "customers.csv"), "segment_id": str(segment_id)
    })
    assert response.status_code == 200
    return client.post(response.json["url"], data={"field": response.json["suggestions"], "segment_id": str(segment_id)})


def test_import_preselects_manual_segment_in_both_steps(client):
    create(client, "Other list")
    target = create(client, "Target list")
    url = "/s/contacts/import"
    page = client.get(f"{url}?segment_id={target}")
    assert page.status_code == 200
    assert page.text.count(f'<option value="{target}" selected>Target list</option>') == 2
    for suffix in ("", "?segment_id=invalid", "?segment_id=999999"):
        page = client.get(url + suffix)
        assert page.status_code == 200
        assert "selected>" not in page.text.split('name="segment_id"', 1)[1].split("</select>", 1)[0]


def test_new_import_does_not_resume_previous_csv(client):
    url = "/s/contacts/import"
    old, target = create(client, "Old list"), create(client, "New list")
    draft = client.post(url, data={"file": (io.BytesIO(b"email\nold@example.org"), "old.csv"),
                                   "segment_id": str(old)}).json
    job_id = draft["url"].split("/")[-2]
    for path in (url, f"{url}?segment_id={target}", f"{url}?segment_id={old}"):
        page = client.get(path).text
        assert 'data-preview=""' in page and 'data-status=""' in page
        assert job_id not in page
    resume = f"{url}?job_id={job_id}"
    assert resume in client.get("/s/contacts?tab=imports").text
    assert f'{job_id}/preview' in client.get(resume).text
    fresh = client.post(f"{url}?segment_id={target}", data={
        "file": (io.BytesIO(b"email\nnew@example.org"), "new.csv"), "segment_id":str(target)
    }).json
    assert fresh["segment_id"] == target and fresh["url"] != draft["url"]
    assert "new@example.org" in str(fresh["samples"])
    assert client.get(draft["url"].replace("/confirm", "/preview")).json["name"] == "old.csv"


def test_manual_import_and_reuse(client):
    assert client.get("/s/segments").status_code == 200
    assert client.get("/s/segments/new").status_code == 200
    first = create(client, "November")
    second = create(client, "December")
    assert b"November" in client.get("/s/contacts/import").data
    for destination in (first, second):
        result = upload(client, destination)
        assert result.status_code == 202
        outcome = client.get(result.json["url"]).json
        assert outcome["status"] == "Completed"
        assert outcome["linked"] == 2
        assert b"amy@example.org" in client.get(f"/s/segments/{destination}").data
    with client.application.app_context():
        assert Contact.query.count() == 2
        assert Membership.query.count() == 4
    assert b"November" in client.get("/s/contacts?tab=imports").data


def test_periodic_segments_across_workspaces(client, monkeypatch):
    config = client.application.config["CELERY"]
    schedule = config["beat_schedule"]["refresh-dynamic-segments"]
    assert schedule["task"] == tasks.refresh_segments.name
    assert schedule["schedule"].minute == {0, 15, 30, 45}
    for task in (tasks.refresh_segments, tasks.build_segment):
        assert config["task_routes"][task.name]["queue"] == "segments"

    queued = []
    monkeypatch.setattr(tasks.build_segment, "delay", lambda key, rev: queued.append((key, rev)))
    with client.application.app_context():
        rules = [{"field": "country", "operator": "equals", "value": "Brazil"}]
        first = Segment(name="Local", rules=rules, revision=1)
        second = Segment(name="Other", workspace_id="other", rules=rules, revision=2)
        db.session.add_all([first, second, Segment(name="Manual"),
                            Segment(name="Busy", rules=rules, revision=1, status="Building")])
        db.session.commit()
        tasks.refresh_segments.run("default")
        assert queued == []
        tasks.refresh_segments.run()
        tasks.refresh_segments.run()
        assert queued == [(first.id, 2), (second.id, 3)]


def test_dynamic_rebuild_and_membership(client):
    source = create(client, "Customers")
    upload(client, source)
    key = create(client, "Score", [("points", "greater than", "50"), ("segment", "is in", str(source))])
    page = client.get(f"/s/segments/{key}").data
    assert b"amy@example.org" in page and b"max@example.org" not in page
    assert b"Score" not in client.get("/s/contacts/import").data
    assert client.post(f"/s/segments/{key}/members", data={"email":"max@example.org"}).status_code == 400
    with client.application.app_context():
        amy = Contact.query.filter_by(first_name="Amy").one()
        amy_id = amy.id
    client.post(f"/s/segments/{source}/members", data={"remove": amy_id})
    with client.application.app_context():
        tasks.refresh_segments.run()
    assert b"amy@example.org" not in client.get(f"/s/segments/{key}").data
    assert client.post(f"/s/segments/{source}/delete").status_code == 302
    with client.application.app_context():
        assert db.session.get(Segment, source)
        assert db.session.get(Segment, key).status == "Ready"


def test_mixed_conditions_and_revisions(client):
    with client.application.app_context():
        one = Contact(email="one@example.org", first_name="One", country="Canada")
        two = Contact(email="two@example.com", first_name="Two", country="Brazil")
        db.session.add_all([one,two])
        db.session.flush()
        db.session.add(ContactActivity(contact_id=one.id, type="page_visited", description="Visit",
                                       metadata_json={"url":"https://example.org/start"}))
        db.session.commit()
    key = create(client, "Active", [("visit","contains","start"), ("country","equals","brazil")], "any")
    path = f"/s/segments/{key}"
    assert b"one@example.org" in client.get(path).data and b"two@example.com" in client.get(path).data
    client.post(path + "/edit", data={"name":"Active","field":"email_domain","operator":"equals","value":"example.org"})
    with client.application.app_context():
        tasks.build_segment.run(key, 1)
        segment = db.session.get(Segment, key)
        assert segment.revision == 2 and segment.status == "Ready"
    assert b"two@example.com" not in client.get(path).data
    assert b"one@example.org" in client.get(path).data
    assert client.get("/s/segments").status_code == 200
    assert client.get(path + "/edit").status_code == 200
    client.post(path + "/delete")
    with client.application.app_context():
        assert Contact.query.count() == 2
        assert not Membership.query.count()

def test_delete_from_segment_directory(client):
    manual = create(client, "People")
    client.post("/s/contacts/new", data={"email": "member@example.org", "country": "Brazil"})
    client.post(f"/s/segments/{manual}/members", data={"email": "member@example.org"})
    dynamic = create(client, "Brazil", [("country", "equals", "Brazil")])
    page = client.get("/s/segments?tab=all&q=").text
    for key in (manual, dynamic):
        action = f"/s/segments/{key}/delete"
        assert f'action="{action}"' in page
        assert client.post(action).status_code == 302
        with client.application.app_context():
            assert db.session.get(Segment, key) is None
            assert Membership.query.filter_by(segment_id=key).count() == 0
            assert Contact.query.one().deleted_at is None


@pytest.mark.parametrize("mode,value,sizes", [("parts", 3, [4, 3, 3]), ("size", 4, [4, 4, 2])])
def test_split_list(client, mode, value, sizes):
    key = create(client, "Audience")
    with client.application.app_context():
        for i in range(10):
            person = Contact(email=f"member{i}@example.org")
            db.session.add(person)
            db.session.flush()
            db.session.add(Membership(segment_id=key, contact_id=person.id))
        db.session.commit()

    path = "/s/settings/tools"
    data = dict(source=key, mode=mode, value=value)
    assert "Audience (10)" in client.get(path).text
    page = client.post(path, data=data, follow_redirects=True)
    assert "Divisão concluída" in page.text
    assert "já existe" in client.post(path, data=data, follow_redirects=True).text.lower()
    with client.application.app_context():
        def members(segment_id):
            return {m.contact_id for m in Membership.query.filter_by(segment_id=segment_id)}

        outputs = Segment.query.filter(Segment.id != key).order_by(Segment.name).all()
        assert [item.name for item in outputs] == [f"Audience - {i}" for i in range(1, 4)]
        assert [len(members(item.id)) for item in outputs] == sizes
        assert set().union(*(members(item.id) for item in outputs)) == members(key)
        assert Contact.query.count() == 10


def test_split_large_list_queued(client, monkeypatch):
    key = create(client, "Bulk")
    with client.application.app_context():
        people = [dict(id=str(i), email=f"c{i}@example.org") for i in range(10001)]
        db.session.execute(db.insert(Contact), people)
        db.session.execute(db.insert(Membership), [
            dict(segment_id=key, contact_id=p["id"]) for p in people
        ])
        db.session.commit()
    queued = []
    monkeypatch.setattr(tasks.split_segment, "delay", queued.append)
    response = client.post("/s/settings/tools", data=dict(source=key, mode="parts", value=2))
    assert "Divisão em andamento" in client.get(response.location).text
    with client.application.app_context():
        tasks.split_segment.run(queued[0])
        tasks.split_segment.run(queued[0])
        assert Segment.query.count() == 3
        assert Membership.query.count() == 20002
    assert "Divisão concluída" in client.get(response.location).text


def test_segment_email_breakdown(client):
    key = create(client, "Customers")
    create(client, "Empty")
    with client.application.app_context():
        for i, status in enumerate(["valid", "Valid", "not valid", "unknown", "Bounced"]):
            subscription = ["Subscribed", "Unsubscribed", "Subscribed", "Manually Unsubscribed", "Blocked"][i]
            contact = Contact(email=f"person{i}@example.org", email_status=status, subscription_status=subscription)
            if status == "Bounced":
                contact.deleted_at = tasks.utcnow()
            db.session.add(contact)
            db.session.flush()
            db.session.add(Membership(segment_id=key, contact_id=contact.id))
        db.session.commit()
    page = client.get("/s/segments?tab=manual").text
    assert page.count('class="email-bar"') == 2
    assert "50.0% subscribed" in page
    assert "Subscribed · 2 (50.0%)" in page
    assert "Unsubscribed · 1 (25.0%)" in page
    assert "Manually Unsubscribed · 1 (25.0%)" in page
    assert 'data-status="Blocked"' not in page
    assert "50.0% valid" in page
    assert "Valid · 2 (50.0%)" in page
    assert "Invalid · 1 (25.0%)" in page
    assert "Unknown · 1 (25.0%)" in page
    assert 'data-status="Bounced"' not in page


def test_add_new_member_by_email(client):
    key = create(client, "Readers")
    path = f"/s/segments/{key}/members"
    assert client.post(path, data={"email": "bad-email"}).status_code == 302
    for email in (" Reader@example.org ", "reader@example.org"):
        response = client.post(path, data={"email": email}, follow_redirects=True)
        assert "reader@example.org" in response.text
    with client.application.app_context():
        contact = Contact.query.one()
        assert Membership.query.one().contact_id == contact.id
        assert Membership.query.one().segment_id == key
        contact.deleted_at = tasks.utcnow()
        db.session.commit()
    other = create(client, "Other")
    response = client.post(f"/s/segments/{other}/members", data={"email":"reader@example.org"}, follow_redirects=True)
    assert "Restore it before adding" in response.text
    with client.application.app_context():
        assert Contact.query.one().deleted_at
        assert Membership.query.count() == 1


def test_empty_manual_list_accepts_an_existing_email_without_new_contacts(client):
    key = create(client, "People")
    client.post("/s/contacts/new", data={"email": "test@example.org", "first_name": "Test"})
    path = f"/s/segments/{key}/members"
    for _ in range(2):
        client.post(path, data={"email": "test@example.org"})
    with client.application.app_context():
        person = Contact.query.one()
        assert Membership.query.count() == 1
        profile = "/s/contacts/" + person.id
    assert f'/s/segments/{key}"'.encode() in client.get(profile).data


def test_add_contact_to_lists_from_profile(client):
    keys = [create(client, name) for name in ("Readers", "Leads")]
    with client.application.app_context():
        person = Contact(email="reader@example.org", subscription_status="Unsubscribed")
        db.session.add(person)
        db.session.commit()
        path = "/s/contacts/" + person.id
    page = client.get(path).text
    assert 'id="contact-segments"' in page and 'Browse segments' not in page
    assert page.count('name="segment_ids"') == 2
    assert client.post(path + "/segments", data={"segment_ids": [keys[0], 999999]}).status_code == 400
    for _ in range(2):
        page = client.post(path + "/segments", data={"segment_ids": keys}, follow_redirects=True).text
        assert page.count('type="checkbox" checked disabled') == 2
    with client.application.app_context():
        assert Membership.query.count() == 2
        assert Contact.query.one().subscription_status == "Unsubscribed"


def test_contact_lists_column(client):
    manual = create(client, "Audience")
    client.post("/s/contacts/new", data={"email": "member@example.org", "country": "Brazil"})
    client.post("/s/contacts/new", data={"email": "outside@example.org"})
    client.post(f"/s/segments/{manual}/members", data={"email": "member@example.org"})
    dynamic = create(client, "Brazil", [("country", "equals", "Brazil")])
    for headers in ({}, {"HX-Request": "true"}):
        page = client.get("/s/contacts", headers=headers).text
        assert 'scope="col">Lists</th>' in page
        assert f'href="/s/segments/{manual}" title="Audience"' in page
        assert f'href="/s/segments/{dynamic}" title="Brazil"' in page
        assert page.count('class="contact-lists"') == 2
        assert page.count('Show more lists for') == 1
    assert 'class="contact-lists"' not in client.get(f"/s/segments/{manual}").text


def test_company_properties_and_contact_updates(client):
    with client.application.app_context():
        for first, site in [("Pat", "https://www.acme.org"), ("Chris", None)]:
            db.session.add(Contact(first_name=first, company_name="Acme", website=site, email=first.lower()+"@example.org"))
        db.session.commit()
    key = create(client, "Business domain", [("company_domain", "equals", "acme.org")])
    with client.application.app_context():
        assert Membership.query.filter_by(segment_id=key).count() == 2
    client.post("/s/contacts/new", data={"email":"lee@example.org","first_name":"Lee","company_name":"Acme"})
    with client.application.app_context():
        assert Membership.query.filter_by(segment_id=key).count() == 2
        tasks.refresh_segments.run()
        assert Membership.query.filter_by(segment_id=key).count() == 3


def test_empty_dynamic_and_unknown_fields_rejected(client):
    response = client.post("/s/segments/new", data={"name": "Missing", "mode": "dynamic"})
    assert response.status_code == 200
    response = client.post("/s/segments/new", data={
        "name":"Invalid","field":"unknown","operator":"equals","value":"a"
    })
    assert response.status_code == 200
    with client.application.app_context():
        assert Segment.query.count() == 0

@pytest.mark.parametrize("choice, subscription, delivery", [
    ("subscribed", "Subscribed", "Unverified"),
    ("unsubscribed", "Unsubscribed", "Unverified"),
    ("blocked", "Blocked", "Unverified"),
    ("bounced", "Unknown", "Bounced"),
    ("keep", "Unknown", "Unverified"),
])
def test_import_contact_type_and_inline_list(client, choice, subscription, delivery):
    content = b"first_name,email\nAmy,amy@example.org\nNew,new@example.org\nAmy,amy@example.org\n"
    with client.application.app_context():
        db.session.add(Contact(first_name="Amy", email="amy@example.org", subscription_status="Unsubscribed"))
        db.session.commit()
    response = client.post("/s/contacts/import", data={
        "file": (io.BytesIO(content), "audience.csv"), "segment_id": "new",
        "new_segment": "Imported leads", "contact_type": choice,
    })
    assert response.status_code == 200
    assert response.json["options"]["contact_type"] == choice
    with client.application.app_context():
        assert Segment.query.count() == 0
    confirmed = client.post(response.json["url"], data={"field": response.json["suggestions"]})
    assert confirmed.status_code == 202
    outcome = client.get(confirmed.json["url"]).json
    assert outcome["status"] == "Completed"
    assert outcome["linked"] == 2
    assert outcome["contact_type"] == choice
    assert outcome["updated"] == int(choice=="bounced")
    with client.application.app_context():
        assert Segment.query.one().name == "Imported leads"
        assert Membership.query.count() == 2
        new = Contact.query.filter_by(first_name="New").one()
        assert new.subscription_status == subscription
        assert new.email_status == delivery
        amy = Contact.query.filter_by(first_name="Amy").one()
        assert amy.subscription_status == "Unsubscribed"
        assert amy.email_status == delivery


def test_mapping_can_change_status_and_reuse_a_file_for_bounces(client):
    def start(choice):
        return client.post("/s/contacts/import", data={
            "file": (io.BytesIO(b"email\nnew@example.com\n"), "list.csv"), "contact_type": choice
        })
    info = start("keep").json
    assert client.post(info["url"], data={"field":"email","contact_type":"unknown-key"}).status_code == 400
    assert client.post(info["url"], data={"field":"email","contact_type":"subscribed"}).status_code == 202
    response = start("bounced")
    assert response.status_code == 200
    confirmed = client.post(response.json["url"], data={"field":"email","contact_type":"bounced"})
    status = client.get(confirmed.json["url"]).json
    assert status["updated"] == 1 and status["added"] == 0
    with client.application.app_context():
        existing = Contact.query.one()
        assert existing.email_status == "Bounced"
        assert existing.subscription_status == "Subscribed"
    assert start("keep").status_code == 409


def test_segment_contact_directory(client):
    key = create(client, "Members")
    upload(client, key)
    path = f"/s/segments/{key}"
    with client.application.app_context():
        outsider = Contact(first_name="Separate", email="separate@example.com", country="Italy")
        db.session.add(outsider)
        db.session.commit()
        outside_id = outsider.id
        member_id = Membership.query.filter_by(segment_id=key).first().contact_id
    page = client.get(path + "?sort=email&direction=asc&per_page=1").text
    assert "Email status" in page and "contacts-directory" in page
    assert f'{path}/suggestions' in page and f'{path}?' in page and 'page=2' in page
    assert "Remove from segment" in page and "Move to trash" not in page
    assert "separate@example.com" not in page
    assert client.get(path + "/suggestions?field=country").json == ["Brazil", "Canada"]
    assert "separate@example.com" not in client.get(path + "?q=Separate").text
    second = client.get(path + "?per_page=1&page=2&sort=email&direction=asc").text
    assert "Page 2 of 2" in second
    client.post("/s/contacts/bulk", data={"action":"favorite","segment_id":key,
                                            "contact_ids":[member_id, outside_id]})
    with client.application.app_context():
        assert db.session.get(Contact, member_id).favorite
        assert not db.session.get(Contact, outside_id).favorite
    client.post(path + "/members", data={"action":"remove","contact_ids":[member_id]})
    with client.application.app_context():
        assert Membership.query.filter_by(segment_id=key).count() == 1
        assert db.session.get(Contact, member_id).deleted_at is None


def test_non_free_email_uses_current_workspace_providers(client):
    with client.application.app_context():
        db.session.add_all(Contact(email=email) for email in (
            "a@GMAIL.COM", "b@mx.gmail.com", "c@notgmail.com", "d@empresa.com.br", "invalid"
        ))
        db.session.commit()
    key = create(client, "Business", [("non_free_email", "is true", "")])
    free = create(client, "Free", [("non_free_email", "is false", "")])

    def emails(segment_id):
        return {email for email, in db.session.query(Contact.email).join(
            Membership, Membership.contact_id == Contact.id
        ).filter(Membership.segment_id == segment_id)}

    with client.application.app_context():
        assert emails(key) == {"c@notgmail.com", "d@empresa.com.br"}
        assert emails(free) == {"a@GMAIL.COM", "b@mx.gmail.com"}
        db.session.add(ContactPreference(workspace_id="default", preferences={DOMAIN_KEY: ["empresa.com.br"]}))
        db.session.commit()
        tasks.refresh_segments.run()
        assert emails(free) == {"d@empresa.com.br"}
        assert emails(key) == {"a@GMAIL.COM", "b@mx.gmail.com", "c@notgmail.com"}


def test_role_based_email_filters_scan_and_aliases(client, monkeypatch):
    from app.modules.contacts.role_emails import scan_role_emails, job_id
    from app.modules.contacts.models import BackgroundJob, utcnow
    monkeypatch.setattr(scan_role_emails, "delay", scan_role_emails.run)
    with client.application.app_context():
        db.session.add_all([Contact(email="Sales+br@example.org"), Contact(email="financeiro@empresa.com.br"),
                            Contact(email="ana.sales@example.org"), Contact(email="outside@example.org"),
                            Contact(email="sales@other.org", workspace_id="other"), Contact(email=None),
                            Contact(email="invalid"), Contact(email="info@example.org",deleted_at=utcnow())])
        db.session.commit()
    url = "/s/settings/background-jobs/role-based-emails"
    assert "Role-Based Emails" in client.get("/s/settings/background-jobs").text
    assert "Role-Based Emails" in client.get("/s/segments/new").text
    assert client.post(url).status_code == 303
    assert "Completed" in client.get(url).text
    yes = create(client,"Generic",[("role_based_email","is true","")])
    no = create(client,"Other",[("role_based_email","is false","")])
    with client.application.app_context():
        job = db.session.get(BackgroundJob,job_id("default"))
        assert job.metadata_json["total"] == 4 and job.metadata_json["matched"] == 2
        assert Membership.query.filter_by(segment_id=yes).count() == 2
        assert Membership.query.filter_by(segment_id=no).count() == 2
    page = client.get("/s/contacts?role_based_email=Yes").text
    assert "Sales+br@example.org" in page and "Role-based</span>" in page
    assert "ana.sales@example.org" not in page and "sales@other.org" not in page
    page = client.get("/s/contacts?role_based_email=No").text
    assert "ana.sales@example.org" in page and "financeiro@empresa.com.br" not in page
    assert client.post(url,data={"aliases":"outside; help"}).status_code == 303
    with client.application.app_context():
        tasks.refresh_segments.run()
        assert Membership.query.filter_by(segment_id=yes).one().contact_id == Contact.query.filter_by(email="outside@example.org").one().id
        assert db.session.get(BackgroundJob,job_id("other")).metadata_json["matched"] == 1


def test_paste_role_emails_and_ignored_domains(client, monkeypatch):
    from app.modules.contacts.role_emails import scan_role_emails
    monkeypatch.setattr(scan_role_emails, "delay", scan_role_emails.run)
    url = "/s/settings/background-jobs"
    assert 'textarea id="role-addresses"' in client.get(url).text
    with client.application.app_context():
        db.session.add_all(Contact(email=email) for email in (
            "desk@example.org", "desk@another.org", "team+br@another.org"))
        db.session.commit()
    payload = "DESK@example.org; team@, team\ndesk@example.org"
    assert client.post(url+"/role-based-emails", data={"aliases":payload}).status_code == 303
    result = client.get("/s/contacts?role_based_email=Yes").text
    assert "desk@example.org" in result and "team+br@another.org" in result
    assert "desk@another.org" not in result
    invalid = client.post(url+"/role-based-emails",data={"aliases":"oops@@example.org"})
    assert invalid.status_code == 400 and "oops@@example.org" in invalid.text
    assert client.post(url+"/ignored-domains", data={"domains":"alice@example.org\nbob@example.org, Gmail.com"}).status_code == 303
    with client.application.app_context():
        assert ContactPreference.query.one().preferences[DOMAIN_KEY] == ["example.org","gmail.com"]

def test_merge_manual_lists(client):
    ids = [create(client, n) for n in ("East", "West", "North")]
    with client.application.app_context():
        people = [Contact(email=f"merge{i}@example.org") for i in range(3)]
        db.session.add_all(people)
        db.session.flush()
        for n, key in enumerate(ids):
            for person in people[:n+1]:
                db.session.add(Membership(segment_id=key, contact_id=person.id))
        db.session.commit()
    for bad in ([ids[0]], [ids[0], ids[0]], [*ids, 99999]):
        client.post("/s/segments/merge", data={"segment_id": bad, "name": "Merged"})
    client.post("/s/segments/merge", data={"segment_id": ids[:2], "name": "North"})
    with client.application.app_context():
        assert Segment.query.count() == 3
        assert Membership.query.count() == 6
    response = client.post("/s/segments/merge", data={"segment_id": ids, "name": "Merged"}, follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        target = Segment.query.one()
        assert target.name == "Merged" and not target.dynamic
        assert Membership.query.filter_by(segment_id=target.id).count() == Contact.query.count() == 3

def test_merge_progress(client):
    ids = [create(client, n) for n in ("First", "Second", "Third")]
    def submit():
        return client.post("/s/segments/merge", data={"segment_id": ids, "name": "Result"},
                           headers={"Accept": "application/x-ndjson"}, buffered=False)
    import json
    response = submit()
    for line in response.response:
        if json.loads(line)["progress"] == 95:
            break
    response.close()
    with client.application.app_context():
        assert {s.name for s in Segment.query} == {"First", "Second", "Third"}
    steps = [json.loads(line) for line in submit().response]
    assert [step["progress"] for step in steps] == [0, 10, 20, 65, 75, 85, 95, 100]
    with client.application.app_context():
        assert Segment.query.one().name == "Result"
    assert json.loads(list(submit().response)[-1])["error"]
