import csv
import io
import json

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact


def test_filtered_contact_export():
    app = create_app(TestConfig)
    client = app.test_client()
    with app.app_context():
        db.create_all()
        contacts = [Contact(email=f"person{i}@example.org", city="Lisbon") for i in range(501)]
        contacts[0].first_name = "=1+2"
        other = Contact(email="other@example.org", city="Porto")
        private = Contact(email="private@example.org", city="Lisbon", workspace_id="private")
        db.session.add_all([*contacts, other, private])
        db.session.commit()
        ids = [contacts[0].id, other.id, private.id]

    url = "/s/contacts/export/stream?q=Lisbon&page=2&per_page=25"
    assert client.post(url, data={"scope": "selected"}).status_code == 400
    assert client.post(url, data={}).status_code == 400
    for scope, counts in [("filtered", [500, 501]), ("selected", [1])]:
        response = client.post(url, data={"scope": scope, "contact_ids": ids})
        frames = [json.loads(line) for line in response.data.splitlines()]
        assert frames[0]["total"] == counts[-1]
        assert [frame["count"] for frame in frames[1:]] == counts
        assert frames[-1]["done"]
        rows = list(csv.DictReader(io.StringIO("".join(frame["csv"] for frame in frames))))
        assert len(rows) == counts[-1]
        assert all(row["email"].startswith("person") for row in rows)
        assert any(row["first_name"] == "'=1+2" for row in rows)


def test_company_export_groups_and_filters():
    app = create_app(TestConfig)
    client = app.test_client()
    with app.app_context():
        db.create_all()
        db.session.add_all([
            Contact(email=f"member{i}@example.org", company_name=f"Studio {i}", industry="Media")
            for i in range(501)
        ] + [
            Contact(email="second@example.org", company_name="Studio 0", industry="Media"),
            Contact(email="other@example.org", company_name="Other", industry="Retail"),
            Contact(email="private@example.org", company_name="Private", industry="Media", workspace_id="private"),
        ])
        db.session.commit()
    url = "/s/companies/export/stream?industry=Media&page=2"
    assert client.post(url, data={"scope": "selected"}).status_code == 400
    for scope, expected in [("selected", 1), ("filtered", 501)]:
        response = client.post(url, data={"scope": scope, "company_ids": [
            "name:studio 0", "name:other", "name:private"]})
        frames = [json.loads(line) for line in response.data.splitlines()]
        assert frames[0]["total"] == frames[-1]["count"] == expected
        assert frames[-1]["done"]
        if expected > 500:
            assert frames[1]["count"] == 500
        rows = list(csv.DictReader(io.StringIO("".join(frame["csv"] for frame in frames))))
        assert len(rows) == expected
        assert all(row["company_name"].startswith("Studio ") for row in rows)
        assert rows[0]["contacts"] == "2"
