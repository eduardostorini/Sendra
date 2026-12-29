import io
from unittest.mock import patch

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db
from app.modules.deliverability import tasks
from app.modules.deliverability.checks import DNS
from app.modules.deliverability.models import Asset, Monitor, Run, Record
from app.modules.deliverability.routes import PAGES
from app.modules.deliverability.score import score


@pytest.fixture()
def client():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        yield app.test_client()
        db.session.remove()


base = "/s/deliverability"


def test_nav_and_reports(client):
    for key in ("integrations","api-keys","webhooks"):
        assert client.get("/s/settings/"+key).status_code==404
    assert client.get("/s/settings/sending-domains").location.endswith("/domains")
    assert client.get(base+"/settings").status_code == 404
    overview = client.get(base).text
    sidebar, menu = overview.split('id="settings-menu"', 1)
    assert 'href="/s/deliverability"' not in sidebar
    assert menu.index('href="/s/tracking"') < menu.index('href="/s/deliverability" aria-current="page"')
    for page in PAGES:
        response = client.get(base+"/"+page,follow_redirects=True)
        assert base+"/settings" not in response.text
        assert response.status_code==200 and 'id="dv"' in response.text
    for fmt, signature in (("csv",b"\xef\xbb\xbf"),("pdf",b"%PDF"),("xlsx",b"PK")):
        assert client.get(base+"/export/"+fmt).data.startswith(signature)


def test_scan_and_workspace(client):
    hidden = Asset(workspace_id="other",kind="domain",name="private.example.org",options={})
    db.session.add(hidden)
    db.session.commit()
    assert hidden.name not in client.get(base).text
    post = dict(workspace="default",page="domains",kind="domain",name="example.org",selectors="s1")
    assert client.post(base+"/action/asset",data=post).status_code==303
    assert client.post(base+"/action/delete",data=dict(post,id=hidden.id)).status_code==404
    with patch.object(tasks.verify,"delay") as mock:
        response = client.post(base+"/action/scan",data={"workspace":"default"})
        assert response.status_code==200
        workspace, key, ids = mock.call_args.args
        assert hidden.id not in ids
    with patch.object(DNS,"query",return_value=None):
        tasks.verify.run(workspace,key,ids)
    db.session.expire_all()
    run = db.session.get(Run,key)
    assert run.finished and run.done==run.total==1
    assert client.get(base+"/progress/"+key).data.startswith(b"data:")
    assert "private.example.org" not in client.get(base+"/history").text
    assert not (Asset.query.filter_by(workspace_id="default").one().result["checks"][0]["state"]=="pass")


def test_score_and_authorization(client):
    assert score({}, {}, {})["points"] is None
    results = {"example.org":{"checks":[{"key":"SPF","state":"pass"},{"key":"DKIM","state":"unknown"},
                                          {"key":"DMARC","state":"fail"}]}}
    rating = score(results,{}, {})
    assert rating["points"]==10 and rating["coverage"]==25
    assert rating["issues"][0]["gain"]==15
    for kind,name in (("ip","127.0.0.1"),("smtp","localhost"),("smtp","example.org")):
        client.post(base+"/action/asset",data=dict(workspace="default",kind=kind,name=name,authorized="on",port=25))
    assert not Asset.query.count()
    assert client.post(base+"/action/config",data=dict(workspace="default",interval=24,hook="https://127.0.0.1")).status_code==303
    assert not Monitor.query.count()


def test_dmarc(client):
    db.session.add(Asset(kind="domain",name="example.org",options={}))
    db.session.commit()
    raw = b"""<feedback><report_metadata><org_name>provider</org_name><report_id>123</report_id></report_metadata>
    <policy_published><domain>example.org</domain></policy_published>
    <record><row><source_ip>192.0.2.1</source_ip><count>3</count>
    <policy_evaluated><disposition>none</disposition><dkim>pass</dkim><spf>fail</spf></policy_evaluated>
    </row></record></feedback>"""
    for _ in range(2):
        client.post(base+"/action/dmarc", data={"workspace":"default","file":(io.BytesIO(raw),"report.xml")})
    assert Record.query.filter_by(kind="DMARC").one().data["count"]==3


