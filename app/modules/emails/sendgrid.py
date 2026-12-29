"""Send an already-rendered Sendra message through SendGrid Mail Send v3."""
import json
from email import policy
from email.parser import BytesParser
from http.client import HTTPSConnection

from .mailbox import password
from .mime import attachments, extra_headers


class SendGridError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__({
            400: "O SendGrid recusou o conteúdo. Confira o remetente e o destinatário.",
            401: "Chave de API do SendGrid inválida ou revogada.",
            403: "Verifique a permissão Mail Send e a identidade do remetente no SendGrid.",
            429: "Limite do SendGrid atingido. Tente novamente mais tarde.",
        }.get(status, "O SendGrid não aceitou o envio. Tente novamente mais tarde."))


def address(value):
    result = {"email":value.addr_spec}
    if value.display_name:
        result["name"] = value.display_name
    return result


def payload(raw):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    recipients = {}
    for field in ("To", "Cc", "Bcc"):
        if field in message:
            recipients[field.lower()] = [address(item) for item in message[field].addresses]
    data = {
        "from": address(message["From"].addresses[0]),
        "personalizations": [recipients],
        "subject": str(message["Subject"]),
        "content": [],
        # Keep Sendra's tracking URLs and opt-out text intact.
        "tracking_settings": {"click_tracking":{"enable":False}, "open_tracking":{"enable":False},
                              "subscription_tracking":{"enable":False}},
    }
    if "Reply-To" in message:
        data["reply_to"] = address(message["Reply-To"].addresses[0])
    headers = extra_headers(message)
    if headers:
        data["headers"] = headers
    for mime in ("plain", "html"):
        body = message.get_body((mime,))
        if body is not None:
            data["content"].append({"type":"text/" + mime, "value":body.get_content()})
    files = list(attachments(message))
    if files:
        data["attachments"] = files
    return data


def send(raw, settings):
    key = password(settings, "sendgrid")
    body = json.dumps(payload(raw)).encode()
    client = HTTPSConnection("api.sendgrid.com", timeout=20)
    try:
        client.request("POST", "/v3/mail/send", body=body,
                       headers={"Authorization":"Bearer " + key, "Content-Type":"application/json"})
        response = client.getresponse()
        if response.status != 202:
            raise SendGridError(response.status)
    finally:
        client.close()
