import enum
import uuid
from urllib.parse import urlsplit
from datetime import datetime, timezone
from sqlalchemy import Index, UniqueConstraint
from app.extensions import db


def utcnow(): return datetime.now(timezone.utc)


contact_tags = db.Table("contact_tags",
    db.Column("contact_id", db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True),
    db.Column("tag_id", db.Integer, db.ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)


class Contact(db.Model):
    __tablename__ = "contacts"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id = db.Column(db.String(36), nullable=False, default="default", index=True)
    first_name = db.Column(db.String(120), nullable=False, default="")
    last_name = db.Column(db.String(120), default="")
    email = db.Column(db.String(320), nullable=False)
    secondary_email = db.Column(db.String(320))
    phone = db.Column(db.String(60)); mobile_phone = db.Column(db.String(60)); date_of_birth = db.Column(db.Date)
    company_name = db.Column(db.String(180), index=True); job_title = db.Column(db.String(180)); department = db.Column(db.String(120)); industry = db.Column(db.String(120))
    website = db.Column(db.String(500)); company_domain = db.Column(db.String(255)); address = db.Column(db.String(255)); city = db.Column(db.String(120), index=True)
    state = db.Column(db.String(120)); country = db.Column(db.String(120), index=True); postal_code = db.Column(db.String(30)); timezone = db.Column(db.String(80))
    linkedin = db.Column(db.String(500)); instagram = db.Column(db.String(500)); facebook = db.Column(db.String(500)); twitter = db.Column(db.String(500))
    lifecycle_status = db.Column(db.String(50), nullable=False, default="Lead", index=True)
    email_status = db.Column(db.String(30), nullable=False, default="Unverified")
    lead_source = db.Column(db.String(100), default="Manual"); subscription_status = db.Column(db.String(30), nullable=False, default="Unknown", index=True)
    consent_date = db.Column(db.DateTime(timezone=True)); consent_source = db.Column(db.String(150)); notes = db.Column(db.Text)
    favorite = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    deleted_at = db.Column(db.DateTime(timezone=True), index=True)
    point_total = db.query_expression()
    tags = db.relationship("Tag", secondary=contact_tags, back_populates="contacts", lazy="selectin")
    activities = db.relationship("ContactActivity", back_populates="contact", cascade="all,delete-orphan", order_by="desc(ContactActivity.created_at)")
    __table_args__ = (UniqueConstraint("workspace_id", "email", name="uq_contacts_workspace_email"), Index("ix_contacts_name", "first_name", "last_name"))

    @property
    def full_name(self): return f"{self.first_name or ''} {self.last_name or ''}".strip() or self.email

    @property
    def business_domain(self):
        for source in (self.company_domain, self.website):
            value = (source or "").strip()
            if not value:
                continue
            try:
                url = urlsplit(value if "://" in value or value.startswith("//") else "//" + value)
            except ValueError:
                continue
            if url.username is not None or url.scheme not in ("", "http", "https"):
                continue
            host = (url.hostname or "").removeprefix("www.").rstrip(".")
            if "." in host and not any(char.isspace() for char in host):
                return host
        return ""

    @property
    def initials(self): return "".join(x[0] for x in [self.first_name, self.last_name] if x)[:2].upper() or (self.email or "")[:1].upper()


class Tag(db.Model):
    __tablename__ = "tags"
    id = db.Column(db.Integer, primary_key=True); workspace_id = db.Column(db.String(36), nullable=False, default="default")
    name = db.Column(db.String(80), nullable=False); color = db.Column(db.String(20), default="#FF5A00")
    contacts = db.relationship("Contact", secondary=contact_tags, back_populates="tags")
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_tags_workspace_name"),)


class ContactActivity(db.Model):
    __tablename__ = "contact_activities"
    id = db.Column(db.Integer, primary_key=True); contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False, index=True)
    type = db.Column(db.String(50), nullable=False); description = db.Column(db.String(500), nullable=False); source = db.Column(db.String(60), default="Sendra Web")
    metadata_json = db.Column(db.JSON, default=dict); created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    contact = db.relationship("Contact", back_populates="activities")


class ContactNote(db.Model):
    __tablename__ = "contact_notes"
    id = db.Column(db.Integer, primary_key=True); contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False)
    body = db.Column(db.Text, nullable=False); created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class ContactImport(db.Model):
    __tablename__ = "contact_imports"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4())); workspace_id = db.Column(db.String(36), default="default", nullable=False)
    file_name = db.Column(db.String(255), nullable=False); file_size = db.Column(db.BigInteger, default=0); file_hash = db.Column(db.String(64), nullable=False, index=True)
    total_records = db.Column(db.Integer, default=0); imported = db.Column(db.Integer, default=0); updated = db.Column(db.Integer, default=0); duplicates = db.Column(db.Integer, default=0); invalid = db.Column(db.Integer, default=0)
    status = db.Column(db.String(30), default="Pending", index=True); settings = db.Column(db.JSON, default=dict); created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False); completed_at = db.Column(db.DateTime(timezone=True))


class ContactImportError(db.Model):
    __tablename__ = "contact_import_errors"
    id = db.Column(db.Integer, primary_key=True); import_id = db.Column(db.String(36), db.ForeignKey("contact_imports.id", ondelete="CASCADE"), nullable=False); row_number = db.Column(db.Integer); reason = db.Column(db.String(255)); raw_data = db.Column(db.JSON)


class ContactExport(db.Model):
    __tablename__ = "contact_exports"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4())); workspace_id = db.Column(db.String(36), default="default", nullable=False); format = db.Column(db.String(10)); status = db.Column(db.String(30), default="Completed"); created_at = db.Column(db.DateTime(timezone=True), default=utcnow)


class ContactSavedView(db.Model):
    __tablename__ = "contact_saved_views"
    id = db.Column(db.Integer, primary_key=True); workspace_id = db.Column(db.String(36), default="default", nullable=False); name = db.Column(db.String(100), nullable=False); filters = db.Column(db.JSON, default=dict); created_at = db.Column(db.DateTime(timezone=True), default=utcnow)


class ContactPreference(db.Model):
    __tablename__ = "contact_preferences"
    id = db.Column(db.Integer, primary_key=True); workspace_id = db.Column(db.String(36), default="default", nullable=False, unique=True); preferences = db.Column(db.JSON, default=dict)


class BackgroundJob(db.Model):
    __tablename__ = "background_jobs"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4())); workspace_id = db.Column(db.String(36), default="default", nullable=False); type = db.Column(db.String(40)); status = db.Column(db.String(30)); progress = db.Column(db.Integer, default=0); metadata_json = db.Column(db.JSON, default=dict); created_at = db.Column(db.DateTime(timezone=True), default=utcnow)
