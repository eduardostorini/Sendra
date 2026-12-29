from threading import Barrier, Event, Lock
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
    from app.modules.contacts import validation_monitor as monitor
    cache = Mock()
    cache.set.return_value = True
    cache.mget.return_value = (None, None)
    monkeypatch.setattr(monitor, "broker", lambda: cache)

    def execute(*, args, **options):
        cache.get.return_value = args[-1].encode()
        monitor.prepare_validation.run(*args)
        cache.mget.return_value = (None, cache.eval.call_args.args[-1].encode())

    monkeypatch.setattr(monitor.prepare_validation, "apply_async", execute)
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


def test_parallel_batch_refills_slots_and_retries_only_timeouts(profile, monkeypatch):
    from celery.exceptions import Retry
    from flask import has_app_context
    from app.modules.contacts.models import ContactActivity

    client, _, _ = profile
    client.application.config["EMAIL_CHECK_THREADS"] = 3
    gate = Barrier(3, timeout=5)
    resumed = Event()
    lock = Lock()
    active = peak = 0
    calls = []

    def lookup(address):
        nonlocal active, peak
        assert not has_app_context()
        with lock:
            active += 1
            peak = max(peak, active)
            calls.append(address)
        try:
            index = int(address.split("@")[0])
            if index < 3:
                gate.wait()
            if index == 0:
                assert resumed.wait(5)
            if index == 3:
                resumed.set()
            if index == 2:
                raise dns.exception.Timeout()
            return "Valid", "OK"
        finally:
            with lock:
                active -= 1

    task = tasks.validate_email_batch
    retry = Mock(return_value=Retry())
    monkeypatch.setattr(task, "retry", retry)
    monkeypatch.setattr(tasks, "check_route", lookup)
    with client.application.app_context():
        ids = []
        for i in range(7):
            c = Contact(email=f"{i}@example.org")
            db.session.add(c)
            db.session.flush()
            event = ContactActivity(contact_id=c.id, type="email_validation", description="Queued",
                                    metadata_json={"state":"Queued", "email":c.email})
            db.session.add(event)
            db.session.flush()
            ids.append(event.id)
        db.session.commit()
        with pytest.raises(Retry):
            task.run(ids + [ids[1]])
        assert peak == 3 and len(calls) == 7 and resumed.is_set()
        assert retry.call_args.kwargs["args"] == ([ids[2]],)
        assert Contact.query.filter_by(email_status="Valid").count() == 6
        assert db.session.get(ContactActivity, ids[2]).metadata_json["state"] == "Queued"
        monkeypatch.setattr(tasks, "check_route", lambda _: ("Valid", "OK"))
        task.run([ids[2]])
        assert Contact.query.filter_by(email_status="Valid").count() == 7


def test_periodic_email_validation_only_queues_due_contacts(profile, monkeypatch):
    from datetime import timedelta
    from app.modules.contacts.models import ContactActivity, utcnow

    client, _, _ = profile
    queued = Mock()
    monkeypatch.setattr(tasks.validate_email_batch, "apply_async", queued)
    with client.application.app_context():
        schedule = client.application.config["CELERY"]["beat_schedule"]["validate-unverified-emails"]
        assert schedule["task"] == tasks.schedule_email_validation.name
        assert schedule["schedule"].minute == {0, 15, 30, 45}
        assert schedule["options"] == {"expires": 900, "queue": "imports"}
        db.session.add_all([
            Contact(email="outside@example.org", workspace_id="other"),
            Contact(email="done@example.org", email_status="Valid"),
            Contact(email="bounced@example.org", email_status="Bounced"),
            Contact(email="deleted@example.org", deleted_at=utcnow()),
        ])
        for name, state, age in [("queued", "Queued", 1), ("busy", "Checking", 1),
                                 ("retry", "Inconclusive", 1500), ("recent", "Inconclusive", 10),
                                 ("expired", "Checking", 5)]:
            contact = Contact(email=name + "@example.org")
            db.session.add(contact)
            db.session.flush()
            db.session.add(ContactActivity(contact_id=contact.id, type="email_validation",
                description=state, created_at=utcnow() - timedelta(minutes=age),
                metadata_json={"state": state, "email": contact.email}))
        db.session.commit()
        assert tasks.schedule_email_validation.run() == 4
        ids = [key for call in queued.call_args_list for key in call.kwargs["args"][0]]
        assert {db.session.get(ContactActivity, key).metadata_json["email"] for key in ids} == {
            "test@example.org", "outside@example.org", "retry@example.org", "expired@example.org"}
        assert tasks.schedule_email_validation.run() == 0
        assert queued.call_count == 2


def test_validation_tasks_use_dedicated_queue(profile):
    client, _, _ = profile
    routes = client.application.config["CELERY"]["task_routes"]
    assert routes[tasks.validate_contact_email.name] == {"queue": "validation"}
    assert routes[tasks.validate_email_batch.name] == {"queue": "validation"}
    assert routes[tasks.schedule_email_validation.name] == {"queue": "imports"}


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


def test_start_only_dispatches_one_background_request(profile, monkeypatch):
    from app.modules.contacts import validation_monitor as monitor
    client, _, _ = profile
    dispatch = Mock()
    monkeypatch.setattr(monitor.prepare_validation, "apply_async", dispatch)
    monkeypatch.setattr(monitor, "current_checks", Mock(side_effect=AssertionError("inline scan")))
    monitor.broker().set.side_effect = [True, True, False]
    for _ in range(2):
        response = client.post("/s/settings/email-validation/start",
                               data={"status": "Unverified", "q": "@example.org", "count": "234252"})
        assert response.status_code == 303
    dispatch.assert_called_once()
    assert dispatch.call_args.kwargs["args"][:4] == ("default", "Unverified", "@example.org", 234252)
