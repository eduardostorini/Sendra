import hashlib
import io
import pytest
from app import create_app
from app.config import TestConfig
from app.extensions import db

@pytest.fixture()
def client():
    app=create_app(TestConfig)
    from werkzeug.security import generate_password_hash
    app.config["REGISTRATION_CODE_HASH"] = generate_password_hash("test-registration")
    with app.app_context(): db.create_all()
    with app.test_client() as client: yield client

@pytest.mark.parametrize("domain, website, expected", [
    ("acme.org", "https://other.org", "acme.org"),
    (None, "https://www.Acme.org/about", "acme.org"),
    ("", "acme.com.br/products", "acme.com.br"),
    (None, None, ""),
    (None, "person@example.com", ""),
])
def test_company_domain(domain, website, expected):
    from app.modules.contacts.models import Contact
    contact = Contact(email="person@example.com", company_domain=domain, website=website)
    assert contact.business_domain == expected


def test_health(client):
    response=client.get('/health'); assert response.status_code==200; assert response.json['status']=='ok'


def test_workspace_switch_is_per_session_and_scopes_contacts(client):
    from app.modules.contacts.models import Contact
    url = "/s/settings/workspaces"
    switch = url + "/switch"
    key = client.post(url, data={"name":"Sales"}, headers={"Accept":"application/json"}).json["id"]
    assert key in client.get(url).text
    client.post("/s/contacts/new", data={"first_name":"TeamOne","email":"team@example.org"})
    with client.application.app_context():
        original = Contact.query.one().id
    result = client.post(switch, data={"workspace_id":key, "section":"workspaces"}, follow_redirects=True)
    assert result.status_code == 200 and b"<b>Sales</b>" in result.data
    assert b"TeamOne" not in client.get("/s/contacts").data
    assert client.get("/s/contacts/" + original).status_code == 404
    client.post("/s/contacts/new", data={"first_name":"TeamTwo","email":"team@example.org"})
    assert b"TeamTwo" in client.get("/s/contacts").data
    client.post(switch, data={"workspace_id":"missing"})
    assert b"<b>Sales</b>" in client.get(url).data
    other = client.application.test_client()
    assert b"TeamOne" in other.get("/s/contacts").data
    client.post(switch, data={"workspace_id":"default"})
    page = client.get("/s/contacts").data
    assert b"TeamOne" in page and b"TeamTwo" not in page


def test_dashboard_top_job_titles_and_industries(client):
    from app.modules.contacts.models import Contact, utcnow

    with client.application.app_context():
        db.session.add_all([
            Contact(email="a@example.org", job_title=" CEO ", industry="Retail"),
            Contact(email="b@example.org", job_title="ceo", industry=" retail "),
            Contact(email="c@example.org", job_title="Director", industry="  "),
            Contact(email="d@example.org", job_title="  ", industry="Finance"),
            Contact(email="e@example.org", job_title="CEO", industry="Retail", deleted_at=utcnow()),
            Contact(email="f@example.org", job_title="CEO", industry="Retail", workspace_id="other"),
        ])
        db.session.commit()
    page = client.get("/s/dashboard").text
    assert page.index("Top email domains") < page.index("Top job titles") < page.index("Top industries")
    for heading, first, second in [("Top job titles", "CEO", "Director"), ("Top industries", "Retail", "Finance")]:
        card = page.split(heading)[1].split("</section>")[0]
        assert card.index(first) < card.index(second)
        assert card.count('class="domain"') == 2
        assert "<b>2</b>" in card and "<b>1</b>" in card


def test_notification_feed_and_links_are_workspace_scoped(client):
    from app.modules.contacts.models import BackgroundJob, ContactImport, Workspace
    from app.modules.forms.models import FormSubmission, PublishedForm

    assert client.get("/s/notifications").json["items"] == []
    assert 'popovertarget="notifications"' in client.get("/s/dashboard").text
    with client.application.app_context():
        db.session.add(Workspace(id="other", name="Another"))
        db.session.add(ContactImport(file_name="demo.csv", file_hash="demo", status="Completed",
                                     settings={"linked": 8}))
        db.session.add(ContactImport(file_name="private.csv", file_hash="private", status="Failed",
                                     workspace_id="other"))
        db.session.add(BackgroundJob(type="Company name sync", status="Completed", metadata_json={"updated": 0}))
        form = PublishedForm(definition={"name":"Newsletter"})
        db.session.add(form)
        db.session.flush()
        db.session.add(FormSubmission(id="example", form_id=form.id, answers={"secret":"private answer"}))
        db.session.commit()
    response = client.get("/s/notifications")
    assert response.cache_control.no_store and "private" not in response.text
    submission, upload = response.json["items"]
    assert submission["detail"] == "Newsletter" and submission["url"].endswith("/responses")
    assert "demo.csv" in upload["title"] and "8 linked" in upload["detail"]
    assert client.get(upload["url"]).status_code == 200
    client.post("/s/settings/workspaces/switch", data={"workspace_id":"other"})
    other = client.get("/s/notifications").json
    assert other["workspace"] == "other" and len(other["items"]) == 1
    assert other["items"][0]["failed"] and "private.csv" in other["items"][0]["title"]


