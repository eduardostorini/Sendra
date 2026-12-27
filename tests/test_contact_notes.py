import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, ContactActivity, ContactNote, utcnow


@pytest.fixture
def profiles():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        first = Contact(first_name="Ada", email="ada@example.org", notes="Imported context")
        other = Contact(first_name="Jo", email="jo@example.org")
        archived = Contact(first_name="Lee", email="lee@example.org", deleted_at=utcnow())
        db.session.add_all([first, other, archived])
        db.session.commit()
        urls = ["/s/contacts/" + item.id for item in (first, other, archived)]
    return app.test_client(), *urls


def test_note_history_and_contact_isolation(profiles):
    client, path, other, _ = profiles
    assert "New note" in client.get(path).text
    for value in ["Called today", "Follow up\n<script>test</script>"]:
        response = client.post(path + "/notes", data={"body": value})
        assert response.status_code == 303
    detail = client.get(path).text
    assert detail.index("Note #1") < detail.index("Called today") < detail.index("Note #2")
    assert "Follow up\n&lt;script&gt;test&lt;/script&gt;" in detail
    assert "Imported context" in detail
    assert "Called today" not in client.get(other).text
    with client.application.app_context():
        assert ContactNote.query.count() == 2
        assert ContactActivity.query.filter_by(type="note_added").count() == 2


def test_note_validation_and_paging(profiles):
    client, path, _, archived = profiles
    for value in ("   ", "a" * 10001):
        client.post(path + "/notes", data={"body": value})
    client.post(archived + "/notes", data={"body":"Do not add"})
    for n in range(1, 12):
        client.post(path + "/notes", data={"body": f"Entry {n}"})
    latest = client.get(path).text
    assert "Note #11" in latest and "Note #1<" not in latest
    older = client.get(path + "?notes_page=2").text
    assert "Note #1<" in older and "Note #2<" not in older
    with client.application.app_context():
        assert ContactNote.query.count() == 11

