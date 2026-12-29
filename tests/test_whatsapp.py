import io

import pytest

from app import create_app, whatsapp
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, Workspace
from app.users import AccountUser


@pytest.fixture
def chat(monkeypatch):
    app = create_app(TestConfig)
    client = app.test_client()
    with app.app_context():
        db.create_all()
        w = Workspace(id="default", name="Test")
        user = AccountUser(name="Test", email="wa@example.org", workspaces=[w])
        db.session.add(user)
        db.session.add(Workspace(id="other", name="Other"))
        db.session.commit()
        with client.session_transaction() as s:
            s["user_id"] = user.id
    base = "/s/whatsapp/sendra-" + whatsapp.digest("default") + "/"
    session = dict(id="session-id", status="ready", phone="5511987654321",
                   name="sendra-" + whatsapp.digest("default"))
    calls = []

    def api(path="", body=None, binary=False):
        if path.startswith("?"):
            return [session]
        calls.append((path, body))
        if path.endswith("/qr"):
            return {"qrCode": "data:image/png;base64,dGVzdA=="}
        if path.endswith("/convert/voice"):
            return {"base64": "YQ==", "mimetype": "audio/ogg"}
        return {"messageId": "one"}

    monkeypatch.setattr(whatsapp, "api", api)
    return client, base, base + whatsapp.account(session) + "/", session, calls


def test_pairing_and_workspace_fence(chat):
    c, base, prefix, session, calls = chat
    session["status"] = "qr_ready"
    assert c.post(base+"state", json={}).json["qr"].startswith("data:image/png")
    assert c.post(prefix+"send", json={}).status_code == 409
    with c.session_transaction() as s:
        s["workspace_id"] = "other"
    assert c.get("/s/whatsapp").status_code == 403
    assert c.post(base+"state", json={}).status_code == 403
    assert len(calls) == 1


def test_unique_phone_and_manual_link(chat):
    c, _, prefix, _, _ = chat
    with c.application.app_context():
        a = Contact(first_name="A", phone="(11) 91234-5678")
        db.session.add_all([a, Contact(first_name="Other", workspace_id="other", phone="11912345678")])
        db.session.commit()
        key = a.id
    body = {"chatId": "5511912345678@c.us"}
    assert c.post(prefix+"crm", json=body).json["contact"]["id"] == key
    with c.application.app_context():
        db.session.add(Contact(first_name="B", mobile_phone="+55 11 91234-5678"))
        db.session.commit()
    assert len(c.post(prefix+"crm", json=body).json["contacts"]) == 2
    assert c.post(prefix+"crm", json=dict(body, link=key)).status_code == 200
    assert c.post(prefix+"crm", json=body).json["contact"]["id"] == key


@pytest.mark.parametrize("kind", ["image", "video", "voice", "audio", "document", "sticker", "album"])
def test_attachment_dispatch(chat, kind):
    c, _, prefix, _, calls = chat
    data = dict(kind=kind, chatId="5511912345678@c.us", file=(io.BytesIO(b"a"), "file.mp4"))
    if kind == "album":
        data["file"] = [(io.BytesIO(b"a"), "one.jpg"), (io.BytesIO(b"b"), "two.jpg")]
    assert c.post(prefix+"send", data=data).status_code == 200
    path, payload = calls[-1]
    assert path.endswith("/send-" + ("audio" if kind == "voice" else kind))
    if kind == "voice":
        assert payload["ptt"] and payload["mimetype"] == "audio/ogg"
    if kind == "album":
        assert len(payload["items"]) == 2


def test_baileys_history_uses_stored_messages(monkeypatch):
    calls = []
    def fetch(path):
        calls.append(path)
        if "offset=0&" in path:
            return {"messages": [dict(id="db1", waMessageId="wa1", direction="outgoing",
                timestamp=42, type="text", body="hello", metadata=None)], "total": 2}
        return {"messages": [dict(id="db2", waMessageId="wa2", direction="incoming",
            timestamp=40, type="image", metadata={"media": {"filename": "a.png"}})], "total": 2}
    monkeypatch.setattr(whatsapp, "api", fetch)
    messages = whatsapp.stored_messages("/abc", "123@c.us", 80)
    assert [m["id"] for m in messages] == ["wa2", "wa1"]
    assert messages[1]["fromMe"] and not messages[0]["fromMe"]
    assert messages[0]["media"]["filename"] == "a.png"
    assert all("/messages?chatId=123%40c.us" in path and "inlineMedia=false" in path for path in calls)
    assert len(calls) == 2 and "offset=1&" in calls[1]


def test_contact_whatsapp_links(chat):
    from html import unescape
    import re
    client, _, _, _, _ = chat
    with client.application.app_context():
        person = Contact(first_name="Example", phone="(11) 97526-9974", mobile_phone="+1 202 555 0199")
        db.session.add(person)
        db.session.commit()
        key = person.id
    for path in ("/s/contacts", "/s/contacts/" + key):
        response = client.get(path)
        assert response.status_code == 200
        hrefs = re.findall(r'class="wa-contact-phone" href="([^"]+)"', response.text)
        assert len(hrefs) == 2
        for href, expected in zip(hrefs, ("5511975269974", "12025550199")):
            page = client.get(unescape(href))
            assert page.status_code == 200 and expected in page.text
    assert client.get("/s/saturation/data/lookup?id=" + key).status_code == 200
    assert whatsapp.whatsapp_phone("") == ""
    assert whatsapp.whatsapp_phone("5511975269974") == "5511975269974"


def test_visible_profile_pictures(chat, monkeypatch):
    client, _, prefix, session, _ = chat
    ids = ["123@c.us", "456@lid", "789@g.us"]
    photo = "https://pps.whatsapp.net/photo.jpg"
    def fake(path="", body=None, binary=False):
        if path.startswith("?"):
            return [session]
        assert path == "/session-id/contacts/profile-pictures?ids=123%40c.us,456%40lid,789%40g.us"
        return {"pictures": {ids[0]: photo, ids[1]: None, ids[2]: "https://example.org/photo.jpg"}}
    monkeypatch.setattr(whatsapp, "api", fake)
    result = client.post(prefix+"avatars", json={"ids": ids})
    assert result.json["pictures"] == {ids[0]: photo, ids[1]: None, ids[2]: None}
    assert client.post(prefix+"avatars", json={"ids": ids*2}).status_code == 400
    assert client.post(prefix+"avatars", json={"ids": ["bad/path"]}).status_code == 400
