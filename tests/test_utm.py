from email import policy
from email.parser import BytesParser
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact
from app.modules.emails.catalog import THEME, BLOCKS
from app.modules.emails.message import message_file
from app.modules.emails.models import EmailDraft
from app.utm import parameters, tag, FIELDS, CHANNELS


def test_utm_preferences_and_delivery():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        client = app.test_client()
        page = client.get("/s/settings/utm-tracking")
        assert page.status_code == 200 and b"utm_campaign" in page.data
        form = {f"{ch}_{k}": v for ch in CHANNELS for k,v in FIELDS.items()}
        form.update(dict.fromkeys(FIELDS, "on"))
        form["enabled"] = "on"
        assert client.post("/s/settings/utm-tracking", data=form).status_code == 303
        url = "https://example.org/deals?a=1&a=2&utm_source=old#plans"
        draft = EmailDraft(is_campaign=True, internal_name="Summer & Fall", subject="Hello {first_name}",
                           from_address="sender@example.org", design=dict(theme=THEME, blocks=[
                               dict(BLOCKS["button"], kind="button", url=url)]))
        person = Contact(email="person@example.org", first_name="Alex")
        db.session.add_all([person,draft])
        db.session.commit()
        flow = SimpleNamespace(workspace_id="default", name="Welcome", id=32)
        for automation, channel in [(None,"broadcast"),(flow,"automation")]:
            raw = message_file(draft,person,automation=automation)
            mail = BytesParser(policy=policy.default).parsebytes(raw)
            target = urlsplit(mail.get_body(("plain",)).get_content().strip().splitlines()[-1])
            assert target.fragment == "plans"
            assert parse_qs(target.query) == dict(a=["1","2"],utm_medium=[channel],utm_source=["email"],
                utm_content=[str(flow.id if automation else draft.id)],utm_term=["Hello"],
                utm_campaign=["Welcome" if automation else "Summer & Fall"])
            assert "utm_medium="+channel in mail.get_body(("html",)).get_content()
            assert draft.design["blocks"][0]["url"] == url
        assert not parameters("default","sequence","Test",3,"Subject","off")
        assert len(parameters("other","sequence","Test",3,"Subject")) == 2
        del form["enabled"]
        client.post("/s/settings/utm-tracking",data=form)
        assert not parameters("default","sequence","Test",3,"Subject")
        assert parameters("default","sequence","Test",3,"Subject","on")["utm_medium"] == "sequence"
        assert tag("mailto:a@example.org",{"utm_source":"email"}) == "mailto:a@example.org"
        form["broadcast_source"]="contact.email"
        assert client.post("/s/settings/utm-tracking",data=form).status_code == 400


def test_email_overrides():
    from app.modules.emails.routes import populate
    from app.modules.drip.routes import validate_steps
    from app.utm import tag_html

    app = create_app(TestConfig)
    with app.test_request_context():
        db.create_all()
        draft = EmailDraft()
        data = dict(internal_name="Example", design=dict(theme=THEME, blocks=[]), utm_mode="off")
        populate(draft, data)
        assert draft.design["utm_mode"] == "off"
        populate(draft, dict(data, design=draft.design, utm_mode="default"))
        assert "utm_mode" not in draft.design
        steps = validate_steps([dict(day=1, subject="Example", body="Hello", utm_mode="on")])
        assert steps[0]["utm_mode"] == "on"
        link = '<a href="https://example.org/?x=5&amp;y=8#ok">Read</a>'
        assert "x=5&amp;y=8&amp;utm_medium=sequence#ok" in tag_html(link, {"utm_medium":"sequence"})
