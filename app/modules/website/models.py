from app.extensions import db
from ..contacts.models import utcnow


class Website(db.Model):
    __tablename__ = "websites"
    workspace_id = db.Column(db.String(36), db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True)
    token = db.Column(db.String(36), unique=True, nullable=False)


class Visitor(db.Model):
    __tablename__ = "website_visitors"
    id = db.Column(db.String(64), primary_key=True)
    workspace_id = db.Column(db.String(36), db.ForeignKey("websites.workspace_id", ondelete="CASCADE"), nullable=False)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="SET NULL"))


class PageView(db.Model):
    __tablename__ = "website_views"
    id = db.Column(db.String(36), primary_key=True)
    workspace_id = db.Column(db.String(36), db.ForeignKey("websites.workspace_id", ondelete="CASCADE"), nullable=False)
    visitor_id = db.Column(db.String(64), db.ForeignKey("website_visitors.id", ondelete="CASCADE"), nullable=False, index=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="SET NULL"))
    url = db.Column(db.String(1500), nullable=False)
    title = db.Column(db.String(300), nullable=False)
    details = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    visible = db.Column(db.Boolean, nullable=False)
    __table_args__ = (db.Index("ix_views_workspace_created", "workspace_id", "created_at"),
                      db.Index("ix_views_workspace_seen", "workspace_id", "last_seen"))
