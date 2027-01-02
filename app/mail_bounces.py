"""Extract failed recipients without inspecting attached original messages."""
import re
from email.utils import getaddresses

ADDRESS = re.compile(r"[^<>\s@,;]+@[^<>\s@,;]+\.[^<>\s@,;]+")
STATUS = re.compile(r"\b([245]\.\d{1,3}\.\d{1,3})\b")


def candidate(mail):
    return (mail.get_content_type() in ("multipart/report", "message/delivery-status")
            or bool(mail.get("X-Failed-Recipients"))
            or any(a.lower().split("@")[0] in ("mailer-daemon", "postmaster")
                   for _, a in getaddresses(mail.get_all("From", []))))


def classify(address, action, status, reason):
    address = address.strip().strip("<>").lower()
    action = action.strip().lower()
    if not ADDRESS.fullmatch(address) or len(address) > 320 or action not in ("", "failed", "delayed"):
        return
    match = STATUS.search(status) or STATUS.search(reason)
    code = match[1] if match else ""
    if code.startswith("2"):
        return
    smtp = re.search(r"\b([45]\d\d)\b", reason)
    if action == "delayed" or code.startswith("4") or code.endswith(".2.2") or (
            not code and smtp and smtp[1].startswith("4")):
        kind = "Soft bounce"
    elif code.startswith("5") or (smtp and smtp[1].startswith("5")):
        kind = "Hard bounce"
    else:
        kind = "Unclassified"
    return dict(address=address, kind=kind, code=code or (smtp[1] if smtp else ""),
                reason=" ".join(reason.split())[:600], delayed=action == "delayed")


def reports(mail):
    if not candidate(mail):
        return []
    parts = list(mail.iter_parts()) if mail.get_content_type() == "multipart/report" else [mail]
    blocks = [p for p in parts if p.get_content_type() == "message/delivery-status"]
    found = {}
    for part in blocks:
        for block in part.iter_parts():
            target = block.get("Final-Recipient") or block.get("Original-Recipient")
            if not target or not block.get("Action") and not block.get("Status"):
                continue
            row = classify(str(target).split(";")[-1], str(block.get("Action", "")),
                           str(block.get("Status", "")), str(block.get("Diagnostic-Code", "")))
            if row:
                found[row["address"]] = row
    if blocks:
        return list(found.values())

    # Some mailers send only a plain-text diagnostic. Never search quoted mail for addresses.
    part = mail.get_body(preferencelist=("plain",))
    text = ""
    if part:
        text = (part.get_payload(decode=True) or b"")[:12000].decode("utf-8", "replace")
        text = re.split(r"(?im)^(?:-+.*original message|From:|Original message follows)", text)[0]
    for _, address in getaddresses(mail.get_all("X-Failed-Recipients", [])):
        row = classify(address, "failed", "", "")
        if row:
            found[row["address"]] = row
    for match in re.finditer(r"(?im)^(?:<([^<>\s]+@[^<>\s]+)>:|Final-Recipient:\s*rfc822;\s*([^\s]+))([^\n]*(?:\n[ \t]+[^\n]*){0,5})", text):
        reason = match[3].strip()
        if not re.search(r"\b[45](?:\d\d|\.\d+\.\d+)\b", reason):
            continue
        row = classify(match[1] or match[2], "failed", "", reason)
        if row:
            found[row["address"]] = row
    return list(found.values())
