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
    day = db.Column(db.Date)
    used = db.Column(db.Integer, nullable=False, default=0)

    @classmethod
    def available(cls):
        return cls.query.order_by(cls.is_default.desc(), cls.address).all()


class Sequence(db.Model):
    __tablename__ = "drip_sequences"
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey("drip_accounts.id"))
    account = db.relationship(SendingAccount)
    name = db.Column(db.String(160), nullable=False)
    list_id = db.Column(db.Integer, nullable=False)
    steps = db.Column(db.JSON, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="Draft")
    revision = db.Column(db.Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": revision}


class Enrollment(db.Model):
    __tablename__ = "drip_enrollments"
    sequence_id = db.Column(db.Integer, db.ForeignKey("drip_sequences.id"), primary_key=True)
    contact_id = db.Column(db.String(36), db.ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True)
    address = db.Column(db.String(320), nullable=False)
    step = db.Column(db.Integer, nullable=False, default=0)
    thread = db.Column(db.JSON)
    due = db.Column(db.Date, index=True, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="Pending")
