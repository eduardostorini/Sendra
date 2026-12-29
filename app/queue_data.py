"""Columns shared by both real queues and their append-only history."""
from datetime import datetime, timezone
from app.extensions import db, workspace_key, celery_app


def now():
    return datetime.now(timezone.utc)


class QueueTiming:
    timestamp = staticmethod(now)
    queued_at = db.Column(db.DateTime(timezone=True), default=now)
    started_at = db.Column(db.DateTime(timezone=True))
    finished_at = db.Column(db.DateTime(timezone=True))
    attempts = db.Column(db.Integer, default=0, nullable=False, server_default="0")
    last_error = db.Column(db.String(160))


class QueueEvent(db.Model):
    __tablename__ = "queue_events"
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.String(36), nullable=False, default=workspace_key)
    kind = db.Column(db.String(12), nullable=False)
    campaign = db.Column(db.Integer, nullable=False)
    recipient = db.Column(db.String(36))
    level = db.Column(db.String(16), nullable=False)
    message = db.Column(db.String(600), nullable=False)
    stamp = db.Column(db.DateTime(timezone=True), default=now, nullable=False)
    __table_args__ = (db.Index("ix_queue_history", "workspace_id", "id"),
                      db.Index("ix_queue_job", "workspace_id", "kind", "campaign", "recipient"))


def record(workspace, job, level, detail=""):
    drip = hasattr(job, "sequence_id")
    db.session.add(QueueEvent(workspace_id=workspace, kind="drip" if drip else "campaign",
        campaign=job.sequence_id if drip else job.campaign_id, recipient=job.contact_id,
        level=level, message=f"{job.address} {detail}".strip()[:600]))


def broker():
    import redis
    from flask import current_app
    return redis.Redis.from_url(current_app.config["REDIS_URL"],socket_connect_timeout=.25,socket_timeout=.45)


@celery_app.task(ignore_result=True)
def worker_snapshot():
    import json
    # Only workers that consume campaign messages can drain that queue.
    inspector = celery_app.control.inspect(timeout=1)
    stats = inspector.stats() or {}
    queues = inspector.active_queues() or {}
    tasks = inspector.active() or {}
    names = [key for key in stats if any(q["name"]=="celery" for q in queues.get(key, []))]
    free = sum(max(0, stats[name]["pool"]["max-concurrency"]-len(tasks[name]))
               for name in names if name in tasks)
    broker().setex("sendra:status:workers", 60, json.dumps(dict(workers=len(names), available=free)))


def notify(workspace):
    from flask import current_app
    if current_app.testing:
        return
    from time import monotonic
    if monotonic() - getattr(notify, "last", 0) < 1:
        return
    notify.last = monotonic()
    try:
        broker().publish("sendra:queue:"+workspace, "updated")
    except Exception:
        # The committed database state will still be read on the next SSE snapshot.
        current_app.logger.warning("Queue notification unavailable")
