import csv
import io
from datetime import timedelta

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.deliverability.models import Outcome, now
from app.modules.contacts.models import Contact
from app.modules.emails.models import CampaignDelivery, EmailDraft


def test_reports():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        client = app.test_client()
        assert "No sends recorded" in client.get("/s/reports").text
        draft = EmailDraft(internal_name="Promo", is_campaign=True, design={})
        person = Contact(email="one@example.org")
        db.session.add_all([draft, person])
        db.session.flush()
        db.session.add(CampaignDelivery(campaign_id=draft.id, contact_id=person.id, address=person.email,
            status="Sent", revision=1, segment_id=1, batch="batch", token="one", opened=True, clicked=False))
        for key, state, age, domain, workspace in [
            ("one", "sent", 0, "a.org", "default"), ("two", "accepted", 0, "a.org", "default"),
            ("three", "hard", 1, "b.org", "default"), ("four", "pending", 9, "a.org", "default"),
            ("five", "sent", 0, "private.org", "other"),
        ]:
            db.session.add(Outcome(token=key, state=state, domain=domain, workspace_id=workspace,
                server="smtp", provider="Example", campaign="=Promo", created=now()-timedelta(days=age)))
        db.session.commit()
        page = client.get("/s/reports?days=7").text
        assert "100.0%" in page and "0.0%" in page and "private.org" not in page
        assert 'href="/s/reports"' in page
        export = client.get("/s/reports?days=7&export=csv")
        rows = list(csv.reader(io.StringIO(export.text)))
        assert rows[1] == ["'=Promo", "3", "2", "0", "1", "0", "1", "1", "0", "1", "0", "0"]
        filtered = client.get("/s/reports?days=30&domain=a.org&export=csv")
        assert list(csv.reader(io.StringIO(filtered.text)))[1][1:5] == ["3", "2", "1", "0"]


def test_report_catalog():
    from app.reports import REPORTS
    from app.modules.deals.models import Deal, Stage, Pipeline

    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        client = app.test_client()
        people = [Contact(email=f"{i}@example.org", lead_source="Newsletter", city="Recife") for i in range(2)]
        stage = Stage(name="Won", outcome="won", position=1, pipeline=Pipeline(name="Sales"))
        db.session.add_all([Deal(name="Order", stage=stage, amount=125, contacts=people),
                            Contact(workspace_id="other", city="PrivateCity"),
                            Contact(deleted_at=now(), city="DeletedCity")])
        db.session.commit()
        for key in REPORTS:
            response = client.get("/s/reports", query_string={"view": key})
            assert response.status_code == 200
            assert REPORTS[key] in response.text
            assert 'report-tree' not in response.text
            tabs = response.text.split('<nav class="rp-nav"')[1].split('</nav>')[0]
            assert tabs.count('<a ') == len(REPORTS) - 1
            assert 'view=ecommerce' not in tabs
            if key != "ecommerce":
                assert f'view={key}&amp;days=30" aria-current="page"' in tabs
        locations = client.get("/s/reports?view=locations&export=csv").text
        assert "Recife,2" in locations and "PrivateCity" not in locations and "DeletedCity" not in locations
        assert "Newsletter,USD,1,125.00" in client.get("/s/reports?view=revenue&export=csv").text


def test_latest_campaign_chart():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        client = app.test_client()
        draft = EmailDraft(internal_name="Latest sent", is_campaign=True, design={})
        db.session.add(draft)
        for i in range(4):
            person = Contact(email=f"recipient{i}@example.org")
            db.session.add(person)
            db.session.flush()
            db.session.add(CampaignDelivery(campaign_id=draft.id, contact_id=person.id, address=person.email,
                status="Sent", revision=1, segment_id=1, batch="test", bounced=i==3, opened=i<2, clicked=i==0))
        db.session.commit()
        page = client.get("/s/campaigns").text
        chart = page.split('class="latest-mail"')[1].split('</section>')[0]
        assert "Latest sent" in chart
        assert all(f">{rate}%</span>" in chart for rate in (75, 67, 50))
        assert 'class="latest-mail"' not in client.get("/s/emails").text
