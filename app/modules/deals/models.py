from app.extensions import db, workspace_key
from app.modules.contacts.models import utcnow


class Pipeline(db.Model):
    __tablename__ = "deal_pipelines"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key, index=True)
    name = db.Column(db.String(100), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="USD")
    revision = db.Column(db.Integer, nullable=False, default=1)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    stages = db.relationship("Stage", order_by="Stage.position", back_populates="pipeline")
    __table_args__ = (db.UniqueConstraint("workspace_id", "name", name="uq_deal_pipeline_name"),)


class Stage(db.Model):
    __tablename__ = "deal_stages"
    id = db.Column(db.Integer, primary_key=True)
    pipeline_id = db.Column(db.Integer, db.ForeignKey("deal_pipelines.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(90), nullable=False)
    position = db.Column(db.Integer, nullable=False)
    outcome = db.Column(db.String(5), nullable=False, default="open")
    pipeline = db.relationship(Pipeline, back_populates="stages")
    __table_args__ = (db.UniqueConstraint("pipeline_id", "position", name="uq_deal_stage_position"),)


deal_contacts = db.Table("deal_contacts",
    db.Column("deal_id", db.Integer, db.ForeignKey("deals.id", ondelete="CASCADE"), primary_key=True),
    db.Column("contact_id", db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True, index=True)
)


class Deal(db.Model):
    __tablename__ = "deals"
    id = db.Column(db.Integer, primary_key=True)
    stage_id = db.Column(db.Integer, db.ForeignKey("deal_stages.id", ondelete="RESTRICT"), nullable=False, index=True)
    name = db.Column(db.String(180), nullable=False)
    amount = db.Column(db.Numeric(16, 2), nullable=False, default=0)
    owner = db.Column(db.String(120), default="", nullable=False)
    close_date = db.Column(db.Date)
    description = db.Column(db.Text, default="", nullable=False)
    revision = db.Column(db.Integer, default=1, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    stage = db.relationship(Stage)
    contacts = db.relationship("Contact", secondary=deal_contacts, order_by="Contact.email")
    __mapper_args__ = {"version_id_col": revision}

    @property
    def people(self):
        return [c for c in self.contacts if not c.deleted_at and c.workspace_id == self.stage.pipeline.workspace_id]


class DealEvent(db.Model):
    __tablename__ = "deal_events"
    id = db.Column(db.Integer, primary_key=True)
    deal_id = db.Column(db.Integer, db.ForeignKey("deals.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = db.Column(db.String(24), nullable=False)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class DealTask(db.Model):
    __tablename__ = "deal_tasks"
    id = db.Column(db.Integer, primary_key=True)
    deal_id = db.Column(db.Integer, db.ForeignKey("deals.id", ondelete="CASCADE"), nullable=False, index=True)
    body = db.Column(db.Text, nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    completed_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
