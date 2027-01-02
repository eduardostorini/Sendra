"""Workspace UTM defaults. Never resolve recipient tokens into tracking values."""
import re
from html import escape, unescape
from urllib.parse import unquote_plus, urlencode, urlsplit, urlunsplit

from flask import abort, flash, redirect, render_template, request, url_for

from .extensions import db, workspace_key


class UTMSettings(db.Model):
    __tablename__ = "utm_settings"
    workspace_id = db.Column(db.String(36), primary_key=True)
    config = db.Column(db.JSON, nullable=False)


CHANNELS = ("broadcast", "automation", "sequence")
FIELDS = {"source": "email", "medium": "channel", "campaign": "name", "content": "id", "term": "subject"}


def config_for(workspace):
    record = db.session.get(UTMSettings, workspace)
    if record:
        return record.config
    return dict(enabled=True, fields=["source", "medium"], **{k: FIELDS.copy() for k in CHANNELS})


def settings_page():
    workspace = workspace_key()
    config = config_for(workspace)
    if request.method == "POST":
        config = dict(enabled="enabled" in request.form, fields=[k for k in FIELDS if k in request.form])
        for channel in CHANNELS:
            mapping = {k: request.form.get(f"{channel}_{k}") for k in FIELDS}
            if any(value not in FIELDS.values() for value in mapping.values()):
                abort(400)
            config[channel] = mapping
        db.session.merge(UTMSettings(workspace_id=workspace, config=config))
        db.session.commit()
        flash("UTM tracking settings saved.")
        return redirect(url_for("utm_settings"), code=303)
    return render_template("settings/utm.html", active="settings", title="UTM Tracking",
                           section="utm-tracking", config=config, fields=FIELDS, channels=CHANNELS)


def parameters(workspace, channel, name, key, subject, mode=None):
    if mode == "off":
        return {}
    config = config_for(workspace)
    if not config["enabled"] and mode != "on":
        return {}
    def safe(text):
        # Work only from the template, before personalization.
        text = re.sub(r"\{[^{}]*\}", "", text or "").strip()
        return "" if re.search(r"[@{}]|\d{7,}", text) else text
    values = dict(email="email", channel=channel, name=safe(name), id=str(key or ""), subject=safe(subject))
    return {"utm_"+field: value for field in config["fields"]
            if (value := values[config[channel][field]])}


def tag(url, params):
    if not params or not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.scheme.lower() not in ("https", "http") or not parts.netloc:
        return url
    if re.search(r"/(?:campaign-events|unsubscribe|opt-out)(?:/|$)", parts.path, re.I):
        return url
    # Preserve unrelated fields, their ordering, repeated keys and original escaping.
    query = [pair for pair in parts.query.split("&") if pair and
             unquote_plus(pair.partition("=")[0]).lower() not in params]
    query.append(urlencode(params))
    return urlunsplit(parts._replace(query="&".join(query)))


def tagged_design(design, params):
    if not params:
        return design
    blocks = []
    for original in design["blocks"]:
        block = original.copy()
        if block["kind"] in ("button", "image"):
            field = "link" if block["kind"] == "image" else "url"
            if block.get(field):
                block[field] = tag(block[field], params)
        blocks.append(block)
    return dict(design, blocks=blocks)


def tag_text(text, params):
    def replace(match):
        url = match[0].rstrip(".,;!?)")
        return tag(url, params) + match[0][len(url):]
    return re.sub(r"https?://[^\s<>]+", replace, text) if params else text


def tag_html(html, params):
    return re.sub(r'href="(https?://[^"]+)"',
                  lambda m: 'href="' + escape(tag(unescape(m[1]), params)) + '"', html) if params else html
