from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact
from app.modules.emails.catalog import TEMPLATES
from app.modules.emails.models import EmailDraft, CampaignDelivery


def test_email_tracking():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        client = app.test_client()
        for scope in ("default", "other"):
            person = Contact(email=scope+"@example.org", workspace_id=scope)
            draft = EmailDraft(internal_name=scope+" newsletter", is_campaign=True,
                               workspace_id=scope, design=TEMPLATES["blank"]["design"])
            db.session.add_all([person,draft])
            db.session.flush()
            db.session.add(CampaignDelivery(campaign_id=draft.id, contact_id=person.id, address=person.email,
                status="Sent", revision=1, segment_id=1, batch="test", opened=True, clicked=True, bounced=False))
            if scope == "default":
                cid, did = person.id, draft.id
        db.session.commit()
        for tab in ("opens","clicks"):
            html=client.get("/s/email-tracking?tab="+tab).text
            assert "default newsletter" in html and "other newsletter" not in html
        assert "default newsletter" not in client.get("/s/email-tracking?tab=bounces").text
        assert "default newsletter" not in client.get("/s/email-tracking?q=missing").text
        assert client.get("/s/email-tracking?contact="+person.id).status_code == 404
        assert client.get(f"/s/email-tracking/{person.id}/{draft.id}/preview").status_code == 404
        preview=client.get(f"/s/email-tracking/{cid}/{did}/preview")
        assert preview.status_code == 200 and "sandbox" in preview.headers["Content-Security-Policy"]
        assert "Email Tracking" in client.get("/s/contacts/"+cid).text
