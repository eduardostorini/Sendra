"""Deliver a rendered Sendra message using Resend's email API."""
import json
from email import policy
from email.parser import BytesParser
from http.client import HTTPSConnection

from .mailbox import password
from .mime import attachments, extra_headers


class ResendError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__({
            400: "O Resend recusou a mensagem. Confira o remetente e o destinatário.",
            401: "Confira a chave de API do Resend.",
            403: "Confira a chave de API e a verificação do domínio do remetente no Resend.",
            422: "Confira o conteúdo da mensagem e os endereços de e-mail no Resend.",
            429: "Limite de envio do Resend atingido. Tente novamente mais tarde.",
        }.get(status, "O Resend recusou o envio. Tente novamente mais tarde."))


def payload(raw):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    data = {"from": str(message["From"]), "subject": str(message["Subject"])}
    for field in ("To", "Cc", "Bcc"):
        if field in message:
            data[field.lower()] = [item.addr_spec for item in message[field].addresses]
    if "Reply-To" in message:
        data["reply_to"] = message["Reply-To"].addresses[0].addr_spec
    for mime, field in (("plain", "text"), ("html", "html")):
        body = message.get_body((mime,))
        if body is not None:
            data[field] = body.get_content()
    headers = extra_headers(message)
    if headers:
        data["headers"] = headers
    for file in attachments(message):
        file["content_type"] = file.pop("type")
        del file["disposition"]
        data.setdefault("attachments", []).append(file)
    return data


def send(raw, settings):
    key = password(settings, "resend")
    body = json.dumps(payload(raw)).encode()
    client = HTTPSConnection("api.resend.com", timeout=20)
    try:
        client.request("POST", "/emails", body=body, headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "User-Agent": "Sendra/1.0",
        })
        response = client.getresponse()
        if not 200 <= response.status < 300:
            raise ResendError(response.status)
    finally:
        client.close()
