import enum
import uuid
from urllib.parse import urlsplit
from datetime import datetime, timezone
from sqlalchemy import Index, UniqueConstraint, event
from app.extensions import db, workspace_key


def utcnow(): return datetime.now(timezone.utc)


contact_tags = db.Table("contact_tags",
    db.Column("contact_id", db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True),
    db.Column("tag_id", db.Integer, db.ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)


class Contact(db.Model):
    __tablename__ = "contacts"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key, index=True)
    first_name = db.Column(db.String(120), nullable=False, default="")
    last_name = db.Column(db.String(120), default="")
    email = db.Column(db.String(320))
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
    def unsubscribed(self):
        return self.subscription_status in ("Unsubscribed", "Manually Unsubscribed")

    @property
    def full_name(self): return f"{self.first_name or ''} {self.last_name or ''}".strip() or self.email or self.company_name or self.phone or self.mobile_phone or self.website or "Contact"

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
    def initials(self): return "".join(x[0] for x in [self.first_name, self.last_name] if x)[:2].upper() or self.full_name[:1].upper()


@event.listens_for(Contact, "before_insert")
@event.listens_for(Contact, "before_update")
def enforce_inactive_lifecycle(mapper, connection, contact):
    if contact.unsubscribed:
        contact.lifecycle_status = "Inactive"


class MapLeadContact(db.Model):
    __tablename__ = "maplead_contacts"
    workspace_id = db.Column(db.String(36), primary_key=True, default=workspace_key)
    identity = db.Column(db.String(64), primary_key=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False, index=True)


class Workspace(db.Model):
    __tablename__ = "workspaces"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name = db.Column(db.String(120), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class GlobalSuppression(db.Model):
    __tablename__ = "global_suppressions"
    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(10), nullable=False)
    value = db.Column(db.String(320), nullable=False, unique=True, index=True)
    reason = db.Column(db.String(80), nullable=False, default="Manual blacklist")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    @staticmethod
    def normalize(value, kind=None):
        value = (value or "").strip().lower().lstrip("@")
        detected = kind or ("email" if "@" in value else "domain")
        if detected == "email":
            from .validators import normalize_email
            value = normalize_email(value)
        elif not value or "@" in value or "." not in value or any(c.isspace() for c in value):
            raise ValueError("Enter a valid email address or domain.")
        return detected, value

    @classmethod
    def matches(cls, email):
        try:
            _, address = cls.normalize(email, "email")
        except ValueError:
            return False
        domain = address.rsplit("@", 1)[1]
        return db.session.query(cls.id).filter(cls.value.in_([address, domain])).first() is not None

    @classmethod
    def suppresses_contact(cls):
        # Exact keys allow one indexed lookup for the address and its domain.
        email = db.func.lower(Contact.__table__.c.email)
        domain = (db.func.substr(email, db.func.instr(email, "@") + 1)
                  if db.engine.dialect.name == "sqlite" else db.func.split_part(email, "@", 2))
        return db.select(cls.id).where(cls.value.in_([email, domain])).correlate_except(cls).exists()

    @classmethod
    def sync_contacts(cls, *, removed=False):
        # The suppression list is global. Reconcile every workspace in one SQL
        # statement, including contacts that may later be restored from trash.
        table = Contact.__table__
        columns = table.c
        matches = cls.suppresses_contact()
        if removed:
            # Removing a block never restores marketing consent automatically.
            query = table.update().where(
                db.or_(columns.subscription_status == "Blacklisted", columns.lifecycle_status == "Blacklisted"),
                ~matches
            ).values(
                subscription_status=db.case((columns.subscription_status == "Blacklisted", "Unknown"),
                                            else_=columns.subscription_status),
                lifecycle_status=db.case((columns.lifecycle_status == "Blacklisted", "Lead"),
                                         else_=columns.lifecycle_status))
        else:
            query = table.update().where(columns.subscription_status.in_(["Unknown", "Subscribed"]), matches).values(
                subscription_status="Blacklisted",
                lifecycle_status=db.case((columns.lifecycle_status == "Subscriber", "Blacklisted"),
                                         else_=columns.lifecycle_status))
        return db.session.execute(query).rowcount

    @classmethod
    def add_email(cls, email, reason="Email bounced"):
        _, address = cls.normalize(email, "email")
        item = cls.query.filter_by(value=address).first()
        if not item:
            db.session.add(cls(kind="email", value=address, reason=reason))
        return item