def test_dashboard_contact_field_summary(client):
    from app.modules.contacts.models import Contact, utcnow
    from app.modules.contacts.custom_fields import CustomField
    from app.modules.segments.models import SegmentAttributes

    def summary():
        return client.get("/s/dashboard").text.split('class="field-summary">')[-1].split('</section>')[0]

    assert "Contact field summary" not in client.get("/s/dashboard").text
    with client.application.app_context():
        db.session.add(CustomField(key="plan", label="Service plan"))
        for email, phone, points, options in [
            ("one@test.org", "123", "1.25", {}), ("two@test.org", "   ", "-1.25", {}),
            ("deleted@test.org", "456", "100", {"deleted_at": utcnow()}),
            ("outside@test.org", "789", "200", {"workspace_id": "other"}),
        ]:
            contact = Contact(email=email, phone=phone, **options)
            db.session.add(contact)
            db.session.flush()
            db.session.add(SegmentAttributes(contact_id=contact.id, attributes={
                "points": points, "plan": "Premium", "annual_revenue": "1000.25", "company_city": " "
            }))
        db.session.commit()
    html = summary()
    assert "Service plan" in html and "Company City" not in html and "Mobile Phone" not in html
    assert 'aria-label="Phone"' in html and "50.0%" in html
    assert 'max="2" value="1" aria-label="Phone"' in html
    assert "Sum: <b>0</b>" in html and "Sum: <b>2,000.5</b>" in html


def test_workspace_overview_counts_each_workspace(client):
    from app.modules.contacts.models import Contact, Workspace, utcnow
    from app.modules.emails.models import EmailDraft
    from app.modules.drip.models import Sequence
    from app.modules.segments.models import Segment

    url = "/s/settings/workspaces"
    client.get(url)
    with client.application.app_context():
        group = Segment(name="List", workspace_id="sales")
        db.session.add_all([
            Workspace(id="sales", name="Sales"), group,
            Contact(email="one@example.org", workspace_id="sales"),
            Contact(email="two@example.org", workspace_id="sales"),
            Contact(email="trash@example.org", workspace_id="sales", deleted_at=utcnow()),
            EmailDraft(internal_name="Campaign", design={}, is_campaign=True, workspace_id="sales"),
            EmailDraft(internal_name="Template", design={}, is_campaign=False, workspace_id="sales"),
        ])
        db.session.flush()
        db.session.add(Sequence(list_id=group.id, name="Follow up", steps=[]))
        db.session.commit()

    for key in ("default", "sales"):
        client.post(url + "/switch", data={"workspace_id":key})
        page = client.get(url).text
        rows = page.split('<table aria-label="Workspace overview">')[1].split('</table>')[0]
        sales = rows.split('value="sales"')[1].split('</tr>')[0]
        assert ('>Current</span>' in sales) == (key == "sales")
        assert 'data-label="Contacts">2</td>' in sales
        for label in ("Campaigns", "Segments", "Drip sequences"):
            assert f'data-label="{label}">1</td>' in sales
        assert 'data-label="Contacts">0</td>' in rows and 'data-label="Campaigns">0</td>' in rows


def test_workspace_inline_submission(client):
    url = "/s/settings/workspaces"
    headers = {"Accept": "application/json"}
    for section in ("workspaces", "platform-settings"):
        assert b"js/workspaces.js" in client.get("/s/settings/" + section).data
        response = client.post(url, data={"section": section, "name": "  New team  "}, headers=headers)
        assert response.status_code == 201 and response.json["name"] == "New team"
        key = response.json["id"]
        result = client.post(url, data={"workspace_id": key, "name": "Sales"}, headers=headers)
        assert result.status_code == 200 and result.json["id"] == key
        assert b'value="Sales"' in client.get(url).data
    assert client.post(url, data={"name":"  "}, headers=headers).status_code == 400
    assert client.post(url, data={"workspace_id":"missing", "name":"Name"}, headers=headers).status_code == 404


