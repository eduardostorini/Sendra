"""Integration metadata. Sendra contacts remain the only CRM identities."""

from uuid import uuid4
from app.extensions import db, workspace_key
from app.modules.contacts.models import utcnow


def uid():
    return uuid4().hex


class Scope:
    workspace_id = db.Column(db.String(36), nullable=False, index=True, default=workspace_key)
    user_id = db.Column(db.Integer, nullable=False)
    created = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class Connection(db.Model):
    __tablename__ = "prospeo_connections"
    workspace_id = db.Column(db.String(36), primary_key=True)
    owner = db.Column(db.Integer, nullable=False)
    secret = db.Column(db.Text)
    enabled = db.Column(db.Boolean, default=False, nullable=False)
    state = db.Column(db.String(24), default="disconnected", nullable=False)
    account = db.Column(db.JSON, nullable=False, default=dict)
    grants = db.Column(db.JSON, nullable=False, default=dict)
    revision = db.Column(db.Integer, nullable=False, default=1)
    synced = db.Column(db.DateTime(timezone=True))


class Search(Scope, db.Model):
    __tablename__ = "prospect_searches"
    id = db.Column(db.String(32), primary_key=True, default=uid)
    name = db.Column(db.String(150), nullable=False)
    kind = db.Column(db.String(16), nullable=False)
    filters = db.Column(db.JSON, nullable=False)
    shared = db.Column(db.JSON, default=list, nullable=False)
    frequency = db.Column(db.String(12), nullable=False, default="")
    budget = db.Column(db.Integer, nullable=False, default=0)
    due = db.Column(db.DateTime(timezone=True), index=True)


class Run(Scope, db.Model):
    __tablename__ = "prospect_runs"
    id = db.Column(db.String(32), primary_key=True, default=uid)
    operation = db.Column(db.String(20), nullable=False)
    kind = db.Column(db.String(16), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    state = db.Column(db.String(20), nullable=False, default="queued")
    nonce = db.Column(db.String(90), nullable=False)
    opts = db.Column(db.JSON, nullable=False, default=dict)
    total = db.Column(db.Integer, nullable=False, default=0)
    done = db.Column(db.Integer, nullable=False, default=0)
    summary = db.Column(db.JSON, default=dict, nullable=False)
    spent = db.Column(db.Integer, nullable=False, default=0)
    started = db.Column(db.DateTime(timezone=True))
    finished = db.Column(db.DateTime(timezone=True))
    pulse = db.Column(db.DateTime(timezone=True), default=utcnow)
    message = db.Column(db.String(350), nullable=False, default="")
    __table_args__ = (
        db.UniqueConstraint("workspace_id", "user_id", "nonce", name="uq_prospect_request"),
        db.Index("ix_prospect_runs_recent", "workspace_id", "user_id", "created"),
        db.Index("ix_prospect_run_state", "state", "pulse"),
    )


class Chunk(db.Model):
    """Encrypted, expiring staging batches and event log, never queried as a lead directory."""

    __tablename__ = "prospect_batches"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False)
    run_id = db.Column(db.String(32), db.ForeignKey("prospect_runs.id", ondelete="CASCADE"), nullable=False)
    state = db.Column(db.String(20), nullable=False, default="ready")
    body = db.Column(db.Text)
    failures = db.Column(db.Text)
    logs = db.Column(db.JSON, default=list, nullable=False)
    __table_args__ = (db.Index("ix_prospect_batch_job", "workspace_id", "run_id", "state", "id"),)


class Record(Scope, db.Model):
    __tablename__ = "prospect_audit"
    id = db.Column(db.Integer, primary_key=True)
    run_id = db.Column(db.String(32))
    action = db.Column(db.String(32), nullable=False)
    count = db.Column(db.Integer, default=0, nullable=False)
    cost = db.Column(db.Integer, default=0, nullable=False)
    info = db.Column(db.JSON, default=dict, nullable=False)
    __table_args__ = (db.Index("ix_prospect_action", "workspace_id", "action", "created"),)


class Origin(db.Model):
    __tablename__ = "prospect_origins"
    workspace_id = db.Column(db.String(36), primary_key=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    external_id = db.Column(db.String(128))
    company_id = db.Column(db.String(128))
    seller = db.Column(db.Integer, nullable=False)
    received = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    refreshed = db.Column(db.DateTime(timezone=True))
    __table_args__ = (
        db.UniqueConstraint("workspace_id", "external_id", name="uq_prospect_external"),
        db.Index("ix_prospect_origin", "workspace_id", "seller", "received"),
        db.Index("ix_prospect_org", "workspace_id", "company_id"),
    )


TABLES = (Connection, Search, Run, Chunk, Record, Origin)