class Tag(db.Model):
    __tablename__ = "tags"
    id = db.Column(db.Integer, primary_key=True); workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key)
    name = db.Column(db.String(80), nullable=False); color = db.Column(db.String(20), default="#FF5A00")
    contacts = db.relationship("Contact", secondary=contact_tags, back_populates="tags")
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_tags_workspace_name"),)


class ContactActivity(db.Model):
    __tablename__ = "contact_activities"
    id = db.Column(db.Integer, primary_key=True); contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False, index=True)
    type = db.Column(db.String(50), nullable=False); description = db.Column(db.String(500), nullable=False); source = db.Column(db.String(60), default="Sendra Web")
    metadata_json = db.Column(db.JSON, default=dict); created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    contact = db.relationship("Contact", back_populates="activities")


class ContactTask(db.Model):
    __tablename__ = "contact_tasks"
    id = db.Column(db.Integer, primary_key=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False, index=True)
    body = db.Column(db.Text, nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    completed_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class ContactNote(db.Model):
    __tablename__ = "contact_notes"
    id = db.Column(db.Integer, primary_key=True); contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False)
    body = db.Column(db.Text, nullable=False); created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


class ContactImport(db.Model):
    __tablename__ = "contact_imports"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4())); workspace_id = db.Column(db.String(36), default=workspace_key, nullable=False)
    file_name = db.Column(db.String(255), nullable=False); file_size = db.Column(db.BigInteger, default=0); file_hash = db.Column(db.String(64), nullable=False, index=True)
    total_records = db.Column(db.Integer, default=0); imported = db.Column(db.Integer, default=0); updated = db.Column(db.Integer, default=0); duplicates = db.Column(db.Integer, default=0); invalid = db.Column(db.Integer, default=0); blacklisted = db.Column(db.Integer, default=0)
    status = db.Column(db.String(30), default="Pending", index=True); settings = db.Column(db.JSON, default=dict); created_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False); completed_at = db.Column(db.DateTime(timezone=True))


class ContactImportError(db.Model):
    __tablename__ = "contact_import_errors"
    id = db.Column(db.Integer, primary_key=True); import_id = db.Column(db.String(36), db.ForeignKey("contact_imports.id", ondelete="CASCADE"), nullable=False); row_number = db.Column(db.Integer); reason = db.Column(db.String(255)); raw_data = db.Column(db.JSON)


class ContactExport(db.Model):
    __tablename__ = "contact_exports"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4())); workspace_id = db.Column(db.String(36), default=workspace_key, nullable=False); format = db.Column(db.String(10)); status = db.Column(db.String(30), default="Completed"); created_at = db.Column(db.DateTime(timezone=True), default=utcnow)


class ContactSavedView(db.Model):
    __tablename__ = "contact_saved_views"
    id = db.Column(db.Integer, primary_key=True); workspace_id = db.Column(db.String(36), default=workspace_key, nullable=False); name = db.Column(db.String(100), nullable=False); filters = db.Column(db.JSON, default=dict); created_at = db.Column(db.DateTime(timezone=True), default=utcnow)


class ContactPreference(db.Model):
    __tablename__ = "contact_preferences"
    id = db.Column(db.Integer, primary_key=True); workspace_id = db.Column(db.String(36), default=workspace_key, nullable=False, unique=True); preferences = db.Column(db.JSON, default=dict)


class BackgroundJob(db.Model):
    __tablename__ = "background_jobs"
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4())); workspace_id = db.Column(db.String(36), default=workspace_key, nullable=False); type = db.Column(db.String(40)); status = db.Column(db.String(30)); progress = db.Column(db.Integer, default=0); metadata_json = db.Column(db.JSON, default=dict); created_at = db.Column(db.DateTime(timezone=True), default=utcnow)
