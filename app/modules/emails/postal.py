"""Send rendered MIME messages through a self-hosted Postal server."""
import base64
import json
from email import policy
from email.parser import BytesParser
from http.client import HTTPSConnection

from .mailbox import password, public_socket


class PostalError(Exception):
    pass


class PostalConnection(HTTPSConnection):
    def connect(self):
        sock = public_socket(self.host, self.port, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def payload(raw):
    message = BytesParser(policy=policy.default).parsebytes(raw)
    recipients = [address.addr_spec for field in ("To", "Cc", "Bcc")
                  for header in message.get_all(field, []) for address in header.addresses]
    del message["Bcc"]
    return {
        "mail_from": message["From"].addresses[0].addr_spec,
        "rcpt_to": recipients,
        "data": base64.b64encode(message.as_bytes(policy=policy.SMTP)).decode(),
    }


def send(raw, settings):
    key = password(settings, "postal")
    body = json.dumps(payload(raw)).encode()
    client = PostalConnection(settings["postal_host"], timeout=20)
    try:
        client.request("POST", "/api/v1/send/raw", body=body, headers={
            "X-Server-API-Key": key,
            "Content-Type": "application/json",
            "User-Agent": "Sendra/1.0",
        })
        response = client.getresponse()
        if response.status in (401, 403):
            raise PostalError("Confira a chave de API e as permissões de envio do Postal.")
        if response.status != 200:
            raise PostalError("O Postal recusou o envio. Confira o servidor e o domínio do remetente.")
        try:
            result = json.loads(response.read(65536))
        except ValueError:
            raise PostalError("Resposta inválida. Confira o endereço do servidor Postal.") from None
        if not isinstance(result, dict) or result.get("status") != "success":
            raise PostalError("Confira a chave de API, o remetente e o destinatário no Postal.")
    finally:
        client.close()
