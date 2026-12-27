from app.extensions import db
from app.modules.contacts.models import utcnow


class EmailDraft(db.Model):
    __tablename__ = "email_drafts"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False, default="default", index=True)
    internal_name = db.Column(db.String(180), nullable=False)
    subject = db.Column(db.String(255), nullable=False, default="")
    preheader = db.Column(db.String(255), nullable=False, default="")
    from_name = db.Column(db.String(180), nullable=False, default="")
    from_address = db.Column(db.String(320), nullable=False, default="")
    reply_to = db.Column(db.String(320), nullable=False, default="")
    bcc = db.Column(db.Text, nullable=False, default="")
    use_owner = db.Column(db.Boolean, nullable=False, default=False)
    include_unsubscribed = db.Column(db.Boolean, nullable=False, default=False)
    headers = db.Column(db.JSON, nullable=False, default=list)
    design = db.Column(db.JSON, nullable=False)
    revision = db.Column(db.Integer, nullable=False, default=1)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    attachments = db.relationship("EmailAttachment", cascade="all, delete-orphan", order_by="EmailAttachment.id")
    __mapper_args__ = {"version_id_col": revision}


class EmailAttachment(db.Model):
    __tablename__ = "email_attachments"
    id = db.Column(db.Integer, primary_key=True)
    draft_id = db.Column(db.Integer, db.ForeignKey("email_drafts.id", ondelete="CASCADE"), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    size = db.Column(db.Integer, nullable=False)
    content = db.deferred(db.Column(db.LargeBinary, nullable=False))