def test_account_users_and_workspace_memberships(client):
    from app.users import AccountUser
    url = "/s/settings/users"
    key = client.post("/s/settings/workspaces", data={"name": "Sales"},
                      headers={"Accept": "application/json"}).json["id"]
    page = client.get(url).text
    assert 'name="workspace_id" value="default" checked' in page and "Alex Morgan" not in page
    user = dict(name="Ana Silva", email="ANA@example.org", workspace_id=["default", key],
                password="new-password", confirm_password="new-password")
    saved = client.post(url, data=user, follow_redirects=True)
    assert "ana@example.org" in saved.text and "User added." in saved.text
    with client.application.app_context():
        record = AccountUser.query.one()
        assert {space.id for space in record.workspaces} == {"default", key}
        edit = f"{url}/{record.id}"
    duplicate = client.post(url, data=dict(user, email="ana@example.org", workspace_id="default"),
                            follow_redirects=True)
    assert "already registered" in duplicate.text
    client.post("/s/settings/workspaces/switch", data={"workspace_id":key})
    assert f'name="workspace_id" value="{key}" checked' in client.get(url).text
    assert f'action="{edit}"' in client.get(url + "?edit=1").text
    for changes in ({"workspace_id":[]}, {"workspace_id":[key,"missing"]}, {"email":"bad"}, {"name":" "}):
        assert "User updated." not in client.post(edit, data=dict(user, **changes), follow_redirects=True).text
    with client.application.app_context():
        assert len(AccountUser.query.one().workspaces) == 2
    assert "User updated." in client.post(edit, data=dict(user, name="Ana Lima", workspace_id=key),
                                          follow_redirects=True).text
    with client.application.app_context():
        record = AccountUser.query.one()
        assert record.name == "Ana Lima" and [space.id for space in record.workspaces] == [key]


def test_registration(client):
    from werkzeug.security import check_password_hash
    from app.users import AccountUser

    fields = dict(name="Ana Silva", email="ANA@example.org", password="only-for-this-test",
                  confirm_password="only-for-this-test", workspace_id="other")
    page = client.get("/register").text
    assert 'name="confirm_password"' in page and 'name="keyword"' in page
    assert 'name="keyword"' not in client.get("/login").text
    assert client.post("/register", data=fields).status_code == 400
    for code in ("", "wrong-code", "MUVI"):
        response = client.post("/register", data=dict(fields, keyword=code))
        assert response.status_code == 400 and "Código de acesso inválido" in response.text
        assert 'value="wrong-code"' not in response.text
    fields["keyword"] = "test-registration"
    for changes in (dict(confirm_password="different"),
                    dict(password="", confirm_password=""), dict(email="bad")):
        response = client.post("/register", data={**fields, **changes})
        assert response.status_code == 400 and fields["password"] not in response.text
    client.post("/s/settings/users", data={**fields, "workspace_id":"default", "confirm_password":"wrong"})
    with client.application.app_context():
        assert not AccountUser.query.count()
    assert "Cadastro concluído" in client.post("/register", data=fields, follow_redirects=True).text
    assert client.post("/register", data=dict(fields, email="ana@example.org")).status_code == 303
    with client.application.app_context():
        record = AccountUser.query.one()
        assert record.email == "ana@example.org"
        assert [space.id for space in record.workspaces] == ["default"]
        assert check_password_hash(record.password_hash, fields["password"])


def test_login_and_sidebar_logout(client):
    import re

    client.application.config.update(LOGIN_DISABLED=False, WTF_CSRF_ENABLED=True)

    def token(page):
        return re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]

    assert client.get("/s/contacts").location == "/login"
    assert client.get("/health").status_code == 200
    data = dict(name="Ana Silva", email="ana@example.org", password="sample-password",
                confirm_password="sample-password", keyword="test-registration")
    assert client.post("/register", data={**data, "csrf_token":token(client.get("/register"))}).status_code == 303
    credentials = dict(email=data["email"], password=data["password"], csrf_token=token(client.get("/login")))
    assert client.post("/login", data=dict(credentials, password="wrong-pass")).status_code == 401
    page = client.post("/login", data=credentials, follow_redirects=True)
    assert page.status_code == 200 and 'action="/logout"' in page.text and "Ana Silva" in page.text
    assert client.post("/logout").status_code == 400
    assert client.get("/logout").status_code == 405
    with client.session_transaction() as state:
        assert "user_id" in state
    assert client.post("/logout", data={"csrf_token": token(page)}).location == "/login"
    with client.session_transaction() as state:
        assert "user_id" not in state and "workspace_id" not in state
    assert client.get("/s/contacts").location == "/login"


