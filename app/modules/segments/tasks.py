from celery import shared_task
from flask import current_app
from sqlalchemy import case, delete, func, insert, literal, select, update
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.modules.contacts.models import BackgroundJob, Contact, utcnow
from app.modules.contacts.role_emails import scan_role_emails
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
def refresh_segments(workspace_id=None):
    # Older producers queued one refresh per contact change with a workspace argument.
    # The periodic sweep supersedes those messages still waiting in the broker.
    if workspace_id is not None:
        return
    ids = db.session.scalars(select(Segment.id).where(
        Segment.revision > 0
    ).order_by(Segment.id)).all()
    for key in ids:
        # Wait for an in-flight publication before scheduling a newer snapshot.
        segment = db.session.get(Segment, key, with_for_update=True, populate_existing=True)
        if segment and segment.dynamic and segment.status not in ("Queued", "Building"):
            queue_build(segment)
        else:
            db.session.rollback()

    # Publish the same classification used by dynamic filters every 15 minutes.
    for workspace in db.session.scalars(select(Contact.workspace_id).distinct()).all():
        try:
            scan_role_emails.run(workspace)
        except Exception:
            db.session.rollback()
            current_app.logger.exception("Role email scan failed for workspace %s", workspace)


SPLIT_JOB = "Dividir lista"
MAX_PARTS = 1000


def members_of(workspace, source_id):
    return select(Membership.contact_id).join(Contact, Contact.id == Membership.contact_id).where(
        Membership.segment_id == source_id, Contact.workspace_id == workspace, Contact.deleted_at.is_(None)
    )


def part_count(total, mode, value):
    if not total:
        raise ValueError("A lista está vazia.")
    if mode not in ("parts", "size") or value < 1:
        raise ValueError("Escolha a forma de divisão e informe um número positivo.")
    parts = value if mode == "parts" else (total + value - 1) // value
    if parts < 2 or parts > total:
        raise ValueError("A divisão deve gerar pelo menos duas listas com contatos.")
    if parts > MAX_PARTS:
        raise ValueError(f"Crie até {MAX_PARTS} listas por divisão.")
    return parts


@shared_task(ignore_result=True, queue="segments")
def split_segment(job_id):
    job = db.session.get(BackgroundJob, job_id, with_for_update=True)
    if not job or job.type != SPLIT_JOB or job.status != "Queued":
        db.session.rollback()
        return
    info = job.metadata_json
    try:
        source = Segment.query.filter_by(workspace_id=job.workspace_id, id=info["source"]).with_for_update().first()
        if not source or source.status != "Ready" or source.name != info["name"]:
            raise ValueError("A lista mudou ou está em atualização. Selecione a origem novamente.")
        members = members_of(job.workspace_id, source.id)
        total = db.session.scalar(select(func.count()).select_from(members.subquery()))
        if total != info["total"]:
            raise ValueError("A quantidade de contatos mudou. Confira a lista e tente novamente.")
        value = info["value"]
        parts = part_count(total, info["mode"], value)
        prefix = source.name[:120 - len(f" - {parts}")].rstrip()
        outputs = [Segment(name=f"{prefix} - {i}", workspace_id=job.workspace_id)
                   for i in range(1, parts + 1)]
        db.session.add_all(outputs)
        db.session.flush()
        # Partition in the database, without loading the contact list into Python.
        order = Membership.contact_id
        if info["mode"] == "parts":
            bucket = func.ntile(parts).over(order_by=order)
        else:
            bucket = (func.row_number().over(order_by=order) - 1) // value + 1
        ranked = members.add_columns(bucket.label("bucket")).subquery()
        destinations = {i: item.id for i, item in enumerate(outputs, 1)}
        rows = select(case(destinations, value=ranked.c.bucket), ranked.c.contact_id, literal(utcnow()))
        result = db.session.execute(insert(Membership.__table__).from_select(
            ["segment_id", "contact_id", "added_at"], rows))
        if result.rowcount not in (-1, total):
            raise ValueError("A lista mudou durante a divisão. Tente novamente.")
        job.metadata_json = {**info, "parts": parts, "prefix": prefix}
        job.status, job.progress = "Completed", 100
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        if isinstance(exc, IntegrityError):
            message = "Já existe uma lista com esse nome e número. Confira as listas existentes."
        elif isinstance(exc, ValueError):
            message = str(exc)
        else:
            current_app.logger.exception("Segment split failed for job %s", job_id)
            message = "Não foi possível dividir a lista. Tente novamente."
        job.status = "Failed"
        job.metadata_json = {**info, "error": message}
        db.session.commit()

