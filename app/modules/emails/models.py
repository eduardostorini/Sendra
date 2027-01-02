from app.extensions import db, workspace_key
from app.modules.contacts.models import utcnow


class SendGroup(db.Model):
    __tablename__ = "send_groups"
    duplicates_avoided = db.Column(db.BigInteger, nullable=False, server_default="0")
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key)
    name = db.Column(db.String(120), nullable=False)
    __table_args__ = (db.UniqueConstraint("workspace_id", "name", name="uq_send_group_name"),)


class EmailDraft(db.Model):
    __tablename__ = "email_drafts"
    send_group_id = db.Column(db.Integer, db.ForeignKey("send_groups.id"), index=True)
    send_group = db.relationship("SendGroup")
    is_campaign = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    cancelled = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key, index=True)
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


GROUP_RESERVED = db.text("send_group_id IS NOT NULL AND status NOT IN ('Failed', 'Cancelled')")


from app.queue_data import QueueTiming


class CampaignPace(db.Model):
    __tablename__ = "campaign_paces"
    batch = db.Column(db.String(36), primary_key=True)
    campaign_id = db.Column(db.Integer, db.ForeignKey("email_drafts.id", ondelete="CASCADE"), nullable=False)
    per_minute = db.Column(db.Integer, nullable=False)
    next_at = db.Column(db.DateTime(timezone=True))


class CampaignDelivery(QueueTiming, db.Model):
    __tablename__ = "campaign_deliveries"
    scheduled_at = db.Column(db.DateTime(timezone=True), default=QueueTiming.timestamp)
    campaign_id = db.Column(db.Integer, db.ForeignKey("email_drafts.id", ondelete="CASCADE"), primary_key=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    segment_id = db.Column(db.Integer, nullable=False)
    send_group_id = db.Column(db.Integer, db.ForeignKey("send_groups.id"))
    revision = db.Column(db.Integer, nullable=False)
    address = db.Column(db.String(320), nullable=False)
    status = db.Column(db.String(16), nullable=False)
    batch = db.Column(db.String(36), nullable=False, index=True)
    __table_args__ = (
        db.Index("uq_group_recipient", send_group_id, db.func.lower(db.func.trim(address)),
                 unique=True, postgresql_where=GROUP_RESERVED, sqlite_where=GROUP_RESERVED),
    )
    token = db.Column(db.String(32), unique=True)
    links = db.Column(db.JSON)
    opened = db.Column(db.Boolean)
    clicked = db.Column(db.Boolean)
    replied = db.Column(db.Boolean)
    bounced = db.Column(db.Boolean)


class EmailAttachment(db.Model):
    __tablename__ = "email_attachments"
    id = db.Column(db.Integer, primary_key=True)
    draft_id = db.Column(db.Integer, db.ForeignKey("email_drafts.id", ondelete="CASCADE"), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    size = db.Column(db.Integer, nullable=False)
    content = db.deferred(db.Column(db.LargeBinary, nullable=False))