def test_browser_timezone_is_local_and_changes_dashboard_day(client, monkeypatch):
    from datetime import datetime, timezone
    from app.modules.contacts.models import Contact
    from app import dashboard

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 12, 28, 1, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(dashboard, "datetime", Clock)
    with client.application.app_context():
        db.session.add(Contact(email="one@example.org", created_at=datetime(2026, 12, 27, 22, tzinfo=timezone.utc)))
        db.session.commit()
    url = "/s/settings/localization"
    client.set_cookie("sendra_detected_timezone", "America/Sao_Paulo")
    local = client.get("/s/dashboard?days=1").text
    assert "Hourly · America/Sao_Paulo" in local and "19:00 · 1" in local
    page = client.post(url, data={"browser_timezone": "Asia/Tokyo"}, follow_redirects=True).text
    assert 'value="Asia/Tokyo" selected' in page
    assert 'value="America/Sao_Paulo" selected' in page
    assert "07:00 · 1" in client.get("/s/dashboard?days=1").text
    assert "Hourly · UTC" in client.application.test_client().get("/s/dashboard?days=1").text
    invalid = client.post(url, data={"browser_timezone": "Invalid/City"}, follow_redirects=True)
    assert "Choose a valid time zone." in invalid.text and 'value="Asia/Tokyo" selected' in invalid.text
    client.post(url, data={"browser_timezone": "auto"})
    assert "Hourly · America/Sao_Paulo" in client.get("/s/dashboard?days=1").text


def test_localization_timezone(client, monkeypatch):
    from datetime import datetime, timezone
    from app.modules.drip import delivery

    class Clock:
        @staticmethod
        def now(zone):
            return datetime(2026, 12, 28, 1, tzinfo=timezone.utc).astimezone(zone)

    monkeypatch.setattr(delivery, "datetime", Clock)
    url = "/s/settings/localization"
    assert 'value="America/Sao_Paulo" selected' in client.get(url).text
    with client.application.app_context():
        assert delivery.today().isoformat() == "2026-12-27"
    assert client.post(url, data={"timezone": "Asia/Tokyo"}).status_code == 303
    other = client.application.test_client()
    assert 'value="Asia/Tokyo" selected' in other.get(url).text
    assert "Asia/Tokyo" in other.get("/s/settings/cron-jobs").text
    assert "Asia/Tokyo" in other.get("/s/drip-campaign").text
    with client.application.app_context():
        assert delivery.today().isoformat() == "2026-12-28"
    invalid = client.post(url, data={"timezone": "Unknown/Zone"}, follow_redirects=True)
    assert "Choose a valid time zone." in invalid.text
    assert 'value="Asia/Tokyo" selected' in invalid.text


def test_workspace_settings_create_and_rename(client):
    from app.modules.contacts.models import Workspace
    response = client.post("/s/settings/workspaces", data={"name": "Outbound"}, follow_redirects=True)
    assert response.status_code == 200 and b"Outbound" in response.data
    with client.application.app_context():
        workspace = Workspace.query.filter_by(name="Outbound").one()
        workspace_id = workspace.id
    response = client.post("/s/settings/workspaces", data={"workspace_id": workspace_id, "name": "Revenue"}, follow_redirects=True)
    assert b"Revenue" in response.data


def test_blacklist_file_preview_download_and_import(client):
    from app.modules.contacts.models import Contact, GlobalSuppression
    url = "/s/settings/blacklist/import"
    data = b'name;notes;other\nAna;"Ana <ANA@example.org>, b@example.org";c@example.org\nBob;ana@example.org;bad\nEve;bad;\n'

    def post(action, **fields):
        return client.post(url, data=dict(action=action, header="yes", file=(io.BytesIO(data), "list.csv"), **fields))

    assert b"Import CSV" in client.get("/s/settings/blacklist").data
    assert post("preview").json["columns"] == ["name", "notes", "other"]
    assert post("download").data.splitlines() == [b"email", b"ana@example.org", b"b@example.org", b"c@example.org"]
    with client.application.app_context():
        assert GlobalSuppression.query.count() == 0
    client.post("/s/settings/blacklist", data={"value": "ana@example.org"})
    assert post("import", column="1").json == {"added": 1, "duplicates": 2, "invalid": 1}
    assert post("import", column="1").json["added"] == 0
    with client.application.app_context():
        assert Contact.query.count() == 0
        assert {s.value for s in GlobalSuppression.query} == {"ana@example.org", "b@example.org"}
        assert GlobalSuppression.query.filter_by(value="ana@example.org").one().reason == "Manual blacklist"


