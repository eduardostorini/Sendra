import re

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, Workspace
from app.modules.forms.models import FormSubmission, PublishedForm
from app.modules.segments.models import Segment, Membership


@pytest.fixture
def client():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
    return app.test_client()


def definition(**overrides):
    return dict({"name": "Request details", "message": "We received your request.",
                 "selectedFields": [
                     dict(inputType="text", label="Name", contactKey="first_name", required=True),
                     dict(inputType="email", label="Email"),
                     dict(inputType="page"),
                     dict(inputType="checkbox", options="One\nTwo", required=True, label="Choice"),
                     dict(inputType="textarea", label="Comments")
                 ]}, **overrides)


def publish(client, **kwargs):
    response = client.post("/s/forms/publish", json={"definition": definition(**kwargs)})
    assert response.status_code == 200, response.text
    return response.json


def read_ticket(page):
    return re.search(r'name="ticket" value="([^"]+)"', page.text)[1]


def test_public_form_capture_and_installation(client):
    page = client.get("/s/forms")
    assert "Install on site" in page.text and "Copy HTML" in page.text
    with client.application.app_context():
        segment = Segment(name="Public leads")
        db.session.add(segment)
        db.session.commit()
        key = segment.id
    form = publish(client, emailListId=str(key))
    path = form["path"]
    assert path.startswith("/f/") and "/s/" not in path
    visitor = client.application.test_client(use_cookies=False)
    page = visitor.get(path)
    assert page.status_code == 200 and "csrf_token" not in page.text
    assert "frame-ancestors *" in page.headers["Content-Security-Policy"]
    assert "Public leads" not in page.text and "Set-Cookie" not in page.headers
    assert page.text.count("<fieldset>") == 2
    assert visitor.post(path, data={}).status_code == 400
    data = {"ticket": read_ticket(page), "answer_1": "Camila", "answer_2":"VISITOR@example.org",
            "answer_4":["One","Two"], "answer_5":"<script>unsafe()</script>"}
    assert visitor.post(path, data=dict(data, answer_1="")).status_code == 400
    assert visitor.post(path, data=dict(data, answer_4="Bad")).status_code == 400
    assert visitor.post(path, data=dict(data, answer_2="invalid")).status_code == 400
    with client.application.app_context():
        assert FormSubmission.query.count() == Contact.query.count() == 0
    for _ in range(2):
        result = visitor.post(path, data=data, follow_redirects=True)
        assert "We received your request." in result.text
    responses = client.get(f"/s/forms/{form['id']}/responses")
    assert "visitor@example.org" in responses.text
    assert "&lt;script&gt;unsafe()" in responses.text
    assert "One, Two" in responses.text
    with client.application.app_context():
        contact = Contact.query.one()
        assert contact.first_name == "Camila" and contact.subscription_status == "Unknown"
        assert db.session.get(Membership, (key, contact.id))
        assert FormSubmission.query.count() == 1
    data.update(ticket=read_ticket(visitor.get(path)), answer_1="Other")
    assert visitor.post(path, data=data).status_code == 303
    with client.application.app_context():
        assert Contact.query.one().first_name == "Camila"
        assert Membership.query.count() == 1 and FormSubmission.query.count() == 2


def test_update_and_unpublish_form(client):
    info = publish(client)
    path = info["path"]
    old = read_ticket(client.get(path))
    assert "Request details" in client.get("/s/forms?form=" + str(info["id"])).text
    url = "/s/forms/publish"
    updated = client.post(url, json={**info, "definition":definition(name="Updated form")}).json
    assert updated["path"] == path and "Updated form" in client.get(path).text
    assert client.post(path, data={"ticket": old}).status_code == 400
    assert client.post(url, json={**info, "unpublish":True}).status_code == 409
    assert client.post(url, json={**updated, "unpublish":True}).json["active"] is False
    assert client.get(path).status_code == client.post(path, data={}).status_code == 404
    assert client.get(f"/s/forms/{info['id']}/responses").status_code == 200
    with client.application.app_context():
        assert PublishedForm.query.count() == 1


def test_install_is_scoped_independently_of_visitor_workspace(client):
    form = publish(client)
    with client.application.app_context():
        db.session.add(Workspace(id="another", name="Another"))
        db.session.commit()
    client.post("/s/settings/workspaces/switch", data={"workspace_id":"another"})
    assert client.get("/s/forms?form=1").status_code == 404
    assert client.get("/s/forms/1/responses").status_code == 404
    assert client.post("/s/forms/publish", json={**form, "unpublish":True}).status_code == 404
    assert client.post("/s/forms/publish", json={"definition":definition(emailListId="999")}).status_code == 400
    page = client.get(form["path"])
    assert client.post(form["path"], data={"ticket":read_ticket(page),"answer_1":"Chris",
                       "answer_2":"chris@example.org","answer_4":"Two"}).status_code == 303
    with client.application.app_context():
        assert Contact.query.one().workspace_id == "default"


def test_public_form_rejects_unsupported_configuration(client):
    for data in [definition(name=""), definition(submit="redirect", redirectUrl="javascript:bad"),
                 definition(selectedFields=[dict(inputType="password")]),
                 definition(selectedFields=[dict(inputType="text",contactKey="subscription_status")]),
                 definition(selectedActions=[{"name":"Send email"}])]:
        assert client.post("/s/forms/publish",json={"definition":data}).status_code == 400
    with client.application.app_context():
        assert PublishedForm.query.count() == 0


def test_public_install_without_third_party_cookies_and_editor_csrf(client):
    client.application.config["WTF_CSRF_ENABLED"] = True
    publish_url = "/s/forms/publish"
    csrf = re.search('name="csrf-token" content="([^"]+)"', client.get("/s/forms").text)[1]
    config = definition(selectedFields=[dict(inputType="text",label="Message",required=True)])
    assert client.post(publish_url, json={"definition":config}).status_code == 400
    published = client.post(publish_url, json={"definition":config}, headers={"X-CSRFToken":csrf}).json
    visitor = client.application.test_client(use_cookies=False)
    path = published["path"]
    page = visitor.get(path)
    result = visitor.post(path, data={"ticket":read_ticket(page),"answer_1":"From website"},
                          headers={"Origin":"https://forms.example.org"})
    assert result.status_code == 303
    with client.application.app_context():
        assert FormSubmission.query.count() == 1


def test_survey_without_email(client):
    form = publish(client, selectedFields=[dict(inputType="text",label="Tell us more")],
                   submit="redirect", redirectUrl="https://example.org/thanks")
    page = client.get(form["path"])
    result = client.post(form["path"], data={"ticket":read_ticket(page),"answer_1":"Very nice"})
    assert result.status_code == 303 and result.location == "https://example.org/thanks"
    with client.application.app_context():
        assert Contact.query.count() == 0 and FormSubmission.query.count() == 1
