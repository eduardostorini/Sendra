import re
from contextlib import nullcontext
from unittest.mock import MagicMock

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, ContactActivity
from app.modules.deals.models import Deal, DealEvent, Stage, Pipeline
from app.modules.drip.models import SendingAccount


def test_mail_box(monkeypatch):
    app = create_app(TestConfig)
    client = app.test_client()
    with app.app_context():
        db.create_all()
        person = Contact(first_name="Ana", email="ana@example.org", secondary_email="alias@example.org")
        deal = Deal(name="Proposta", stage=Stage(name="Novo", position=1, pipeline=Pipeline(name="Funil")))
        db.session.add_all([person, deal, Contact(email="other@example.org", workspace_id="other"),
                            SendingAccount(address="sales@example.org", sender="Sales", daily_limit=10,
                                           mail_settings={"imap_host": "example.org"})])
        db.session.commit()
        form = dict(contact=person.id, deal=deal.id)
    conn = MagicMock()
    conn.response.return_value = ("UIDVALIDITY", [b"1"])

    def query(command, *args):
        if command == "search":
            assert "UNSEEN" in args
            return "OK", [b"1 2 3"]
        assert command == "fetch" and "BODY.PEEK" in args[-1]
        return "OK", [(f"(UID {i} BODY[]".encode(), f"From: {name}@example.org\r\nSubject: test{i}\r\n{ref}\r\nHello <script>".encode())
                      for i, name, ref in [(1,"alias","References: <a@b>\r\n"),
                                           (2,"other","References: <a@b>\r\n"), (3,"ana","")]]
    conn.uid.side_effect = query
    monkeypatch.setattr("app.mail_box.inbox", lambda settings: nullcontext(conn))
    page = client.get("/s/mail-box")
    assert page.status_code == 200
    assert b"test1" in page.data and b"test2" not in page.data and b"test3" not in page.data
    url = "/s/mail-box?key=" + re.search(r"key=([a-f0-9]{64})", page.text)[1]
    assert b"Hello &lt;script&gt;" in client.get(url).data
    assert client.post(url, data=dict(form, deal=999)).status_code == 404
    for _ in range(2):
        assert client.post(url, data=form).status_code == 302
    with app.app_context():
        assert ContactActivity.query.filter_by(source="Mail Box").count() == DealEvent.query.count() == 1
        assert Deal.query.one().contacts[0].id == form["contact"]