def test_provider_data_and_reports(client):
    import json
    from app.modules.deliverability.models import Outcome
    from app.modules.deliverability.score import stats
    from app.modules.deliverability.integrations import import_events

    entry = Outcome(workspace_id="default", token="a"*32,domain="example.org",server="mail.example.org",
                    provider="Gmail",campaign="Campanha",state="sent",complaint=False)
    foreign = Outcome(workspace_id="other",token="b"*32,domain="example.org",server="smtp.other.org",
                      provider="Gmail",campaign="another",state="sent",complaint=False)
    db.session.add_all([entry,foreign])
    db.session.commit()
    assert stats([entry])["delivery_rate"] is None
    data = json.dumps([{"smtp-id":f"<sendra-{key}@example.org>","event":"delivered","ip":"8.8.4.4"}
                       for key in (entry.token,foreign.token)])
    import_events(data.encode(),"default")
    db.session.commit()
    assert entry.state=="accepted" and foreign.state=="sent" and foreign.ip is None
    assert stats([entry])["delivery_rate"]==100 and stats([entry])["bounce_rate"]==0
    assert stats([entry])["spam_rate"] is None
    for page in PAGES:
        response = client.get(base+"/"+page+"?domain=example.org&days=7",follow_redirects=True)
        assert response.status_code==200
        assert "smtp.other.org" not in response.text
    for typ in ("csv","pdf","xlsx"):
        assert client.get(base+"/export/"+typ+"?domain=example.org").status_code==200


def test_provider_imports(client):
    import json
    import pytest
    from app.modules.deliverability.connectors import provider_events, postmaster
    mid = "<sendra-"+"a"*32+"@example.org>"
    exported = [{"eventType":"Bounce","mail":{"headers":[{"name":"Message-ID","value":mid}]},
                 "bounce":{"bounceType":"Transient","bouncedRecipients":[{"diagnosticCode":"451 4.7.1 Wait"}]}},
                {"event-data":{"event":"complained","message":{"headers":{"message-id":mid}}}},
                {"event":"delivered","smtp-id":mid}]
    events = list(provider_events(json.dumps(exported)))
    assert [r["event"] for r in events]==["soft","complaint","accepted"]
    assert all(r["message_id"]==mid for r in events)
    with pytest.raises(ValueError):
        postmaster("default","outside.example.org","example-token")
    db.session.add(Asset(kind="domain",name="example.org",options={}))
    db.session.commit()
    result = dict(domainStats=[dict(date=dict(year=2026,month=1,day=1),metric="spf",value=dict(doubleValue=.986)),
                               dict(date=dict(year=2026,month=1,day=1),metric="spam",value=dict(doubleValue=0))])
    with patch("app.modules.deliverability.connectors.request_json",return_value=result) as api:
        assert postmaster("default","example.org","unit-only") == 1
        assert postmaster("default","example.org","unit-only") == 1
    assert api.call_args.args[0]=="gmailpostmastertools.googleapis.com"
    entry = Record.query.filter_by(kind="Postmaster").one()
    assert entry.data["spf"]==98.6 and entry.data["spam"]==0 and "dkim" not in entry.data
    assert "unit-only" not in client.get(base+"/reputation").text


def test_dnsbl_inconclusive_and_auth(client):
    from app.modules.deliverability.sources import blacklist
    from app.modules.deliverability.checks import spf
    from unittest.mock import Mock

    probe = Mock()
    probe.responses = {}
    assert blacklist(probe,"example.org","domain",None)["state"]=="unknown"
    probe.query.assert_not_called()
    for value in (None, ["127.255.255.254"],["127.255.255.255"],["127.0.0.0"],[]):
        probe.query.side_effect=[["127.0.0.2"], value]
        assert blacklist(probe,"8.8.4.4","ip","privatekey")["state"]=="unknown"
    probe.query.side_effect=[["127.0.0.2"],["127.0.0.2"]]
    assert blacklist(probe,"8.8.4.4","ip","privatekey")["state"]=="fail"
    records = {("example.org","TXT"):["v=spf1 mx -all"],("example.org","MX"):["10 mx.example.org"],
               ("mx.example.org","A"):["8.8.8.8"]}
    probe.query.side_effect=lambda host,rr="TXT":records.get((host,rr))
    assert spf(probe,"example.org","8.8.8.8")["state"]=="pass"
    assert spf(probe,"example.org","8.8.4.4")["state"]=="fail"


def test_smtp_sample_and_alerts(client):
    from app.modules.deliverability.inspectors import sample
    from app.modules.deliverability.telemetry import explain
    raw = b"From: <test@example.org>\r\nSubject: test\r\n\r\nHello\r\n"
    records = sample(raw,"example.org")
    assert any(c["key"]=="DKIM" and c["state"]=="fail" for c in records)
    assert any(c["key"]=="List-Unsubscribe-Post" and c["state"]=="fail" for c in records)
    assert len({explain(r)[0] for r in ("550 5.1.1","552 5.2.2","550 5.7.1","451 4.7.1","421")})==5
    ip = Asset(kind="ip",name="8.8.4.4",options={},result={})
    db.session.add(ip)
    db.session.commit()
    for state in ("fail","unknown","pass"):
        item=dict(key="Blacklists",source="ZEN",value=state,state=state,action="Conferir")
        result=dict(checks=[item])
        list(tasks.changes(ip,result))
        if state=="unknown":
            assert item["listed_since"]
        ip.result = result
        db.session.commit()
    assert item.get("cleared")
    assert not Record.query.filter_by(kind="Alerta",active=True).filter(Record.subject.contains("listado")).count()

