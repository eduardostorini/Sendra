"""Public, cookie-independent form installation and response capture."""
import json
import re
import secrets
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.exc import IntegrityError

from app.extensions import csrf, db, workspace_key
from ..contacts.models import Contact, ContactActivity
from ..contacts.services import save_contact
from ..contacts.validators import normalize_email
from ..segments.models import Segment, Membership
from .models import FormSubmission, PublishedForm


public_forms = Blueprint("public_forms", __name__, url_prefix="/f", template_folder="templates")
CONTACT_KEYS = {"first_name", "last_name", "company_name", "industry", "email", "phone", "mobile_phone",
                "job_title", "department", "website", "city", "state", "country"}
TYPES = {"text", "tel", "email", "url", "textarea", "number", "date", "datetime-local", "country",
         "select", "radio", "checkbox", "range", "rating", "description", "hidden", "page", "company", "captcha"}
COUNTRIES = sorted(names[0] for names in json.loads(
    (Path(__file__).resolve().parents[2] / "countries.json").read_text(encoding="utf-8")
).values())


def web_url(value):
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or "\\" in value or any(c.isspace() for c in value)):
        raise ValueError("Enter a complete HTTP or HTTPS URL.")
    return value


def string(data, key, limit=500):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise ValueError(f"Invalid or oversized {key}.")
    return value.strip()


def manual_list(key):
    if not key:
        return None
    if not re.fullmatch("[0-9]{1,9}", key):
        raise ValueError("Invalid contact list.")
    segment = Segment.query.filter_by(id=int(key), workspace_id=workspace_key(), status="Ready").first()
    if not segment or segment.dynamic:
        raise ValueError("Select a ready manual list or choose no list.")
    return segment


def validate_definition(data):
    if not isinstance(data, dict):
        raise ValueError("Invalid form.")
    name = string(data, "name", 120)
    fields = data.get("selectedFields")
    if not name:
        raise ValueError("Enter a form name before publishing.")
    if not isinstance(fields, list) or not 1 <= len(fields) <= 80:
        raise ValueError("Add between 1 and 80 fields before publishing.")
    if data.get("selectedActions"):
        raise ValueError("Remove submit actions before publishing. Website forms save responses and contacts only.")
    target = string(data, "emailListId", 10)
    manual_list(target)
    mode = string(data, "submit") or "message"
    if mode not in {"message", "hide", "redirect", "remain"}:
        raise ValueError("Choose a valid confirmation action.")
    style = string(data, "style")
    css = string(data, "customCss", 2000) if style == "custom" else ""
    if css and not re.fullmatch(r"[\w\s:#;.,%() -]+", css):
        raise ValueError("Use simple CSS declarations only.")
    if not isinstance(fields[0], dict) or not isinstance(fields[-1], dict):
        raise ValueError("Invalid form fields.")
    mapped = set()
    result = []
    for index, field in enumerate(fields, 1):
        if not isinstance(field, dict):
            raise ValueError("Invalid form field.")
        kind = string(field, "inputType")
        if kind not in TYPES:
            raise ValueError(f"Field {index}: remove unsupported fields (file, password or raw HTML) before publishing.")
        key = string(field, "contactKey") or ("email" if kind == "email" else "")
        if key and (key not in CONTACT_KEYS or key in mapped):
            raise ValueError("Use each contact field only once, including email.")
        if key:
            mapped.add(key)
        label = string(field, "label", 180) or string(field, "name", 180) or f"Field {index}"
        options = string(field, "options", 8000)
        if kind in {"checkbox", "radio", "select"} and not options:
            raise ValueError(f"Add options for {label}.")
        low, high = field.get("min", 0), field.get("max", 100)
        if kind in {"number", "range"} and (type(low) not in (float, int) or type(high) not in (float, int)
                                             or not -10**15 <= low <= high <= 10**15):
            raise ValueError(f"Check the minimum and maximum for {label}.")
        if kind == "page" and (not result or result[-1]["inputType"] == "page" or index == len(fields)):
            raise ValueError("Add fields before and after each page break.")
        result.append(dict(id=index, inputType=kind, contactKey=key, label=label, name=string(field, "name", 180),
                           placeholder=string(field, "placeholder", 4000), help=string(field, "help", 500),
                           icon=string(field, "icon", 64), options=options, min=low, max=high,
                           required=bool(field.get("required")) or key == "email"))
    if not any(f["inputType"] not in {"page", "description", "hidden", "captcha"} for f in result):
        raise ValueError("Add a response field first.")
    if target and "email" not in mapped:
        raise ValueError("Add an email field before choosing a contact list.")
    return dict(name=name, description=string(data, "description", 2000), submit=mode,
                message=string(data, "message", 2000) or "Thank you! Your form has been submitted.",
                submitLabel=string(data, "submitLabel", 100) or "Submit",
                redirectUrl=web_url(string(data, "redirectUrl", 2000)) if mode == "redirect" else "",
                style=style if style in ("custom", "minimal") else "default", customCss=css,
                emailListId=target, selectedFields=result, selectedActions=[])


