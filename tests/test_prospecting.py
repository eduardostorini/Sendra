"""Exercise the real Flask, SQL and task boundaries with provider HTTP mocked in tests only."""

import io

import pytest
from openpyxl import load_workbook

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, Workspace, GlobalSuppression, utcnow
from app.modules.segments.models import Segment, Membership
from app.prospecting.provider import Prospeo, ProviderError, filters_for
from app.prospecting.models import Connection, Record, Run, Origin
from app.prospecting.registry import annotate

BASE = "/s/prospecting"
URL = BASE + "/api/"
SETTINGS = "/s/settings/integrations/prospeo"


def account(self):
    if self.secret == "invalid-token":
        raise ProviderError("invalid", "Chave inválida.", 401)
    return dict(plan="GROWTH", remaining=100, used=10, renewal="2030-01-01")


@pytest.fixture
def studio(monkeypatch):
    monkeypatch.setattr(Prospeo, "account", account)
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        client = app.test_client()
        result = client.post(SETTINGS, json=dict(action="save", key="test-api-key-0987", enabled=True))
        assert result.status_code == 200, result.text[:150]
        yield client


def search(client, filters=None):
    response = client.post(
        URL + "estimate",
        json=dict(operation="search", kind="person", filters=filters or {"title": dict(include=["CEO"])}),
    )
    assert response.status_code == 200, response.text[:190]
    return response.json


def approve(client, quote):
    result = client.post(
        URL + "confirm", json=dict(token=quote["token"], approved=True, max_cost=quote["amount"])
    )
    assert result.status_code in (200, 202), result.text[:190]
    info = result.json
    assert info["state"] == "completed", info
    data = client.get(URL + "jobs/" + info["id"] + "/results")
    assert data.status_code == 200, data.text[:190]
    return data.json["rows"], info


def sample(self, kind, filters, page):
    return (
        [
            dict(
                external="a" * 24,
                org="b" * 24,
                name="Iris Brand",
                linkedin="https://linkedin.com/in/iris-brand",
                company="Studio",
                domain="studio.org",
                title="CEO",
                email_status="VERIFIED",
            )
        ],
        dict(page=page, pages=2, total=26),
        1,
    )


def enrich(self, kind, items, mobile, verified):
    return [
        dict(
            email="iris@studio.org",
            email_status="VERIFIED",
            phone="+14155551234" if mobile else "",
            first="Iris",
            last="Brand",
            org="b" * 24,
            external="a" * 24,
        )
        for x in items
    ], len(items) * (10 if mobile else 1)


def test_navigation_actions_and_tenant(studio, monkeypatch):
    client = studio

    def deny(*args):
        pytest.fail("Page open must not call Prospeo")

    monkeypatch.setattr(Prospeo, "request", deny)
    for path in (SETTINGS, BASE, BASE + "/people", BASE + "/companies", BASE + "/credits"):
        result = client.get(path)
        assert result.status_code == 200
        assert "test-api-key" not in result.text
    home = client.get(BASE)
    assert '"tab": "people"' in home.text
    for tab in ("people", "companies", "credits"):
        assert f'href="{BASE}/{tab}"' in home.text
    for tab in ("overview", "lists", "saved", "enrichment", "history", "imports"):
        assert f'href="{BASE}/{tab}"' not in home.text
        assert client.get(f"{BASE}/{tab}").location == BASE + "/people"
    assert client.get(BASE + "/unknown").status_code == 404
    assert "/s/prospecting" in client.get("/s/contacts").text
    assert "test-api-key" not in Connection.query.one().secret
    assert client.get(URL + "overview").status_code == 200
    assert client.get(URL + "searches").json == []
    assert client.get(URL + "lists").json == []
    db.session.add(Workspace(id="second", name="Other"))
    db.session.commit()
    with client.session_transaction() as session:
        session["workspace_id"] = "second"
    assert client.get(BASE).status_code == 403
    assert "/s/prospecting" not in client.get("/s/contacts").text


