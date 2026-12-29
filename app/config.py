import os
from pathlib import Path

from celery.schedules import crontab


BASE_DIR = Path(__file__).resolve().parent.parent


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-change-me")
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "DATABASE_URL", "sqlite:///" + str(BASE_DIR / "sendra.db")
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    CELERY = {
        "imports": ("app.modules.deliverability.tasks", "app.modules.emails.delivery"),
        "broker_url": REDIS_URL,
        "result_backend": REDIS_URL,
        "task_routes": {
            "app.prospecting.tasks.*": {"queue": "imports"},
            "app.modules.automations.tasks.*": {"queue": "automations"},
            "app.modules.segments.tasks.refresh_segments": {"queue": "segments"},
            "app.modules.segments.tasks.build_segment": {"queue": "segments"},
            "app.modules.contacts.tasks.process_import": {"queue": "imports"},
            "app.modules.contacts.tasks.sync_company_names": {"queue": "company-discovery"},
            "app.modules.contacts.tasks.validate_contact_email": {"queue": "validation"},
            "app.modules.contacts.tasks.validate_email_batch": {"queue": "validation"},
            "app.modules.contacts.tasks.schedule_email_validation": {"queue": "validation"},
        },
        "beat_schedule": {
            "prospeo-due": {"task": "app.prospecting.tasks.tick", "schedule": 60.0,
                            "options": {"queue":"imports", "expires":55}},
            "saturation-refresh": {"task":"app.saturation.refresh", "schedule":300.0, "options":{"expires":270}},
            "queue-worker-snapshot": {
                "task": "app.queue_data.worker_snapshot", "schedule": 25.0, "options": {"expires": 20}
            },
            "send-scheduled-campaigns": {
                "task": "app.modules.emails.delivery.dispatch_scheduled",
                "schedule": 60.0,
                "options": {"expires": 55},
            },
            "deliverability-watch": {
                "task": "app.modules.deliverability.tasks.schedule",
                "schedule": 300.0,
                "options": {"expires": 290},
            },
            "check-automations": {
                "task": "app.modules.automations.tasks.check_automations",
                "schedule": crontab(minute="*/15"),
                "options": {"expires": 900, "queue": "automations"},
            },
            "refresh-dynamic-segments": {
                "task": "app.modules.segments.tasks.refresh_segments",
                "schedule": crontab(minute="*/15"),
                "options": {"expires": 900, "queue": "segments"},
            },
            "validate-unverified-emails": {
                "task": "app.modules.contacts.tasks.schedule_email_validation",
                "schedule": 300.0,
                "options": {"expires": 300, "queue": "validation"},
            },
            "sync-missing-company-names": {
                "task": "app.modules.contacts.tasks.sync_company_names",
                "schedule": float(os.getenv("COMPANY_SYNC_INTERVAL_SECONDS", "300")),
            },
        },
    }
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_UPLOAD_MB", "100")) * 1024 * 1024
    UPLOAD_FOLDER = os.getenv("UPLOAD_FOLDER", str(BASE_DIR / "uploads"))
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    WTF_CSRF_TIME_LIMIT = None
    EMAIL_CHECK_THREADS = int(os.getenv("EMAIL_CHECK_THREADS", "8"))
    POINTS_EVENT_TOKEN = os.getenv("POINTS_EVENT_TOKEN", "")
    POINTS_WEBHOOK_URL = os.getenv("POINTS_WEBHOOK_URL", "")
    POINTS_WEBHOOK_TOKEN = os.getenv("POINTS_WEBHOOK_TOKEN", "")
    SMTP_HOST = os.getenv("SMTP_HOST", "")
    CAMPAIGN_PUBLIC_URL = os.getenv("CAMPAIGN_PUBLIC_URL", "").rstrip("/")
    CAMPAIGN_EVENT_TOKEN = os.getenv("CAMPAIGN_EVENT_TOKEN", "")
    WEBSITE_TRUST_GEO_HEADERS = os.getenv("WEBSITE_TRUST_GEO_HEADERS") == "1"
    SMTP_PORT = os.getenv("SMTP_PORT", "587")
    SMTP_SECURITY = os.getenv("SMTP_SECURITY", "starttls")
    SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")


class TestConfig(Config):
    LOGIN_DISABLED = True
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
