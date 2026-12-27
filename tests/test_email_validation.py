from types import SimpleNamespace
from unittest.mock import Mock

import dns.resolver
import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts import email_validation, tasks
from app.modules.contacts.models import Contact
from app.modules.contacts.services import save_contact


@pytest.fixture
def profile(monkeypatch):
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        contact = Contact(first_name="Test", email="test@example.org", subscription_status="Unsubscribed")
        db.session.add(contact)
        db.session.commit()
        url = "/s/contacts/" + contact.id
    queue = Mock()
    monkeypatch.setattr(tasks.validate_contact_email, "apply_async", queue)
    return app.test_client(), url, queue


@pytest.mark.parametrize("answers, status", [
    ([[SimpleNamespace(exchange="mail.example.org.")]], "Valid"),
    ([[SimpleNamespace(exchange=".")]], "Bounced"),
    ([dns.resolver.NXDOMAIN()], "Bounced"),
    ([dns.resolver.NoAnswer(), [SimpleNamespace(address="8.8.8.8")]], "Valid"),
    ([dns.resolver.NoAnswer(), dns.resolver.NoAnswer(), dns.resolver.NoAnswer()], "Bounced"),
])
def test_routing(monkeypatch, answers, status):
    resolver = Mock()
    resolver.resolve.side_effect = answers
    monkeypatch.setattr(dns.resolver, "Resolver", lambda: resolver)
    assert email_validation.check_route("test@example.org")[0] == status
    resolver.resolve.assert_any_call("example.org.", "MX")


def test_worker_and_duplicate_submissions(profile, monkeypatch):
    client, url, queue = profile
    assert b"Validate Email" in client.get(url).data
    for _ in range(2):
        assert client.post(url + "/validate-email").status_code == 302
    queue.assert_called_once()
    assert client.get(url + "/email-validation").json["checking"]
    monkeypatch.setattr(tasks, "check_route", lambda address: ("Bounced", "Null MX"))
    with client.application.app_context():
        tasks.validate_contact_email.run(*queue.call_args.kwargs["args"])
        assert Contact.query.one().subscription_status == "Unsubscribed"
    assert client.get(url + "/email-validation").json == {"checking": False, "status": "Bounced"}
    assert b"Null MX" in client.get(url).data


def test_stale_check(profile):
    client, url, queue = profile
    client.post(url + "/validate-email")
    with client.application.app_context():
        save_contact({"first_name": "Test", "email": "new@example.org"}, Contact.query.one())
        email_validation.finish_check(*queue.call_args.kwargs["args"], "Bounced", "Old email")
        assert Contact.query.one().email_status == "Unverified"


def test_dns_timeout_keeps_previous_status(profile, monkeypatch):
    client, url, queue = profile
    client.post(url + "/validate-email")
    monkeypatch.setattr(tasks, "check_route", Mock(side_effect=dns.exception.Timeout()))
    with client.application.app_context():
        task = tasks.validate_contact_email
        task.push_request(retries=task.max_retries)
        try:
            task.run(*queue.call_args.kwargs["args"])
        finally:
            task.pop_request()
        assert Contact.query.one().email_status == "Unverified"
    assert b"temporarily unavailable" in client.get(url).data


def test_monitor_tracks_latest_check_per_active_contact(profile):
    client, url, queue = profile
    monitor = "/s/settings/email-validation"
    assert monitor in client.get(url).text
    assert "test@example.org" in client.get(monitor + "?status=Unverified").text
    client.post(url + "/validate-email")
    refresh = {"X-Validation-Refresh": "1"}
    page = client.get(monitor + "?status=Checking", headers=refresh)
    assert "test@example.org" in page.text and "settings-menu" not in page.text
    with client.application.app_context():
        email_validation.finish_check(*queue.call_args.kwargs["args"], "Bounced", "Null MX")
    assert "test@example.org" not in client.get(monitor + "?status=Checking").text
    assert "Null MX" in client.get(monitor + "?status=Bounced&q=example").text
    client.post(url + "/validate-email")
    with client.application.app_context():
        email_validation.finish_check(*queue.call_args.kwargs["args"], "Valid", "Route found")
        db.session.add(Contact(email="external@example.org", workspace_id="other"))
        db.session.add(Contact(email="deleted@example.org", deleted_at=email_validation.utcnow()))
        db.session.commit()
    page = client.get(monitor)
    assert "Route found" in page.text and "Null MX" not in page.text
    assert "external@example.org" not in page.text and "deleted@example.org" not in page.text
    assert "test@example.org" not in client.get(monitor + "?q=nomatch").text
    assert queue.call_count == 2


