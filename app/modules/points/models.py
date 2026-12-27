from app.extensions import db

from ..contacts.models import utcnow


class PointRule(db.Model):
    __tablename__ = "point_rules"
    kind = db.Column(db.String(50), primary_key=True)
    points = db.Column(db.Integer, nullable=False)
    enabled = db.Column(db.Boolean, nullable=False, default=True)


class PointTrigger(db.Model):
    __tablename__ = "point_triggers"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    threshold = db.Column(db.Integer, nullable=False, index=True)
    action = db.Column(db.String(48), nullable=False)
    target = db.Column(db.String(320), nullable=False)
    operation = db.Column(db.String(10), nullable=False, default="add")
    recipient = db.Column(db.String(320), nullable=False, default="")
    enabled = db.Column(db.Boolean, nullable=False, default=True)
    revision = db.Column(db.Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": revision}  # noqa: RUF012


class PointEntry(db.Model):
    __tablename__ = "point_entries"
    activity_id = db.Column(
        db.Integer, db.ForeignKey("contact_activities.id", ondelete="CASCADE"), primary_key=True
    )
    contact_id = db.Column(
        db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind = db.Column(db.String(50), nullable=False)
    event_key = db.Column(db.String(160))
    delta = db.Column(db.Numeric(30, 6), nullable=False)
    total = db.Column(db.Numeric(30, 6), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    __table_args__ = (db.UniqueConstraint("contact_id", "kind", "event_key", name="uq_points_event"),)


class PointRun(db.Model):
    __tablename__ = "point_runs"
    id = db.Column(db.Integer, primary_key=True)
    trigger_id = db.Column(db.Integer, db.ForeignKey("point_triggers.id", ondelete="SET NULL"), index=True)
    contact_id = db.Column(
        db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = db.Column(db.String(120), nullable=False)
    action = db.Column(db.String(48), nullable=False)
    target = db.Column(db.String(320), nullable=False)
    recipient = db.Column(db.String(320), nullable=False, default="")
    status = db.Column(db.String(32), nullable=False)
    detail = db.Column(db.String(500), nullable=False, default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (db.UniqueConstraint("trigger_id", "contact_id", name="uq_point_trigger_contact"),)
