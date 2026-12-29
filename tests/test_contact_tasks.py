from datetime import timedelta

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, ContactTask, utcnow


def test_contact_tasks():
    app = create_app(TestConfig)
    client = app.test_client()
    with app.app_context():
        db.create_all()
        a = Contact(first_name="Phone only", phone="11999999999")
        b = Contact(first_name="Other")
        other = Contact(first_name="Private", workspace_id="elsewhere")
        db.session.add_all([a, b, other])
        db.session.commit()
        path = f"/s/contacts/{a.id}/tasks"
        today = utcnow().date()
        data = dict(body="Call tomorrow", due_date=(today+timedelta(days=1)).isoformat())
        assert client.post(f"/s/contacts/{other.id}/tasks", data=data).status_code == 404
        client.post(path, data=dict(body="  ", due_date=today.isoformat()))
        client.post(path, data=dict(body="Test", due_date="invalid"))
        assert not ContactTask.query.count()
        page = client.post(path, data=data, follow_redirects=True)
        assert page.status_code == 200 and "Call tomorrow" in page.text and "6 months" in page.text
        task = ContactTask.query.one()
        target = f"{path}/{task.id}"
        assert client.post(f"/s/contacts/{b.id}/tasks/{task.id}", data={"action":"delete"}).status_code == 404
        assert "Call tomorrow" not in client.get(f"/s/contacts/{b.id}").text
        for action in ("complete", "reopen"):
            assert client.post(target, data={"action":action}).status_code == 303
            assert bool(task.completed_at) == (action == "complete")
        due = today + timedelta(days=3)
        client.post(target, data=dict(action="edit", body="Check proposal", due_date=due.isoformat()))
        assert task.body == "Check proposal" and task.due_date == due
        client.post(target, data={"action":"delete"})
        assert not ContactTask.query.count()
