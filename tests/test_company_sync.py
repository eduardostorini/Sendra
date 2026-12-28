import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.company_sync import ignored_company_domain, synchronize_company_names
from app.modules.contacts.models import Contact, utcnow


def test_company_sync_uses_dedicated_worker_queue():
    route = TestConfig.CELERY["task_routes"]["app.modules.contacts.tasks.sync_company_names"]
    assert route == {"queue": "company-discovery"}


@pytest.fixture()
def client():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
    with app.test_client() as test_client:
        yield test_client


def test_settings_shows_latest_workspace_run(client):
    from app.modules.contacts.tasks import sync_company_names
    from app.modules.contacts.models import BackgroundJob

    page = "/s/settings/background-jobs"
    assert "Waiting for first run" in client.get(page).text
    with client.application.app_context():
        db.session.add_all([Contact(email="known@corp.test", company_name="Corp"),
                            Contact(email="new@corp.test"),
                            Contact(email="deleted@corp.test", deleted_at=utcnow()),
                            Contact(email="external@corp.test", workspace_id="other")])
        db.session.commit()
        assert sync_company_names.run()["updated"] == 1
        assert BackgroundJob.query.count() == 2
    html = client.get(page).text
    assert 'value="100"' in html and "2 / 2" in html and "Completed" in html
    assert "Company names filled</dt><dd>1" in html
    with client.application.app_context():
        assert sync_company_names.run()["updated"] == 0
        assert BackgroundJob.query.count() == 2
    assert "Company names filled</dt><dd>0" in client.get(page + "/company-sync").text


def test_failed_sync_is_visible(client, monkeypatch):
    from app.modules.contacts import company_sync

    def broken(*args):
        raise RuntimeError("failed lookup")

    with client.application.app_context():
        db.session.add(Contact(email="one@corp.test", company_name="Corp"))
        db.session.commit()
        monkeypatch.setattr(company_sync, "_contact_domain", broken)
        with pytest.raises(RuntimeError):
            synchronize_company_names()
    assert "Failed" in client.get("/s/settings/background-jobs/company-sync").text


def test_domain_editor_is_scoped_and_used_on_next_run(client):
    url = "/s/settings/background-jobs"
    save = url + "/ignored-domains"
    page = client.get(url).text
    assert "0-mail.com" in page and "gmail.com" in page and "zzz.pl" in page
    assert client.post(save, data={"domains": "GMAIL.COM\nMail.test. mail.test"}).status_code == 303
    assert client.post(save, data={"domains": "https://bad.test"}).status_code == 400
    assert "gmail.com\nmail.test</textarea>" in client.get(url).text
    assert "textarea" not in client.get(url + "/company-sync").text
    with client.application.app_context():
        for key in ("default", "other"):
            db.session.add_all([Contact(email="one@mx.mail.test", workspace_id=key, company_name="Example"),
                                Contact(email="two@mx.mail.test", workspace_id=key)])
        db.session.commit()
        assert synchronize_company_names() == (1, {"other"})
    client.post(save, data={"domains": "gmail.com"})
    with client.application.app_context():
        assert synchronize_company_names() == (1, {"default"})


def test_free_email_domains_and_subdomains_are_ignored():
    assert ignored_company_domain("gmail.com")
    assert ignored_company_domain("mail.outlook.com")
    assert ignored_company_domain("YAHOO.COM.BR.")
    assert not ignored_company_domain("empresa.com.br")


def test_sync_fills_only_missing_names_in_same_workspace(client):
    with client.application.app_context():
        db.session.add_all([
            Contact(email="known@acme.test", company_name="Acme"),
            Contact(email="other@acme.test"),
            Contact(email="fixed@acme.test", company_domain="acme.test", company_name="ACME Brasil"),
            Contact(email="personal@gmail.com", company_domain="gmail.com", company_name="Personal"),
            Contact(email="blank@gmail.com", company_domain="gmail.com"),
            Contact(email="outside@acme.test", company_domain="acme.test", workspace_id="other"),
        ])
        db.session.commit()

        changed, workspaces = synchronize_company_names()

        assert changed == 1
        assert workspaces == {"default"}
        assert Contact.query.filter_by(email="other@acme.test").one().company_name == "Acme"
        assert Contact.query.filter_by(email="fixed@acme.test").one().company_name == "ACME Brasil"
        assert Contact.query.filter_by(email="blank@gmail.com").one().company_name is None
        assert Contact.query.filter_by(email="outside@acme.test").one().company_name is None


def test_sync_uses_most_frequent_name_with_stable_tie_break(client):
    with client.application.app_context():
        db.session.add_all([
            Contact(email="1@corp.test", company_domain="corp.test", company_name="Corp Inc"),
            Contact(email="2@corp.test", company_domain="corp.test", company_name=" corp   inc "),
            Contact(email="3@corp.test", company_domain="corp.test", company_name="Other"),
            Contact(email="4@corp.test", company_domain="corp.test"),
        ])
        db.session.commit()
        synchronize_company_names()
        assert Contact.query.filter_by(email="4@corp.test").one().company_name == "Corp Inc"
