"""Read only IMAP reply headers for enrollments awaiting a follow-up."""
import imaplib
import re
import ssl
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesHeaderParser
from email.utils import parseaddr

from flask import current_app

from app.extensions import db
from ..emails.mailbox import password, public_socket
from .models import SendingAccount, Sequence, Enrollment


class Mailbox(imaplib.IMAP4):
    def __init__(self, settings):
        self.implicit = settings["imap_security"] == "ssl"
        self.context = ssl.create_default_context()
        super().__init__(settings["imap_host"], settings["imap_port"], timeout=12)

    def _create_socket(self, timeout):
        sock = public_socket(self.host, self.port, timeout)
        if self.implicit:
            return self.context.wrap_socket(sock, server_hostname=self.host)
        return sock


@contextmanager
def inbox(settings):
    conn = Mailbox(settings)
    try:
        if not conn.implicit:
            conn.starttls(ssl_context=conn.context)
        conn.login(settings["imap_username"], password(settings, "imap"))
        if conn.select("INBOX", readonly=True)[0] != "OK":
            raise ValueError("Não foi possível abrir a caixa de entrada.")
        yield conn
    finally:
        conn.logout()


def read_replies(settings, since, automatic=None):
    headers = "(BODY.PEEK[HEADER.FIELDS (FROM REFERENCES IN-REPLY-TO AUTO-SUBMITTED)])"
    with inbox(settings) as conn:
        status, result = conn.uid("search", None, "SINCE", since.strftime("%d-%b-%Y"))
        if status != "OK":
            raise ValueError("IMAP search failed")
        keys = result[0].split()
        for i in range(0, len(keys), 100):
            status, rows = conn.uid("fetch", b",".join(keys[i:i+100]), headers)
            if status != "OK":
                raise ValueError("IMAP fetch failed")
            for row in rows:
                if not isinstance(row, tuple) or not isinstance(row[1], bytes):
                    continue
                mail = BytesHeaderParser(policy=policy.default).parsebytes(row[1])
                kind = str(mail.get("Auto-Submitted", "no")).split(";")[0].strip().lower()
                if kind != "no" and (kind != "auto-replied" or automatic is None):
                    continue
                address = parseaddr(str(mail.get("From", "")))[1].lower()
                refs = str(mail.get("In-Reply-To", "")) + " " + str(mail.get("References", ""))
                for message_id in re.findall(r"<[^<>\s]+>", refs):
                    if kind == "auto-replied":
                        automatic.add((address, message_id))
                    else:
                        yield address, message_id


def sync_replies():
    pending = (db.session.query(Enrollment).join(Sequence, Sequence.id == Enrollment.sequence_id)
               .filter(Sequence.status == "Active",
                       Sequence.audience["stop_on_reply"].as_boolean().is_not(False),
                       Enrollment.status.in_(("Pending", "Paused")), Enrollment.step > 0))
    blocked = []
    for account in SendingAccount.available():
        settings = account.mail_settings or {}
        if not settings.get("imap_host"):
            continue
        mailbox_id = account.id
        jobs = pending.filter(Sequence.account_id == mailbox_id)
        if not jobs.first():
            continue
        try:
            now = datetime.now(timezone.utc)
            last = datetime.fromisoformat(settings["imap_checked"]) if settings.get("imap_checked") else None
            since = last - timedelta(days=1) if last else now - timedelta(days=30)
            index = {}
            for job in jobs:
                thread = job.thread or {}
                for mid in [*thread.get("sent_ids", []), *thread.get("references", []), thread.get("id")]:
                    if mid:
                        index[(job.address.lower(), mid)] = (job.sequence_id, job.contact_id)
            db.session.rollback()
            automatic = set()
            replies = {index[pair] for pair in read_replies(settings, since, automatic) if pair in index}
            current = SendingAccount.query.filter_by(id=mailbox_id).with_for_update().one()
            if current.mail_settings != settings:
                db.session.rollback()
                blocked.append(mailbox_id)
                continue
            from ..contacts.engagement import record_auto_reply
            for cid in {index[pair][1] for pair in automatic if pair in index}:
                record_auto_reply(cid)
            for sequence_id, contact_id in replies:
                from app.saturation import feedback
                sequence = db.session.get(Sequence, sequence_id, populate_existing=True)
                if not sequence or not sequence.stop_on_reply or sequence.status != "Active":
                    continue
                changed = Enrollment.query.filter_by(sequence_id=sequence_id, contact_id=contact_id).filter(
                    Enrollment.status.in_(("Pending", "Paused"))
                ).update({"status": "Replied", "finished_at": now})
                if changed:
                    feedback(contact_id, "reply", f"drip:{sequence_id}")
            current.mail_settings = {**settings, "imap_checked":now.isoformat()}
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            current_app.logger.warning("IMAP account %s: %s", mailbox_id, type(exc).__name__)
            blocked.append(mailbox_id)
    return blocked
