"""Message fields shared by API delivery providers."""
import base64


def extra_headers(message):
    return {name:str(value) for name,value in message.items()
               if name.lower().startswith(("x-", "list-")) or name.lower() in
               ("message-id", "references", "in-reply-to", "feedback-id")}


def attachments(message):
    for part in message.walk():
        if part.get_content_disposition() not in ("attachment", "inline"):
            continue
        attachment = dict(type=part.get_content_type(), disposition=part.get_content_disposition(),
                          filename=part.get_filename() or "image",
                          content=base64.b64encode(part.get_payload(decode=True)).decode())
        if part.get("Content-ID"):
            attachment["content_id"] = str(part["Content-ID"]).strip("<>")
        yield attachment
