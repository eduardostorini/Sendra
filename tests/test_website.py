import json
import re
import uuid
from datetime import timedelta

from app.extensions import db
from app.modules.contacts.models import Contact, ContactActivity, Workspace, utcnow
from app.modules.website.models import PageView
from test_forms import client, publish, read_ticket


def install(client):
    page = client.get("/s/website-monitor")
    assert page.status_code == 200
    assert page.text.index("Website Monitor") < page.text.index('title="Reports"')
    return re.search(r'data-site="([^"]+)"', page.text)[1]


def test_monitor_https_behind_proxy(client):
    page = client.get("/s/website-monitor", base_url="http://app.sendra.lat").text
    assert 'src="https://app.sendra.lat/static/js/website-monitor.js"' in page
    token = re.search(r'data-site="([^"]+)"', page)[1]
    snippet = re.search(r'<pre id="wm-gtm"[^>]*>(.*?)</pre>', page, re.S)[1]
    tracker = f"https://app.sendra.lat/static/js/website-monitor.js?site={token}"
    assert snippet == f'&lt;script src="{tracker}"&gt;&lt;/script&gt;'
    assert f'injectScript("{tracker}", data.gtmOnSuccess, data.gtmOnFailure);' in page
    assert f'id="wm-permission" tabindex="0">{tracker}</pre>' in page
    assert 'data-copy="wm-gtm"' in page
    assert 'class="wm-warning"' not in page
    local = client.get("/s/website-monitor", base_url="http://localhost:17483").text
    assert 'src="http://localhost:17483/static/js/website-monitor.js"' in local


def visit(client, site, browser, **extra):
    payload = dict(visitor=browser, id=str(uuid.uuid4()), event="view", title="Example page",
                   url="https://shop.example.org/pricing?secret=private#cart", visible=True,
                   timezone="America/Sao_Paulo", referrer="https://search.test/?q=secret")
    return client.post(f"/website/{site}/view", content_type="text/plain",
                       headers={"Origin":"https://shop.example.org", "X-Geo-City":"Spoofed"},
                       data=json.dumps({**payload, **extra}))


def test_monitor_overview(client):
    token = install(client)
    visitor = str(uuid.uuid4())
    for _ in range(61):
        assert visit(client, token, visitor, device="Mobile", source="Newsletter").status_code == 204
    assert visit(client, token, str(uuid.uuid4()), device="Desktop").status_code == 204
    with client.application.app_context():
        older = PageView.query.order_by(PageView.created_at).first()
        older.created_at = utcnow() - timedelta(days=3)
        older.details = dict(older.details, city="Curitiba", country="BR")
        db.session.commit()
    url = "/s/website-monitor/overview"
    page = client.get(url).text
    assert "Curitiba" not in page and "Time zone · America/Sao Paulo" in page
    assert "Newsletter" in page and "search.test" in page and "secret" not in page
    assert "Mobile" in page and "Desktop" in page
    assert "60 · 98.4%" in page and "61 views" in page
    assert page.count('class="wm-slot"') == 24
    week = client.get(url + "?period=7d").text
    assert "Curitiba, BR" in week and week.count('class="wm-slot"') == 7
    assert "62 views" not in week and "61 · 98.4%" in week
    assert client.get(url + "?period=30d").text.count('class="wm-slot"') == 30
    assert "Time zone · America/Sao Paulo" in client.get("/s/website-monitor").text


def test_monitor_installation_and_presence(client):
    site = install(client)
    assert "Waiting for first visit" in client.get("/s/website-monitor").text
    browser, view = str(uuid.uuid4()), str(uuid.uuid4())
    assert visit(client, site, browser, url="https://other.test/").status_code == 400
    assert visit(client, site, browser, id=view, title="<script>bad()</script>").status_code == 204
    assert visit(client, site, browser, id=view).status_code == 204
    path = "/s/website-monitor/live"
    page = client.get(path).text
    assert "Live activity" in page and "&lt;script&gt;bad()" in page
    assert "America/Sao Paulo" in page and "Spoofed" not in page and "secret" not in page
    assert 'class="wm-online"' in page
    assert visit(client, site, browser, id=view, event="pulse", visible=False).status_code == 204
    assert 'class="wm-online"' not in client.get(path).text
    with client.application.app_context():
        row = PageView.query.one()
        assert row.url == "https://shop.example.org/pricing"
        row.visible, row.last_seen = True, utcnow() - timedelta(minutes=1)
        db.session.commit()
    assert 'class="wm-online"' not in client.get(path).text


def test_form_links_past_and_future_views_in_workspace(client):
    site = install(client)
    path = publish(client)["path"]
    browser = str(uuid.uuid4())
    with client.application.app_context():
        db.session.add(Workspace(id="other", name="Other"))
        db.session.commit()
    client.post("/s/settings/workspaces/switch", data={"workspace_id":"other"})
    other = install(client)
    assert site != other
    assert visit(client, site, browser).status_code == 204
    assert "Example page" not in client.get("/s/website-monitor/live").text
    assert visit(client, other, browser, title="Other site").status_code == 204
    data = dict(ticket=read_ticket(client.get(path)), answer_1="Camila", answer_2="camila@example.org",
                answer_4="One", _site=site, _visitor=browser, _origin="https://shop.example.org")
    assert client.post(path, data=dict(data, answer_1="")).status_code == 400
    with client.application.app_context():
        assert not PageView.query.filter(PageView.contact_id.isnot(None)).count()
    assert client.post(path, data=data).status_code == 303
    assert visit(client, site, browser, title="After submission").status_code == 204
    assert "Camila" not in client.get("/s/website-monitor/live").text
    client.post("/s/settings/workspaces/switch", data={"workspace_id":"default"})
    page = client.get("/s/website-monitor").text
    assert "Camila" in page and "Other site" not in page
    with client.application.app_context():
        contact = Contact.query.one()
        assert PageView.query.filter_by(contact_id=contact.id).count() == 2
        assert ContactActivity.query.filter_by(type="page_visited").count() == 2
        assert "Visited Example page" in client.get("/s/contacts/" + contact.id).text
