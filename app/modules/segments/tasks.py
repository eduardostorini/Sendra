from celery import shared_task
from flask import current_app
from sqlalchemy import delete, insert, literal, select, update

from app.extensions import db
from app.modules.contacts.models import utcnow
from .filters import matching_contacts
from .models import Membership, Segment


@shared_task(ignore_result=True)
def build_segment(segment_id, revision):
    # Claim only the requested version. A previous task cannot publish over an edit.
    current = update(Segment).where(Segment.id == segment_id, Segment.revision == revision)
    claimed = db.session.execute(current.where(Segment.status == "Queued").values(status="Building"))
    db.session.commit()
    if not claimed.rowcount:
        return
    try:
        segment = db.session.get(Segment, segment_id, with_for_update=True)
        if not segment or segment.revision != revision or not segment.dynamic:
            db.session.rollback()
            return
        matches = matching_contacts(segment).subquery()
        db.session.execute(delete(Membership).where(Membership.segment_id == segment_id))
        db.session.execute(insert(Membership).from_select(
            ["segment_id", "contact_id", "added_at"],
            select(literal(segment_id), matches.c.id, literal(utcnow()))
        ))
        segment.status = "Ready"
        segment.refreshed_at = utcnow()
        db.session.commit()
    except Exception:
        db.session.rollback()
        db.session.execute(current.values(status="Failed"))
        db.session.commit()
        current_app.logger.error("Segment build failed for segment %s", segment_id)


def queue_build(segment):
    segment.revision += 1
    segment.status = "Queued"
    db.session.flush()
    job = segment.id, segment.revision
    db.session.commit()
    try:
        build_segment.delay(*job)
    except Exception:
        db.session.execute(update(Segment).where(
            Segment.id == job[0], Segment.revision == job[1], Segment.status == "Queued"
        ).values(status="Failed"))
        db.session.commit()
        current_app.logger.error("Could not enqueue segment %s", job[0])
        return False
    return True


@shared_task(ignore_result=True)
def refresh_segments():
    ids = db.session.scalars(select(Segment.id).where(
        Segment.workspace_id == "default", Segment.revision > 0
    ).order_by(Segment.id)).all()
    for key in ids:
        # Wait for an in-flight publication before scheduling a newer snapshot.
        segment = db.session.get(Segment, key, with_for_update=True, populate_existing=True)
        if segment and segment.dynamic and segment.status != "Queued":
            queue_build(segment)
        else:
            db.session.rollback()


def contacts_changed():
    """Schedule work only when this workspace has dynamic lists."""
    if db.session.scalar(select(Segment.id).where(
        Segment.workspace_id == "default", Segment.revision > 0
    ).limit(1)):
        try:
            refresh_segments.delay()
        except Exception:
            current_app.logger.warning("Segment refresh unavailable. Retry from Segments.")

