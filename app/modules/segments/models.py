from app.extensions import db, workspace_key
from app.modules.contacts.models import utcnow


class Segment(db.Model):
    __tablename__ = "segments"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key, index=True)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(500), nullable=False, default="")
    rules = db.Column(db.JSON, nullable=False, default=list)
    match = db.Column(db.String(3), nullable=False, default="all")
    status = db.Column(db.String(16), nullable=False, default="Ready")
    revision = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    refreshed_at = db.Column(db.DateTime(timezone=True))
    __table_args__ = (db.UniqueConstraint("workspace_id", "name", name="uq_segment_name"),)

    @property
    def dynamic(self):
        return bool(self.rules)


class Membership(db.Model):
    __tablename__ = "segment_members"
    segment_id = db.Column(db.Integer, db.ForeignKey("segments.id", ondelete="CASCADE"), primary_key=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True, index=True)
    added_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class SegmentAttributes(db.Model):
    __tablename__ = "segment_attributes"
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    attributes = db.Column(db.JSON, nullable=False, default=dict)
