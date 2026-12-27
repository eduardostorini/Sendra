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