def test_blacklist_heading_counts_all_pages(client):
    from app.modules.contacts.models import GlobalSuppression
    url = "/s/settings/blacklist"
    assert "0 emails · 0 domains" in client.get(url).text
    with client.application.app_context():
        db.session.add_all(GlobalSuppression(kind="email", value=f"user{i}@example.org") for i in range(101))
        db.session.add(GlobalSuppression(kind="domain", value="example.org"))
        db.session.commit()
    for page in (1, 2):
        assert "101 emails · 1 domain" in client.get(url, query_string={"page": page}).text


def test_blacklist_live_import(client):
    import json
    from app.modules.contacts.models import GlobalSuppression

    def submit(content):
        return client.post("/s/settings/blacklist/import", headers={"Accept": "application/x-ndjson"},
                           data={"file": (io.BytesIO(content), "list.txt"), "action": "import",
                                 "column": "0", "mapping": "selected"}, buffered=False)

    data = b"".join(f"user{i}@example.org\n".encode() for i in range(510)) + b"bad\nuser1@example.org\n"
    response = submit(data)
    assert response.mimetype == "application/x-ndjson"
    for line in response.response:
        event = json.loads(line)
        if event.get("stage") == "save" and event["processed"] == 500:
            break
    else:
        pytest.fail("Missing intermediate database progress")
    response.close()
    with client.application.app_context():
        assert GlobalSuppression.query.count() == 0
    events = [json.loads(line) for line in submit(data).data.splitlines()]
    assert events[0]["stage"] == "count"
    assert any(e.get("stage") == "validate" and e["processed"] == e["total"] == 512 for e in events)
    assert events[-2]["processed"] == events[-2]["total"] == 510
    assert events[-1] == {"added": 510, "duplicates": 1, "invalid": 1}
    assert b"No valid emails" in submit(b"bad\n").data
    assert b"Check the file format" in submit(b'one@example.org\n"broken').data


def test_blacklist_import_uses_only_checked_columns(client):
    from app.modules.contacts.models import GlobalSuppression
    url = "/s/settings/blacklist/import"

    def send(columns):
        content = b"primary,ignore,other\na@example.org,skip@example.org,b@example.org\na@example.org\n"
        return client.post(url, data={"file": (io.BytesIO(content), "list.csv"), "header": "yes",
                                      "action": "import", "mapping": "selected", "column": columns})

    assert send([]).status_code == 400
    assert send(["0","3"]).status_code == 400
    assert send(["0","2"]).json == {"added": 2, "duplicates": 1, "invalid": 0}
    with client.application.app_context():
        assert {entry.value for entry in GlobalSuppression.query} == {"a@example.org", "b@example.org"}


def test_blacklist_no_header_domains_and_malformed_file(client):
    url = "/s/settings/blacklist/import"
    result = client.post(url, data={"action":"import", "kind":"domain", "column":"0",
                                    "file":(io.BytesIO(b"@Example.org\nexample.org\ninvalid\n"), "list.txt")})
    assert result.json == {"added": 1, "duplicates": 1, "invalid": 1}
    bad = client.post(url, data={"action":"import", "file":(io.BytesIO(b'one@example.org\n"unfinished'), "broken.csv")})
    assert bad.status_code == 400
    page = client.get("/s/settings/blacklist").data
    assert b"example.org" in page and b"one@example.org" not in page


@pytest.mark.parametrize("rule", ["ANA@example.org", "@Example.org"])
def test_manual_contact_blacklist_overrides_subscriber(client, rule):
    from app.modules.contacts.models import Contact, GlobalSuppression
    client.post("/s/settings/blacklist", data={"value": rule})
    data = dict(email=" Ana@EXAMPLE.org ", lifecycle_status="Subscriber", subscription_status="Subscribed")
    response = client.post("/s/contacts/new", data=data, follow_redirects=True)
    assert "Contact saved as Blacklisted" in response.text
    with client.application.app_context():
        saved = Contact.query.one()
        assert saved.lifecycle_status == saved.subscription_status == "Blacklisted"
        key = saved.id
        item_id = GlobalSuppression.query.one().id
    assert "Blacklisted" in client.get("/s/contacts").text
    assert "Blacklisted" in client.get(f"/s/contacts/{key}/edit").text
    client.post(f"/s/contacts/{key}/edit", data=data)
    response = client.post(f"/s/contacts/{key}/lifecycle-status", data={"lifecycle_status":"Subscriber"},
                           headers={"Accept":"application/json"})
    assert response.status_code == 400
    client.post(f"/s/settings/blacklist/{item_id}/delete")
    with client.application.app_context():
        assert Contact.query.one().subscription_status == "Unknown"
        assert Contact.query.one().lifecycle_status == "Lead"