def test_monitor_timeout(profile):
    client, url, queue = profile
    client.post(url + "/validate-email")
    with client.application.app_context():
        event = email_validation.last_check(queue.call_args.kwargs["args"][0])
        event.created_at -= email_validation.CHECK_TIMEOUT
        db.session.commit()
    page = client.get("/s/settings/email-validation?status=Inconclusive")
    assert "timed out" in page.text and "test@example.org" in page.text


def test_bulk_monitor_uses_filters_across_pages_and_skips_busy(profile, monkeypatch):
    client, url, single = profile
    queue = Mock()
    monkeypatch.setattr(tasks.validate_email_batch, "apply_async", queue)
    monkeypatch.setattr(tasks, "check_route", lambda address: ("Valid", "Mail route available"))
    monitor = "/s/settings/email-validation"
    with client.application.app_context():
        db.session.add_all(Contact(email=f"user{i}@example.org") for i in range(52))
        db.session.add_all([
            Contact(email="out@example.org", workspace_id="other"),
            Contact(email="hidden@example.org", deleted_at=email_validation.utcnow()),
            Contact(email="outside@example.net"), Contact(email="prior@example.org", email_status="Valid")
        ])
        db.session.commit()
    client.post(url + "/validate-email")
    form = {"status": "Unverified", "q": "@example.org", "count": "52"}
    page = client.post(monitor + "/start", data=form, follow_redirects=True)
    assert "Queued 52" in page.text and queue.call_count == 2
    assert "user0@example.org" in client.get(monitor + "?status=Queued").text
    client.post(monitor + "/start", data={"status":"", "q":"user", "count":"52"})
    assert queue.call_count == 2
    with client.application.app_context():
        for call in queue.call_args_list:
            tasks.validate_email_batch.run(*call.kwargs["args"])
        assert Contact.query.filter_by(email_status="Valid").count() == 53
        assert Contact.query.filter_by(email="outside@example.net").one().email_status == "Unverified"
    assert "Mail route available" in client.get(monitor + "?status=Valid").text


def test_bulk_monitor_handles_unavailable_queue(profile, monkeypatch):
    from kombu.exceptions import OperationalError
    client, url, single = profile
    queue = Mock(side_effect=OperationalError("offline"))
    monkeypatch.setattr(tasks.validate_email_batch, "apply_async", queue)
    monitor = "/s/settings/email-validation"
    response = client.post(monitor + "/start", data={"status": "", "q": "", "count": "1"})
    assert response.status_code == 303
    assert "Queue unavailable" in client.get(monitor + "?status=Inconclusive").text
    assert "test@example.org" not in client.get(monitor + "?status=Queued").text


def test_validation_snapshot_rejects_expansion_and_ignores_changed_address(profile, monkeypatch):
    client, url, single = profile
    queue = Mock()
    monkeypatch.setattr(tasks.validate_email_batch, "apply_async", queue)
    route = Mock(return_value=("Bounced", "Missing route"))
    monkeypatch.setattr(tasks, "check_route", route)
    path = "/s/settings/email-validation/start"
    form = {"status": "", "q": "example", "count": "1"}
    with client.application.app_context():
        db.session.add(Contact(email="new@example.org"))
        db.session.commit()
    client.post(path, data=form)
    queue.assert_not_called()
    client.post(path, data={**form, "q": "test@"})
    with client.application.app_context():
        contact = Contact.query.filter_by(email="test@example.org").one()
        save_contact({"email": "replaced@example.org"}, contact)
        tasks.validate_email_batch.run(*queue.call_args.kwargs["args"])
        route.assert_not_called()
        assert Contact.query.filter_by(email="replaced@example.org").one().email_status == "Unverified"
