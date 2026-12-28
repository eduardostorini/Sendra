import pytest
from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact, ContactNote
from app.modules.deals.models import Deal, Pipeline


@pytest.fixture()
def client():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        yield app.test_client()


def pipeline(client, name):
    response = client.post("/s/deals/pipelines", data={
        "name": name, "currency": "BRL", "stage_id": ["", "", ""],
        "stage_name": ["Intro", "Proposal", "Signed"], "outcome": ["open", "open", "won"]
    }, follow_redirects=True)
    assert response.status_code == 200 and name in response.text
    return Pipeline.query.filter_by(name=name).one()


def test_dashboard_deal_funnel(client):
    sales = pipeline(client, "Sales")
    partner = pipeline(client, "Partner")
    partner.currency = "EUR"
    db.session.add_all([
        Deal(name="First", stage=sales.stages[0], amount=1000),
        Deal(name="Second", stage=sales.stages[0], amount=250),
        Deal(name="Won", stage=sales.stages[2], amount=625),
        Deal(name="Separate", stage=partner.stages[0], amount=99),
        Pipeline(name="Private pipeline", workspace_id="other"),
    ])
    db.session.commit()
    page = client.get("/s/dashboard").text.split('id="deal-funnel"')[1]
    assert page.index("Intro") < page.index("Proposal") < page.index("Signed")
    assert "2 deals" in page and "BRL 1,250.00" in page and "BRL 0.00" in page
    assert "BRL 625.00" in page and "width:50%" in page
    assert "Private pipeline" not in page and "EUR 99.00" not in page
    other = client.get(f"/s/dashboard?pipeline={partner.id}").text.split('id="deal-funnel"')[1]
    assert "EUR 99.00" in other and "BRL" not in other


def test_deal_contacts_notes_and_edit(client):
    assert client.get("/s/deals").status_code == 200
    sales = pipeline(client, "Sales")
    ada = Contact(first_name="Ada", email="ada@example.org", company_name="Acme", notes="Prior discussion")
    other = Contact(first_name="Joe", email="joe@example.org")
    hidden = Contact(workspace_id="other", email="hidden@example.org")
    db.session.add_all([ada, other, hidden])
    db.session.flush()
    db.session.add(ContactNote(contact_id=ada.id, body="Call on Friday"))
    db.session.commit()
    assert {row["id"] for row in client.get("/s/deals/contacts?q=example").json} == {ada.id, other.id}
    data = dict(name="Renewal", amount="1200.25", pipeline_id=sales.id, stage_id=sales.stages[0].id,
                contact_ids=[ada.id, other.id], owner="Sam", close_date="2027-05-01", description="Annual plan")
    assert client.post("/s/deals/new", data={**data, "contact_ids": [hidden.id]}).status_code == 400
    page = client.post("/s/deals/new", data=data, follow_redirects=True)
    assert page.status_code == 200
    for value in ["ada@example.org", "joe@example.org", "Prior discussion", "Call on Friday", "Annual plan"]:
        assert value in page.text
    deal = Deal.query.one()
    url = f"/s/deals/{deal.id}"
    assert "Renewal" in client.get(f"/s/contacts/{ada.id}").text
    assert "Renewal" in client.get("/s/deals?q=Acme").text
    board = client.get(f"/s/deals?pipeline={sales.id}").text
    assert 'name="owner"' not in board and "Owner · Sam" not in board
    page = client.post(url + "/notes", data={"body": "Follow up tomorrow"}, follow_redirects=True)
    assert "Follow up tomorrow" in page.text and ContactNote.query.count() == 1
    db.session.expire_all()
    data.update(revision=deal.revision, contact_ids=[other.id], name="New term")
    data.pop("owner")
    edited = client.post(url + "/edit", data=data, follow_redirects=True)
    db.session.refresh(deal)
    assert deal.owner == "Sam"
    assert "New term" in edited.text and "Call on Friday" not in edited.text
    assert "joe@example.org" in edited.text and "Follow up tomorrow" in edited.text


def test_move_and_manage_stages(client):
    sales = pipeline(client, "Sales")
    partner = pipeline(client, "Partners")
    initial, proposal, signed = sales.stages
    client.post("/s/deals/new", data=dict(name="Pilot", pipeline_id=sales.id, stage_id=initial.id, amount="42"))
    deal = Deal.query.one()
    url = f"/s/deals/{deal.id}"
    data = dict(stage_id=signed.id, revision=deal.revision)
    assert client.post(url + "/move", data={**data, "stage_id": partner.stages[0].id}).status_code == 404
    response = client.post(url + "/move", data=data, headers={"Accept": "application/json"})
    assert response.json["stage"] == signed.id
    assert client.post(url + "/move", data=data).status_code == 409
    db.session.expire_all()
    assert deal.stage == signed
    assert "Moved from Intro to Signed" in client.get(url).text
    assert "Pilot" not in client.get(f"/s/deals?pipeline={partner.id}").text
    settings = dict(name="Sales", revision=sales.revision, currency="BRL", stage_id=[proposal.id, ""],
                    stage_name=["Proposal", "Review"], outcome=["open", "open"])
    path = f"/s/deals/pipelines/{sales.id}"
    client.post(path, data=settings)
    db.session.expire_all()
    assert len(sales.stages) == 3
    settings.update(currency="EUR", stage_id=[signed.id, proposal.id, ""], stage_name=["Sold", "Proposal", "Review"],
                    outcome=["won", "open", "open"])
    board = client.post(path, data=settings, follow_redirects=True).text
    db.session.expire_all()
    assert sales.currency == "EUR" and partner.currency == "BRL"
    assert '<b class="tile-amount">EUR 42.00</b>' in board
    assert 'data-currency="EUR"' in board and "BRL 42.00" not in board
    assert [stage.name for stage in sales.stages] == ["Sold", "Proposal", "Review"]
    assert deal.stage.name == "Sold"