def test_blacklist_syncs_existing_and_edited_contacts(client):
    from app.modules.contacts.models import Contact
    with client.application.app_context():
        db.session.add_all([Contact(email="one@example.org", lifecycle_status="Subscriber", subscription_status="Subscribed"),
                            Contact(email="two@example.org", lifecycle_status="Customer"),
                            Contact(email="three@example.org", subscription_status="Unsubscribed"),
                            Contact(email="four@other.org", subscription_status="Subscribed")])
        db.session.commit()
    client.post("/s/settings/blacklist/import", data={"file":(io.BytesIO(b"example.org"),"domains.txt"),
                "kind":"domain", "action":"import", "column":"0"})
    with client.application.app_context():
        one = Contact.query.filter_by(email="one@example.org").one()
        assert one.subscription_status == one.lifecycle_status == "Blacklisted"
        assert Contact.query.filter_by(email="two@example.org").one().lifecycle_status == "Customer"
        assert Contact.query.filter_by(email="three@example.org").one().subscription_status == "Unsubscribed"
        other = Contact.query.filter_by(email="four@other.org").one()
        assert other.subscription_status == "Subscribed"
        key = other.id
    client.post(f"/s/contacts/{key}/edit", data={"email":"four@example.org","subscription_status":"Subscribed"})
    with client.application.app_context():
        assert db.session.get(Contact, key).subscription_status == "Blacklisted"


def test_global_blacklist_blocks_import_and_bounce_is_added(client, importer):
    from app.modules.contacts.models import Contact, GlobalSuppression
    client.post("/s/settings/blacklist", data={"value": "blocked.example"})
    info = importer(b"email\nperson@blocked.example\n")
    result = client.post(info.json["url"], data={"field": ["email"]})
    status = client.get(result.json["url"]).json
    assert status["status"] == "Completed" and status["blacklisted"] == 1
    with client.application.app_context():
        assert Contact.query.count() == 0

    info = importer(b"email\nbounce@example.org\n")
    result = client.post(info.json["url"], data={"field": ["email"], "contact_type": "bounced"})
    assert client.get(result.json["url"]).json["status"] == "Completed"
    with client.application.app_context():
        assert GlobalSuppression.query.filter_by(value="bounce@example.org").one().reason == "Bounce import"


def test_companies_from_active_contacts(client):
    from app.modules.contacts.models import Contact, utcnow

    assert b"Your companies will appear here" in client.get("/s/companies").data
    with client.application.app_context():
        for name, company, site in [
            ("Jane", "Acme", "https://www.acme.org/team"),
            ("John", "ACME", None),
            ("Ana", "Acme Inc", "acme.org"),
            ("Other", "Beta", None),
            ("Hidden", "Acme", None),
            ("Unlinked", None, None),
        ]:
            db.session.add(Contact(first_name=name, email=name.lower() + "@example.com",
                                   company_name=company, website=site,
                                   deleted_at=utcnow() if name == "Hidden" else None))
        db.session.commit()
    listing = client.get("/s/companies")
    assert b"of 2 companies" in listing.data
    assert b"acme.org" in listing.data and b"example.com" not in listing.data
    assert b"Beta" not in client.get("/s/companies?q=acme").data
    missing = client.get("/s/companies?tab=missing")
    assert b"Beta" in missing.data and b"acme.org" not in missing.data
    members = client.get("/s/companies?company=domain:acme.org")
    assert all(name in members.data for name in [b"Jane", b"John", b"Ana"])
    assert b"Hidden" not in members.data and b"Other" not in members.data
    with client.application.app_context():
        profiles = {c.first_name: c.id for c in Contact.query.all()}
    for name in ("Jane", "John", "Ana"):
        profile = client.get("/s/contacts/" + profiles[name])
        assert b'href="/s/companies?company=domain:acme.org"' in profile.data
    for name in ("Hidden", "Unlinked"):
        assert b"View all company contacts" not in client.get("/s/contacts/" + profiles[name]).data

def test_contact_status_columns(client):
    from app.modules.contacts.models import Contact
    with client.application.app_context():
        db.session.add(Contact(email="person@example.org", email_status="Valid",
                               subscription_status="Unsubscribed"))
        db.session.commit()
    for headers in ({}, {"HX-Request": "true"}):
        page = client.get("/s/contacts?sort=subscription_status", headers=headers).text
        positions = [page.index(f'title="Sort {label} ') for label in
                     ("Contact", "Email status", "Subscription", "Score Point")]
        assert positions == sorted(positions)
        assert 'data-status="valid">Valid</span>' in page
        assert 'data-status="unsubscribed">Unsubscribed</span>' in page


