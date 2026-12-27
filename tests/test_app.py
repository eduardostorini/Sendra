import hashlib
import io
import pytest
from app import create_app
from app.config import TestConfig
from app.extensions import db

@pytest.fixture()
def client():
    app=create_app(TestConfig)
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


def test_only_primary_email_is_required(client):
    from app.modules.contacts.models import Contact

    form = client.get("/s/contacts/new").text
    assert form.count(" required") == 1
    assert 'name="email" value="" required' in form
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



