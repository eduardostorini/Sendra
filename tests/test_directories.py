import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.contacts.models import Contact


@pytest.fixture
def directory():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        for i, (company, country, city) in enumerate([
            ("Amber", "Brazil", "Recife"),
            ("Amber", "Brazil", "Recife"),
            ("Zinc", "Portugal", "Lisbon"),
            ("North", "Brazil", "Natal"),
        ]):
            db.session.add(Contact(first_name=f"Person{i}", email=f"user{i}@example.org",
                                   company_name=company, city=city, country=country))
        db.session.commit()
    return app.test_client()


@pytest.mark.parametrize("view,field", [("contacts", "company_name"), ("companies", "name")])
def test_directory_filters(directory, view, field):
    url = "/s/" + view
    response = directory.get(url + "/suggestions?field=" + field + "&country=Brazil")
    assert response.json == ["Amber", "North"]
    assert directory.get(url + "/suggestions?field=id").status_code == 400
    results = directory.get(url + "?country=Brazil&sort=" + field + "&direction=desc").text
    assert results.index("<b>North</b>") < results.index("<b>Amber</b>")
    assert "<b>Zinc</b>" not in results
    assert "direction=asc" in results
    assert directory.get(url + "?sort=__dict__").status_code == 200


def test_directory_flags(directory):
    for view in ("contacts", "companies"):
        page = directory.get("/s/" + view).text
        assert "🇧🇷</span> Brazil" in page
        assert "🇵🇹</span> Portugal" in page
    with directory.application.app_context():
        location = directory.application.jinja_env.get_template("partials/directory.html").module.location
        for name in ("Brasil", " BR ", "bra"):
            assert "🇧🇷" in location(name)
        assert location(None, "Recife") == "Recife"
        assert location("Unknown") == "Unknown"
        assert location(None) == "—"


def test_contact_segment_filter(directory):
    from app.modules.segments.models import Membership, Segment

    with directory.application.app_context():
        segment = Segment(name="Local leads")
        db.session.add_all([segment, Segment(name="Private list", workspace_id="other")])
        db.session.flush()
        for contact in Contact.query.filter_by(company_name="Amber"):
            db.session.add(Membership(segment_id=segment.id, contact_id=contact.id))
        db.session.commit()
        key = segment.id

    url = f"/s/contacts?segment_id={key}"
    page = directory.get(url + "&per_page=1").text
    assert f'value="{key}" selected>Local leads' in page
    assert "Private list" not in page and "Page 1 of 2" in page
    assert f"segment_id={key}&amp;per_page=1&amp;page=2" in page
    assert directory.get(f"/s/contacts/suggestions?field=city&segment_id={key}").json == ["Recife"]
    assert "No matching contacts" in directory.get(url + "&country=Portugal").text


def test_contact_autocomplete_and_pagination(directory):
    assert directory.get("/s/contacts/suggestions?field=city&country=bra&city=rec").json == ["Recife"]
    results = directory.get("/s/contacts?per_page=1&page=2&sort=first_name&direction=desc").text
    assert "Person2" in results and "page=3" in results and "page=2&amp;page=" not in results
    assert directory.get("/s/contacts/suggestions?field=location&location=Lis").json == ["Lisbon, Portugal"]


def test_numeric_company_sort_and_filter(directory):
    results = directory.get("/s/companies?sort=people&direction=desc").text
    assert results.index("<b>Amber</b>") < results.index("<b>North</b>")
    assert directory.get("/s/companies/suggestions?field=people").json == ["1", "2"]
    assert "<b>Amber</b>" not in directory.get("/s/companies?people=1").text
    assert directory.get("/s/companies/suggestions?field=country&tab=multiple").json == ["Brazil"]


def test_company_column_suggestions_and_exact_selection(directory):
    with directory.application.app_context():
        Contact.query.filter_by(company_name="Amber").update({"industry": "Software"})
        Contact.query.filter_by(company_name="Zinc").update({"industry": "Software Services"})
        db.session.commit()
    url = "/s/companies"
    assert directory.get(url + "/suggestions?field=industry&industry=soft").json == ["Software", "Software Services"]
    assert directory.get(url + "/suggestions?field=industry&people=2").json == ["Software"]
    page = directory.get(url + "?industry=Software&industry_exact=1").text
    assert "<b>Amber</b>" in page and "<b>Zinc</b>" not in page
    empty = directory.get(url + "?people=999").text
    assert 'data-column="industry"' in empty and 'data-column="people"' in empty

