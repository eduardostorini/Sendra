import re
from email_validator import validate_email, EmailNotValidError


def normalize_email(value):
    value = (value or "").strip().lower()
    if not value: raise ValueError("Email is required.")
    try: return validate_email(value, check_deliverability=False).normalized
    except EmailNotValidError as exc: raise ValueError(str(exc)) from exc


def safe_csv_value(value):
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@")) else text