def choices(field):
    if field["inputType"] == "country":
        return COUNTRIES
    if field["inputType"] == "rating":
        return ["★" * n for n in range(1, 6)]
    return [item.strip() for item in field["options"].splitlines() if item.strip()]


def read_answers(config, challenge):
    answers, contact = [], {}
    for field in config["selectedFields"]:
        kind, key, label = field["inputType"], field["contactKey"], field["label"]
        if kind in ("page", "description"):
            continue
        values = [v.strip() for v in request.form.getlist("answer_" + str(field["id"])) if v.strip()]
        if kind == "hidden":
            values = [field["placeholder"]]
        if kind == "captcha":
            if values != [str(challenge + 3)]:
                raise ValueError("Check the math answer.")
            continue
        if not values:
            if field["required"]:
                raise ValueError(f"{label} is required.")
            continue
        if len(values) != 1 and kind != "checkbox":
            raise ValueError(f"Choose a single value for {label}.")
        if kind in {"select", "checkbox", "radio", "rating", "country"}:
            if len(set(values)) != len(values) or not set(values).issubset(choices(field)):
                raise ValueError(f"Check the options for {label}.")
        value = ", ".join(values)
        limit = Contact.__table__.columns[key].type.length if key else 4000
        if len(value) > limit or "\0" in value:
            raise ValueError(f"{label} is too long (maximum {limit} characters).")
        if kind == "email" or key == "email":
            value = normalize_email(value)
        elif kind == "url":
            web_url(value)
        elif kind in {"number", "range"}:
            try:
                number = Decimal(value)
                if not number.is_finite() or not field["min"] <= number <= field["max"]:
                    raise ValueError
            except (InvalidOperation, ValueError):
                raise ValueError(f"Check the number for {label}.") from None
        elif kind == "date":
            date.fromisoformat(value)
        elif kind == "datetime-local":
            datetime.fromisoformat(value)
        if key:
            contact[key] = value
        answers.append(dict(label=label, value=value))
    return answers, contact


def record_response(item, nonce, answers, data):
    segment = manual_list(item.definition["emailListId"])
    db.session.add(FormSubmission(id=nonce, form_id=item.id, answers=answers))
    db.session.flush()
    if data.get("email"):
        contact = Contact.query.filter_by(email=data["email"], workspace_id=item.workspace_id).with_for_update().first()
        if not contact:
            contact = save_contact(dict(data, lead_source="Website form"), source="Website form", commit=False)
        # A public visitor cannot overwrite an existing profile or opt it back in.
        if not contact.deleted_at:
            from ..website.routes import identify_from_form
            identify_from_form(contact)
            if segment and not db.session.get(Membership, (segment.id, contact.id)):
                db.session.add(Membership(segment_id=segment.id, contact_id=contact.id))
            db.session.add(ContactActivity(contact_id=contact.id, type="form_submitted",
                                          description="Form submitted: " + item.definition["name"],
                                          source="Website form", metadata_json={"form_id": item.id}))
    db.session.commit()


@public_forms.route("/<uuid:token>", methods=["GET", "POST"])
@csrf.exempt
def show(token):
    # Shared iframe: no session cookie, workspace picker, or admin CSRF token.
    item = PublishedForm.query.filter_by(token=str(token), active=True).first_or_404()
    g.workspace_id = item.workspace_id
    config = item.definition
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="public-form:" + item.token)
    problem = ""
    status = 200
    done = request.args.get("done") == "1"
    if request.method == "POST":
        done = False
        request.max_content_length = 512 * 1024
        try:
            ticket = signer.loads(request.form.get("ticket", ""), max_age=7200)
            if ticket["revision"] != item.revision:
                raise ValueError("The form changed. Refresh the page and try again.")
            entries, contact = read_answers(config, ticket["challenge"])
            if not request.form.get("_leave_blank"):
                record_response(item, ticket["nonce"], entries, contact)
        except BadSignature:
            problem, status = "The form expired. Refresh and try again.", 400
        except ValueError as error:
            db.session.rollback()
            problem, status = str(error), 400
        except IntegrityError:
            db.session.rollback()
            if not FormSubmission.query.filter_by(form_id=item.id, id=ticket["nonce"]).first():
                problem, status = "Could not save your answers. Please try again.", 409
        if not problem:
            if config["submit"] == "redirect":
                return redirect(config["redirectUrl"], code=303)
            return redirect(url_for(".show", token=token, done=1), code=303)
    challenge = secrets.randbelow(9) + 1
    signed = signer.dumps(dict(revision=item.revision, challenge=challenge, nonce=str(uuid.uuid4())))
    page = render_template("forms/public.html", config=config, choices=choices, ticket=signed,
                           challenge=challenge, error=problem, done=done)
    return page, status, {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                          "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; base-uri 'none'; frame-ancestors *"}