def test_enrich_cache_lists_and_profile(studio, monkeypatch):
    client = studio
    monkeypatch.setattr(Prospeo, "search", sample)
    monkeypatch.setattr(Prospeo, "enrich", enrich)
    quote = search(client)
    assert quote["amount"] == 1
    rows, run = approve(client, quote)
    assert approve(client, quote)[1]["id"] == run["id"]
    assert search(client)["amount"] == 0
    assert not rows[0]["registered"]
    keys = [rows[0]["key"]]
    params = dict(keys=keys, operation="enrich", kind="person", reveal="both")
    quote = client.post(URL + "estimate", json=params).json
    assert quote["amount"] == 10
    assert (
        client.post(URL + "confirm", json=dict(token=quote["token"], max_cost=1, approved=True)).status_code
        == 400
    )
    rows, report = approve(client, quote)
    assert report["spent"] == 10
    assert rows[0]["email"] == "iris@studio.org" and rows[0]["phone"]
    assert client.post(URL + "estimate", json=params).json["amount"] == 0
    a, b = Segment(name="Standard"), Segment(name="Team")
    db.session.add_all([a, b])
    db.session.commit()
    data = dict(
        operation="import",
        kind="person",
        keys=[rows[0]["key"]],
        lists=[a.id, b.id],
        tags=["Demo"],
        verified=True,
    )
    result = client.post(URL + "estimate", json=data)
    assert result.status_code == 200, result.text[:92]
    _, run = approve(client, result.json)
    assert run["spent"] == 0
    assert Membership.query.count() == 2 and Contact.query.count() == 1
    c = Contact.query.one()
    assert c.company_name == "Studio" and c.tags[0].name == "Demo"
    assert Origin.query.one().contact_id == c.id
    assert client.get("/s/contacts/" + c.id).status_code == 200
    c.first_name = "Manual"
    db.session.commit()
    duplicate = client.post(URL + "estimate", json=data).json
    approve(client, duplicate)
    assert Membership.query.count() == 2 and Contact.query.count() == 1 and c.first_name == "Manual"
    assert sum(ev.cost for ev in Record.query.all()) == 11
    assert client.post(URL + "export", json=dict(keys=data["keys"], format="csv")).status_code == 200
    content = client.post(URL + "export", json=dict(keys=data["keys"], format="xlsx")).data
    assert len(list(load_workbook(io.BytesIO(content), read_only=True).active.values)) == 2
    assert client.post(SETTINGS, json={"action": "disconnect"}).status_code == 200
    assert client.get(BASE).status_code == 403
    assert Contact.query.count() == 1 and Membership.query.count() == 2


def test_invalid_key_and_zero_balance(studio, monkeypatch):
    client = studio
    assert client.post(SETTINGS, json=dict(action="save", key="invalid-token")).status_code == 401
    assert Connection.query.one().enabled
    monkeypatch.setattr(Prospeo, "account", lambda self: dict(plan="TRIAL", remaining=0, used=10))
    assert client.post(URL + "sync", json={}).status_code == 200
    assert client.get(BASE + "/people").status_code == 200
    quote = search(client)
    assert not quote["enough"]
    assert (
        client.post(URL + "confirm", json=dict(token=quote["token"], max_cost=1, approved=True)).status_code
        == 402
    )
    assert not Run.query.count()
    assert not Record.query.filter(Record.cost > 0).count()


def test_scope_local_rules_and_suppression(studio):
    client = studio
    db.session.add_all(
        [
            Contact(email="iris@studio.org", subscription_status="Unsubscribed"),
            Contact(
                email="xx@studio.org",
                company_name="Studio",
                company_domain="studio.org",
                linkedin="https://linkedin.com/in/from-crm",
            ),
            Contact(email="other@studio.org", workspace_id="other", mobile_phone="+12323456789"),
            GlobalSuppression(kind="domain", value="restricted.org"),
        ]
    )
    db.session.commit()
    hits = annotate(
        "default",
        [
            dict(email="iris@studio.org"),
            dict(email="tom@restricted.org"),
            dict(email="other@studio.org"),
            dict(email="iris@studio.org", linkedin="https://linkedin.com/in/from-crm"),
        ],
    )
    assert hits[0]["blocked"] and hits[1]["blocked"] and not hits[2]["registered"]
    assert hits[3]["conflict"]
    q = dict(title=dict(include=["CEO"], exclude=["Assistant"]), internal=dict(registered="no"))
    external = filters_for("person", q)
    assert "internal" not in external
    assert external["person_job_title"]["exclude"] == ["Assistant"]
    assert (
        client.post(
            URL + "interpret",
            json=dict(kind="person", text="CEOs de software no Brasil de 20 a 500 funcionários com email"),
        ).status_code
        == 200
    )
    assert not Record.query.filter(Record.cost > 0).count()


def test_bulk_and_upload(studio, monkeypatch):
    client = studio
    data = io.BytesIO(b"email\nana@org.org\nbob@org.org\n")
    info = client.post(URL + "upload", data={"kind": "person", "file": (data, "leads.csv")})
    assert info.status_code == 200 and info.json["total"] == 2, info.text[:85]

    def send(self, path, payload):
        assert path == "bulk-enrich-person"
        return dict(
            error=False,
            matched=[
                dict(
                    identifier="1",
                    person=dict(
                        full_name="B", email=dict(email="bob@org.org", revealed=True, status="VERIFIED")
                    ),
                )
            ],
            total_cost=1,
        )

    monkeypatch.setattr(Prospeo, "request", send)
    params = dict(file=info.json["file"], kind="person", operation="enrich", reveal="full")
    quote = client.post(URL + "estimate", json=params)
    assert quote.status_code == 200
    rows, run = approve(client, quote.json)
    assert run["spent"] == 1 and len(rows) == 2
    assert client.get(URL + "jobs/" + run["id"] + "/events").status_code == 200
    assert client.get(URL + "jobs/" + run["id"] + "/events").mimetype == "text/event-stream"


