import uuid

from app.extensions import db, workspace_key
from ..contacts.models import utcnow


class PublishedForm(db.Model):
    __tablename__ = "published_forms"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), db.ForeignKey("workspaces.id", ondelete="CASCADE"),
                             default=workspace_key, nullable=False, index=True)
    token = db.Column(db.String(36), unique=True, nullable=False, default=lambda: str(uuid.uuid4()))
    definition = db.Column(db.JSON, nullable=False)
    revision = db.Column(db.Integer, nullable=False, default=1)
    active = db.Column(db.Boolean, nullable=False, default=True)
    __mapper_args__ = {"version_id_col": revision}


class FormSubmission(db.Model):
    __tablename__ = "form_submissions"
    id = db.Column(db.String(36), primary_key=True)
    form_id = db.Column(db.Integer, db.ForeignKey("published_forms.id", ondelete="CASCADE"), nullable=False, index=True)
    answers = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
