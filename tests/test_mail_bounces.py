from app.mail_bounces import reports
from email import policy
from email.parser import BytesParser

def parse(text):
    return reports(BytesParser(policy=policy.default).parsebytes(text.encode()))

def test_bounce_report():
    rows=parse("""From: Mailer-Daemon <mailer-daemon@example.org>
Content-Type: multipart/report; report-type=delivery-status; boundary=b

--b
Content-Type: text/plain

Failure
--b
Content-Type: message/delivery-status

Reporting-MTA: dns; example.org

Final-Recipient: rfc822; one@example.org
Status: 5.1.1
Action: failed
Diagnostic-Code: smtp; 550 unknown

Final-Recipient: rfc822; two@example.org
Status: 4.2.2
Action: delayed
Diagnostic-Code: smtp; 452 mailbox full

Final-Recipient: rfc822; three@example.org
Status: 2.0.0
Action: delivered

--b--
""")
    assert [(r["address"], r["kind"]) for r in rows] == [
        ("one@example.org","Hard bounce"), ("two@example.org","Soft bounce")]

def test_plain_report():
    assert not parse("From: a@example.org\n\n<user@example.org>: 550 Unknown")
    assert parse("From: postmaster@example.org\n\n<user@example.org>: 550 Unknown")[0]["code"]=="550"
    assert parse("From: postmaster@example.org\nX-Failed-Recipients: user@example.org\n\nFailed")[0]["kind"]=="Unclassified"
    assert not parse("From: postmaster@example.org\n\nNo delivery error\nFrom: someone\n<user@example.org>: 550 Unknown")

