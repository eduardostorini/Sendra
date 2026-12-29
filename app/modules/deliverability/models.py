from datetime import datetime, timezone
from uuid import uuid4

from app.extensions import db, workspace_key


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def uid():
    return uuid4().hex


class Scoped:
    id = db.Column(db.String(32), primary_key=True, default=uid)
    workspace_id = db.Column(db.String(36), nullable=False, index=True, default=workspace_key)
    created = db.Column(db.DateTime, default=now, nullable=False)


class Asset(Scoped, db.Model):
    __tablename__ = "delivery_assets"
    kind = db.Column(db.String(12), nullable=False)
    name = db.Column(db.String(253), nullable=False)
    options = db.Column(db.JSON, nullable=False, default=dict)
    result = db.Column(db.JSON, nullable=False, default=dict)
    checked = db.Column(db.DateTime)
    __table_args__ = (db.UniqueConstraint("workspace_id", "kind", "name"),)


class Monitor(Scoped, db.Model):
    __tablename__ = "delivery_monitor"
    workspace_id = db.Column(db.String(36), nullable=False, unique=True, default=workspace_key)
    config = db.Column(db.JSON, nullable=False, default=dict)
    last_run = db.Column(db.DateTime)
    paused = db.Column(db.Boolean, default=False, nullable=False)


class Run(Scoped, db.Model):
    __tablename__ = "delivery_runs"
    status = db.Column(db.String(20), default="Fila", nullable=False)
    total = db.Column(db.Integer, nullable=False)
    done = db.Column(db.Integer, default=0, nullable=False)
    log = db.Column(db.JSON, default=list, nullable=False)
    results = db.Column(db.JSON, default=dict, nullable=False)
    finished = db.Column(db.DateTime)


class Record(Scoped, db.Model):
    __tablename__ = "delivery_records"
    kind = db.Column(db.String(24), nullable=False)
    subject = db.Column(db.String(320), nullable=False)
    data = db.Column(db.JSON, default=dict, nullable=False)
    active = db.Column(db.Boolean, default=False, nullable=False)
    __table_args__ = (db.Index("ix_delivery_history", "workspace_id", "kind", "created"),)


class Outcome(Scoped, db.Model):
    __tablename__ = "delivery_outcomes"
    token = db.Column(db.String(64), nullable=False, unique=True)
    domain = db.Column(db.String(253), nullable=False)
    server = db.Column(db.String(253), nullable=False)
    provider = db.Column(db.String(160), nullable=False)
    campaign = db.Column(db.String(240), nullable=False)
    ip = db.Column(db.String(45))
    state = db.Column(db.String(20), nullable=False)
    reason = db.Column(db.String(160))
    response = db.Column(db.Text)
    complaint = db.Column(db.Boolean, nullable=False, default=False)
    __table_args__ = (db.Index("ix_delivery_filters", "workspace_id", "created", "domain", "server"),)