def test_contacts_empty(client):
    response=client.get('/s/contacts'); assert response.status_code==200; assert b'Your contacts will appear here' in response.data

def test_create_contact(client):
    response=client.post('/s/contacts/new',data={'first_name':'Ada','last_name':'Lovelace','email':'ADA@example.com'},follow_redirects=True)
    assert response.status_code==200; assert b'Ada Lovelace' in response.data


@pytest.fixture
def importer(client, tmp_path, monkeypatch):
    from app.modules.contacts.tasks import process_import
    client.application.config["UPLOAD_FOLDER"] = str(tmp_path)
    monkeypatch.setattr(process_import, "delay", process_import.run)

    def upload(content, header="yes"):
        return client.post("/s/contacts/import", data={
            "file": (io.BytesIO(content), "ceo.csv"), "header": header
        })
    return upload


def test_batch_import_queries_blacklist_once_per_batch(client, importer):
    from sqlalchemy import event
    from app.modules.contacts.models import GlobalSuppression, Contact, ContactActivity

    client.post("/s/settings/blacklist", data={"value": "excluded.org"})
    client.post("/s/settings/blacklist", data={"value": "blocked@example.org"})
    rows = ["first_name,email", "First,person0@example.org", "Second,PERSON0@example.org",
            "Blocked,blocked@example.org", "Domain,user@excluded.org", "Invalid,bad-address"]
    rows.extend(f"Name,person{i}@example.org" for i in range(1, 510))
    rows.append("Last,person0@example.org")
    info = importer(("\n".join(rows)+"\n").encode()).json
    lookups = []

    def count_queries(conn, cursor, sql, parameters, context, many):
        if GlobalSuppression.__tablename__ in sql and sql.lstrip().startswith("SELECT"):
            lookups.append(1)

    with client.application.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", count_queries)
    try:
        result = client.post(info["url"], data={"field": info["suggestions"]})
    finally:
        event.remove(engine, "before_cursor_execute", count_queries)
    status = client.get(result.json["url"]).json
    assert status["added"] == 510 and status["duplicates"] == 2
    assert status["invalid"] == 1 and status["blacklisted"] == 2
    assert 1 <= len(lookups) <= 2
    with client.application.app_context():
        assert Contact.query.filter_by(email="person0@example.org").one().first_name == "First"
        assert ContactActivity.query.filter_by(source="Import", type="created").count() == 510


def test_custom_column_import(client, importer):
    from app.modules.segments.models import SegmentAttributes
    client.post("/s/settings/custom-fields", data={"label":"Plano atual"})
    info = importer(b"email,Plano atual\ncustomer@example.org,Premium\n").json
    assert info["suggestions"] == ["email", "plano_atual"]
    result = client.post(info["url"], data={"field":info["suggestions"]})
    assert client.get(result.json["url"]).json["added"] == 1
    with client.application.app_context():
        assert SegmentAttributes.query.one().attributes == {"plano_atual":"Premium"}
    assert "1 contact" in client.get("/s/settings/custom-fields").text


@pytest.mark.parametrize("status", ["Failed", "Processing", "Completed"])
def test_retry_empty_import_then_block_success(client, importer, status):
    from app.modules.contacts.models import ContactImport, Contact

    content = b"nome;email\nAda;ada@example.com\nAda;ada@example.com\n"
    with client.application.app_context():
        db.session.add(ContactImport(file_name="ceo.csv", status=status,
                                     file_hash=hashlib.sha256(content).hexdigest()))
        db.session.commit()
    response = importer(content)
    assert response.json["suggestions"] == ["first_name", "email"]
    result = client.post(response.json["url"], data={"field": response.json["suggestions"]})
    assert client.get(result.json["url"]).json["added"] == 1
    assert importer(content).status_code == 409
    with client.application.app_context():
        assert Contact.query.count() == 1
        assert ContactImport.query.count() == 2
        assert ContactImport.query.filter_by(imported=1, duplicates=1).one().status == "Completed"


def test_zero_valid_rows_can_retry(client, importer):
    for _ in range(2):
        response = importer(b"nome,email\nAda,bad\n")
        result = client.post(response.json["url"], data={"field": ["first_name", "email"]})
        assert "No contacts added" in client.get(result.json["url"]).json["message"]


