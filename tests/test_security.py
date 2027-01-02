import io
import pytest
from werkzeug.security import generate_password_hash
from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.users import AccountUser, Workspace
from app.modules.contacts.models import Contact

CREDS = dict(email="member@example.org", password="a-long-test-password")
HASH = generate_password_hash(CREDS["password"])


@pytest.fixture
def client():
    app = create_app(TestConfig)
    app.config.update(LOGIN_DISABLED=False, AUTH_LIMIT=3)
    with app.app_context():
        db.create_all()
        a = Workspace(id="default", name="Allowed")
        b = Workspace(id="other", name="Private Workspace")
        db.session.add_all([AccountUser(id=1, name="Test", email=CREDS["email"],
                                         password_hash=HASH, workspaces=[a]), b,
                            Contact(id="private", workspace_id="other", email="private@example.org")])
        db.session.commit()
    c = app.test_client()
    assert c.post("/login", data=CREDS).status_code == 303
    return c


def test_workspace(client):
    assert client.post("/s/settings/workspaces/switch", data={"workspace_id":"other"}).status_code == 403
    assert "Private Workspace" not in client.get("/s/contacts").text
    assert client.get("/s/contacts/private/edit").status_code == 404


def test_admin_workspace_picker(client):
    client.application.config["ADMIN_IDS"] = "1"
    page = client.get("/s/whatsapp")
    assert page.status_code == 200
    assert "Private Workspace" not in page.text
    assert client.post("/s/settings/workspaces/switch", data={"workspace_id": "other"}).status_code == 403
    with client.application.app_context():
        user = db.session.get(AccountUser, 1)
        user.workspaces.append(db.session.get(Workspace, "other"))
        db.session.commit()
    assert "Private Workspace" in client.get("/s/whatsapp").text
    assert client.post("/s/settings/workspaces/switch", data={"workspace_id": "other"}).status_code == 303
    assert client.get("/s/whatsapp").status_code == 200


def test_membership_removed(client):
    with client.application.app_context():
        db.session.get(AccountUser, 1).workspaces = []
        db.session.commit()
    assert client.get("/s/contacts").location == "/login"


def test_admin(client):
    assert client.get("/s/settings/users").status_code == 403
    assert client.post("/s/settings/users").status_code == 403
    client.application.config["ADMIN_IDS"] = "1"
    assert client.get("/s/settings/users").status_code == 200


@pytest.mark.parametrize("mode", ["idle", "absolute", "logout", "revoke"])
def test_expiration(client, mode):
    cookie = client.get_cookie("session").value
    if mode == "idle":
        redis = client.application.extensions["security_store"]
        redis.delete(*redis.keys("sendra:session:*"))
    elif mode == "absolute":
        with client.session_transaction() as sess:
            sess["issued"] = 0
    elif mode == "logout":
        client.post("/logout")
        client.set_cookie("session", cookie)
    else:
        assert client.application.test_cli_runner().invoke(args=["revoke-sessions", "1"]).exit_code == 0
    assert client.get("/s/contacts").location == "/login"


def test_reset(client):
    result = client.application.test_cli_runner().invoke(args=["issue-reset", "1"])
    assert result.exit_code == 0
    data = dict(keyword=result.output.strip(), password="different-password", confirm_password="different-password")
    other = client.application.test_client()
    assert other.get("/reset-password").status_code == 200
    assert other.post("/reset-password", data=data).status_code == 303
    assert other.post("/reset-password", data=data).status_code == 400
    assert client.get("/s/contacts").location == "/login"
    assert other.post("/login", data=CREDS).status_code == 401
    assert other.post("/login", data={**CREDS, "password":data["password"]}).status_code == 303


def test_headers(client):
    response = client.get("/login")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Request-ID"]


def test_csrf(client):
    client.application.config["WTF_CSRF_ENABLED"] = True
    assert client.post("/logout").status_code == 400


def test_rate(client):
    client.application.config["AUTH_LIMIT"] = 1
    r = client.post("/login", data=CREDS)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0


def test_production():
    class Invalid(TestConfig):
        PRODUCTION = True
    with pytest.raises(RuntimeError):
        create_app(Invalid)


@pytest.mark.parametrize("content,mime,status", [(b"abc", "image/png", 415), (b"%PDF-test", "text/plain", 400)])
def test_upload(client, content, mime, status):
    r = client.post("/s/contacts/import", data={"file":(io.BytesIO(content),"test.csv",mime)})
    assert r.status_code == status


def test_reauth(client):
    client.application.config["ADMIN_IDS"] = "1"
    with client.session_transaction() as sess:
        sess["issued"] -= 901
    assert client.post("/s/settings/users").location == "/login"


def test_download(client):
    response = client.get("/s/contacts/export/file")
    assert response.status_code == 200 and "private@example.org" not in response.text
    assert client.get("/s/contacts/export/file?format=invalid").status_code == 400


def test_transfer_limit(client):
    client.application.config["TRANSFER_LIMIT"] = 1
    assert client.get("/s/contacts/export/file").status_code == 200
    assert client.get("/s/contacts/export/file").status_code == 429


def test_csv():
    from app.modules.contacts.validators import safe_csv_value
    assert safe_csv_value("   =1") == "'   =1"
    assert safe_csv_value("plain") == "plain"


def test_production_headers():
    from flask import Flask
    from app.security import configure
    app = Flask(__name__)
    app.config.from_object(TestConfig)
    app.config.update(PRODUCTION=True, LOGIN_DISABLED=False, WTF_CSRF_ENABLED=True,
                      ADMIN_IDS="1", SECRET_KEY="x" * 48, SQLALCHEMY_DATABASE_URI="postgresql://test")
    configure(app)
    assert app.config["SESSION_COOKIE_SECURE"]
    assert app.test_client().get("/login").headers["Strict-Transport-Security"]


def test_unavailable(client, monkeypatch):
    from redis import RedisError
    def unavailable(*args, **kwargs):
        raise RedisError("fictional-secret")
    monkeypatch.setattr(client.application.extensions["security_store"], "getex", unavailable)
    r = client.get("/s/contacts")
    assert r.status_code == 503 and "fictional-secret" not in r.text
