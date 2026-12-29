from flask import current_app, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select

from app.extensions import db, workspace_key
from app.modules.contacts.models import BackgroundJob, Contact
from .models import Membership, Segment
from .tasks import MAX_PARTS, SPLIT_JOB, part_count, split_segment


def tools():
    workspace = workspace_key()
    jobs = BackgroundJob.query.filter_by(workspace_id=workspace, type=SPLIT_JOB)
    if request.method == "GET":
        key = request.args.get("job")
        job = jobs.filter_by(id=key).first() if key else jobs.order_by(BackgroundJob.created_at.desc()).first()
        if job and job.status == "Queued":
            return render_template("settings/tools.html", title="Ferramentas", active="settings", job=job)

    counts = select(Membership.segment_id, func.count().label("total")).join(
        Contact, Contact.id == Membership.contact_id
    ).where(Contact.workspace_id == workspace, Contact.deleted_at.is_(None)).group_by(
        Membership.segment_id
    ).subquery()
    sources = Segment.query.filter_by(workspace_id=workspace).outerjoin(
        counts, Segment.id == counts.c.segment_id
    ).add_columns(func.coalesce(counts.c.total, 0)).order_by(Segment.name).all()
    if request.method == "POST":
        key = request.form.get("source", type=int)
        mode = request.form.get("mode")
        value = request.form.get("value", type=int)
        try:
            source, total = next(((s, n) for s, n in sources if s.id == key), (None, 0))
            if not source or source.status != "Ready":
                raise ValueError("Selecione uma lista disponível.")
            if not value or value > 2147483647:
                raise ValueError("Informe um número válido.")
            part_count(total, mode, value)
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("tools"), 303)
        job = BackgroundJob(workspace_id=workspace, type=SPLIT_JOB, status="Queued",
                            metadata_json=dict(source=key, name=source.name, total=total, mode=mode, value=value))
        db.session.add(job)
        db.session.flush()
        job_id = job.id
        db.session.commit()
        if total <= 10000:
            split_segment.run(job_id)
        else:
            try:
                split_segment.delay(job_id)
            except Exception:
                current_app.logger.exception("Could not enqueue segment split %s", job_id)
                db.session.execute(db.update(BackgroundJob).where(
                    BackgroundJob.id == job_id, BackgroundJob.status == "Queued"
                ).values(status="Failed", metadata_json={**job.metadata_json, "error": "Fila indisponível. Tente novamente."}))
                db.session.commit()
        return redirect(url_for("tools", job=job_id), 303)
    return render_template("settings/tools.html", title="Ferramentas", active="settings",
                           sources=sources, job=job, limit=MAX_PARTS)