def test_manual_mapping(client, importer):
    from app.modules.contacts.models import Contact
    info = importer(b",X,X,firstName,lastName,companyName,position\n1,a@example.org,z,Ada,Lovelace,Acme,CEO").json
    assert info["suggestions"] == ["", "", "", "first_name", "last_name", "company_name", "job_title"]
    with client.application.app_context():
        assert Contact.query.count() == 0
    assert client.post(info["url"], data={"field": info["suggestions"]}).status_code == 400
    mapping = info["suggestions"]
    mapping[1] = "email"
    mapping[5] = ""
    result = client.post(info["url"], data={"field": mapping})
    assert client.get(result.json["url"]).json["status"] == "Completed"
    with client.application.app_context():
        contact = Contact.query.one()
        assert contact.first_name == "Ada" and contact.job_title == "CEO"
        assert not contact.company_name


def test_no_header(client, importer):
    info = importer(b"ana@example.org|Ana\nb@example.org|Bob", "no").json
    result = client.post(info["url"], data={"field": ["email", "first_name"]})
    assert client.get(result.json["url"]).json["added"] == 2


def test_contact_requires_an_identifier(client):
    from app.modules.contacts.models import Contact

    form = client.get("/s/contacts/new").text
    # Migration 0032 permits manual contacts with a phone or name only.
    assert 'name="email" value="" required' not in form
    assert 'name="secondary_email" value="" required' not in form
    for data in ({}, {"secondary_email": "other@example.com"}, {"email": "bad"}):
        assert client.post("/s/contacts/new", data=data).status_code == 200

    created = client.post("/s/contacts/new", data={"email": "only@example.org"})
    assert created.status_code == 302
    assert "<h1>only@example.org</h1>" in client.get(created.location).text
    edit = created.location + "/edit"
    assert 'value="None"' not in client.get(edit).text
    assert client.post(edit, data={"first_name": "Amy", "email": "only@example.org",
                                   "secondary_email": "other@example.org"}).status_code == 302
    assert client.post(edit, data={"first_name": "", "email": "only@example.org",
                                   "secondary_email": "", "date_of_birth": "", "website": ""}).status_code == 302
    with client.application.app_context():
        contact = Contact.query.one()
        assert not contact.first_name and not contact.secondary_email
        assert contact.full_name == contact.email
    assert client.post("/s/contacts/new", data={"first_name":"Amy"}).status_code == 302


def test_unsubscribed_lifecycle(client):
    from app.modules.contacts.models import Contact

    with client.application.app_context():
        contact = Contact(email="inactive@example.org", email_status="Unknown",
                          subscription_status="Unsubscribed", lifecycle_status="Customer")
        db.session.add(contact)
        db.session.commit()
        key = contact.id
        assert contact.lifecycle_status == "Inactive"
    response = client.post(f"/s/contacts/{key}/lifecycle-status", data={"lifecycle_status": "Lead"},
                           headers={"Accept": "application/json"})
    assert response.status_code == 400
    with client.application.app_context():
        contact = db.session.get(Contact, key)
        assert contact.email_status == "Unknown"
        assert contact.subscription_status == "Unsubscribed"
        contact.subscription_status = "Subscribed"
        contact.lifecycle_status = "Customer"
        db.session.commit()
        assert contact.lifecycle_status == "Customer"
        contact.subscription_status = "Manually Unsubscribed"
        db.session.commit()
        assert contact.lifecycle_status == "Inactive"


def test_profile_lifecycle_change(client):
    from app.modules.contacts.models import Contact, ContactActivity

    response = client.post("/s/contacts/new", data={"email": "lead@example.org"})
    path = response.location
    assert b'id="lifecycle-status"' in client.get(path).data
    endpoint = path + "/lifecycle-status"
    headers = {"Accept": "application/json"}
    for _ in range(2):
        result = client.post(endpoint, data={"lifecycle_status":"Customer", "email_status":"Invalid"},
                             headers=headers)
        assert result.status_code == 200 and result.json["status"] == "Customer"
    assert client.post(endpoint, data={"lifecycle_status":"Fake"}, headers=headers).status_code == 400
    assert client.post(endpoint, data={}, headers=headers).status_code == 400
    page = client.get(path).text
    assert "Lifecycle status changed from Lead to Customer" in page
    assert "selected>Customer</option>" in page
    with client.application.app_context():
        contact = Contact.query.one()
        assert contact.lifecycle_status == "Customer"
        assert contact.email_status != "Invalid"
        assert ContactActivity.query.filter_by(type="updated").count() == 1