def test_schedule_requires_consent_and_never_exceeds_cap(studio, monkeypatch):
    from datetime import timedelta
    from app.prospecting.models import Search
    from app.prospecting.tasks import tick

    calls = []

    def page(self, kind, filters, page):
        calls.append(page)
        return sample(self, kind, filters, page)

    monkeypatch.setattr(Prospeo, "search", page)
    data = dict(
        kind="person", name="Equipe", filters={"title": {"include": ["CEO"]}}, frequency="daily", budget=3
    )
    assert studio.post(URL + "searches", json=data).status_code == 400
    assert not calls
    data["approved"] = True
    result = studio.post(URL + "searches", json=data)
    assert result.status_code == 200, result.text[:140]
    assert not calls
    item = Search.query.one()
    item.due = utcnow() - timedelta(minutes=2)
    db.session.commit()
    tick.run()
    tick.run()
    job = Run.query.one()
    assert (job.state, job.spent, calls) == ("completed", 2, [1, 2]), job.message
    assert Contact.query.count() == 0
    assert studio.get(URL + "jobs/" + job.id + "/results").json["total"] == 2


def test_prompt_review_does_not_spend(studio):
    text = (
        "Encontre CEOs, fundadores e diretores de marketing de empresas brasileiras de tecnologia, "
        "com 20 a 500 funcionários, localizadas em São Paulo, com e-mail profissional disponível "
        "que ainda não tenham sido abordados pela minha equipe comercial e sem bloqueio."
    )
    response = studio.post(URL + "interpret", json={"text": text, "kind": "person"})
    assert response.status_code == 200, response.text[:120]
    filters = response.json["filters"]
    assert {"CEO", "Founder", "Marketing Director"} <= set(filters["title"]["include"])
    assert filters["internal"]["sent"] == "no"
    assert filters["internal"]["blocked"] == "no"
    assert filters["staff"] == dict(min=20, max=500)
    assert "Brazil" in filters["hq"]["include"]
    assert "São Paulo" in filters["location"]["include"]
    assert filters["email"] == "VERIFIED"
    assert not Run.query.count()
    assert (
        studio.post(
            URL + "interpret",
            json={"text": "Empresas com baixa saturação e sem contato comercial", "kind": "company"},
        ).json["filters"]["internal"]["sent"]
        == "no"
    )


def test_disable_and_replacement_revoke_quotes(studio, monkeypatch):
    monkeypatch.setattr(Prospeo, "search", sample)
    before = search(studio)
    auth = dict(token=before["token"], approved=True, max_cost=before["amount"])
    assert studio.post(URL + "confirm", json={**auth, "approved": False}).status_code == 400
    assert studio.post(SETTINGS, json=dict(action="disable")).status_code == 200
    assert studio.post(URL + "confirm", json=auth).status_code == 403
    assert studio.post(SETTINGS, json=dict(action="save", enabled=True)).status_code == 200
    assert studio.post(URL + "confirm", json=auth).status_code == 400
    assert not Run.query.count()
    assert not Record.query.filter(Record.cost > 0).count()


def test_company_profile_search_and_draft_grants(studio, monkeypatch):
    monkeypatch.setattr(Prospeo, "search", sample)
    data = dict(kind="company", operation="search", filters={"company": {"include": ["Studio"]}})
    result = studio.post(URL + "estimate", json=data)
    assert result.status_code == 200, result.text[:130]
    rows, job = approve(studio, result.json)
    key = rows[0]["key"]
    before = job["spent"]
    detail = studio.post(URL + "details", json=dict(kind="company", keys=[key]))
    assert detail.status_code == 200, detail.text[:130]
    assert detail.json["extra"]["count"] == 0
    assert (
        studio.post(URL + "estimate", json=dict(kind="person", operation="import", keys=[key])).status_code
        == 400
    )
    assert Run.query.one().spent == before
    assert not Contact.query.count()


def test_denied_workspace_member(studio, monkeypatch):
    from app.prospecting import service

    monkeypatch.setattr(service, "rights", lambda *args: {"read"})
    assert studio.post(SETTINGS, json=dict(action="disconnect")).status_code == 403
    assert studio.get(BASE + "/people").status_code == 200
    assert (
        studio.post(
            URL + "estimate",
            json=dict(kind="person", operation="search", filters={"title": {"include": ["CEO"]}}),
        ).status_code
        == 403
    )
    assert studio.post(URL + "lists", json=dict(name="Bloqueada")).status_code == 403
    assert studio.post(URL + "export", json=dict(keys=[], kind="person", format="csv")).status_code == 403
    assert not Run.query.count()
