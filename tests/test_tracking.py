from unittest.mock import patch

import pytest
from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.drip.models import SendingAccount
from app.modules.emails import tracking
from app.modules.emails.mailbox import tracking_base


@pytest.fixture
def client():
    app = create_app(TestConfig)
    app.config["CAMPAIGN_PUBLIC_URL"] = "https://app.example.org"
    with app.app_context():
        db.create_all()
        db.session.add(SendingAccount(address="sender@example.org", sender="Test", daily_limit=100))
        db.session.commit()
        yield app.test_client()


def test_tracking_in_settings(client):
    page = client.get("/s/tracking")
    assert page.status_code == 200
    assert 'href="/s/tracking"' not in page.text.split("</aside>", 1)[0]
    menu = page.text.split('id="settings-menu"', 1)[1]
    assert 'href="/s/tracking" aria-current="page"' in menu


def test_tracking(client):
    account = SendingAccount.query.one()
    path = f"/s/tracking/{account.id}"
    data = {"domain": "Links.example.org"}
    assert client.get("/campaign-events/health").data == b"sendra-tracking-v1"
    with patch.object(tracking, "cname_matches", return_value=False), patch.object(tracking, "probe") as probe:
        assert client.post(path, data=data, follow_redirects=True).status_code == 200
        probe.assert_not_called()
        assert tracking_base(account) == "https://app.example.org"
    with patch.object(tracking, "cname_matches", return_value=True), patch.object(tracking, "probe") as probe:
        probe.side_effect = OSError()
        client.post(path, data=data)
        assert tracking_base(account) == "https://app.example.org"
        probe.side_effect = None
        probe.return_value = "01/02/2030"
        assert "01/02/2030" in client.post(path, data=data, follow_redirects=True).text
        assert tracking_base(account) == "https://links.example.org"
        with patch.object(tracking.time, "time", return_value=10**10):
            assert tracking_base(account) == "https://app.example.org"
        client.post(path, data={"reset": "1"})
        assert tracking_base(account) == "https://app.example.org"


def test_standalone_domain(client):
    SendingAccount.query.delete()
    db.session.commit()
    with patch.object(tracking, "cname_matches", return_value=False):
        for _ in range(2):
            response = client.post("/s/tracking", data={"domain": "links.example.org"}, follow_redirects=True)
            assert "links.example.org" in response.text
        assert tracking.TrackingDomain.query.count() == 1


def test_invalid_host(client):
    account = SendingAccount.query.one()
    for host in ["app.example.org", "localhost", "127.0.0.1", "host.org/path", "host.org:8000"]:
        client.post(f"/s/tracking/{account.id}", data={"domain": host})
        assert not account.mail_settings.get("tracking_domain")

def test_tracking_field_keeps_saved_domain(client):
    with patch.object(tracking, "cname_matches", return_value=False):
        for domain in ["first.example.org", "second.example.org", "first.example.org"]:
            page = client.post("/s/tracking", data={"domain": domain}, follow_redirects=True)
            assert f'id="trk-host" name="domain" value="{domain}"' in page.text
        client.post("/s/tracking", data={"domain": "second.example.org", "recheck": "1"})
        assert 'id="trk-name">first.example.org</code>' in client.get("/s/tracking").text
        with client.session_transaction() as state:
            state.pop("tracking_form")
        assert 'id="trk-name">second.example.org</code>' in client.get("/s/tracking").text
