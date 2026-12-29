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
