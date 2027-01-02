from app.extensions import db


class DripSettings(db.Model):
    __tablename__ = "drip_settings"
    id = db.Column(db.Integer, primary_key=True)
    timezone = db.Column(db.String(80), nullable=False)

    @classmethod
    def timezone_name(cls):
        settings = db.session.get(cls, 1)
        return settings.timezone if settings else "America/Sao_Paulo"


class SendingAccount(db.Model):
    __tablename__ = "drip_accounts"
    id = db.Column(db.Integer, primary_key=True)
    address = db.Column(db.String(320), nullable=False, unique=True)
    is_default = db.Column(db.Boolean, nullable=False, default=False)
    __table_args__ = (
        db.Index("uq_default_sender", "is_default", unique=True,
                 postgresql_where=is_default.is_(True), sqlite_where=is_default.is_(True)),
    )

    sender = db.Column(db.String(180), nullable=False)
    daily_limit = db.Column(db.Integer, nullable=False)
    mail_settings = db.Column(db.JSON, nullable=False, default=dict, server_default="{}")
    next_send = db.Column(db.DateTime(timezone=True))

    @property
    def reply_to(self):
        return (self.mail_settings or {}).get("reply_to", "")

    @property
    def smtp_host(self):
        return (self.mail_settings or {}).get("smtp_host", "")

    @property
    def outgoing_service(self):
        provider = (self.mail_settings or {}).get("provider")
        if provider == "postal":
            return "Postal API"
        if provider == "resend":
            return "Resend API"
        if provider == "sendgrid":
            return "SendGrid API"
        return self.smtp_host

    day = db.Column(db.Date)
    used = db.Column(db.Integer, nullable=False, default=0)

    @classmethod
    def available(cls):
        return cls.query.order_by(cls.is_default.desc(), cls.address).all()


class DripMessage(db.Model):
    __tablename__ = "drip_messages"
    token = db.Column(db.String(32), primary_key=True)
    sequence_id = db.Column(db.Integer, db.ForeignKey("drip_sequences.id", ondelete="CASCADE"), nullable=False)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), nullable=False)
    links = db.Column(db.JSON, nullable=False)
    track_opens = db.Column(db.Boolean, nullable=False, server_default=db.true())
    track_clicks = db.Column(db.Boolean, nullable=False, server_default=db.true())
    opened = db.Column(db.Boolean, nullable=False, default=False)
    clicked = db.Column(db.Boolean, nullable=False, default=False)


class DripCalendar(db.Model):
    __tablename__ = "drip_calendars"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    windows = db.Column(db.JSON, nullable=False)
    __table_args__ = (db.UniqueConstraint("workspace_id", "name", name="uq_drip_calendar_name"),)


class Sequence(db.Model):
    __tablename__ = "drip_sequences"
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey("drip_accounts.id"))
    account = db.relationship(SendingAccount)
    name = db.Column(db.String(160), nullable=False)
    list_id = db.Column(db.Integer, nullable=False)
    audience = db.Column(db.JSON)
    calendar_id = db.Column(db.Integer, db.ForeignKey("drip_calendars.id", name="fk_drip_calendar"))
    calendar = db.relationship(DripCalendar)
    next_slot = db.Column(db.DateTime(timezone=True))

    @property
    def tracking(self):
        return {key: (self.audience or {}).get(key, True) for key in ("track_opens", "track_clicks")}

    @property
    def one_per_company(self):
        return (self.audience or {}).get("one_per_company", False)

    @property
    def stop_on_reply(self):
        # Existing campaigns already stopped on matched IMAP replies.
        return (self.audience or {}).get("stop_on_reply", True)

    @property
    def list_ids(self):
        return (self.audience or {}).get("include", [self.list_id])

    @property
    def exclude_ids(self):
        return (self.audience or {}).get("exclude", [])

    @property
    def added_ids(self):
        return (self.audience or {}).get("added", [])

    steps = db.Column(db.JSON, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="Draft")
    revision = db.Column(db.Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": revision}


from app.queue_data import QueueTiming


class Enrollment(QueueTiming, db.Model):
    __tablename__ = "drip_enrollments"
    scheduled_at = db.Column(db.DateTime(timezone=True))
    event_token = db.Column(db.String(32), index=True)
    sequence_id = db.Column(db.Integer, db.ForeignKey("drip_sequences.id"), primary_key=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    address = db.Column(db.String(320), nullable=False)
    step = db.Column(db.Integer, nullable=False, default=0)
    thread = db.Column(db.JSON)
    due = db.Column(db.Date, index=True, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="Pending")
