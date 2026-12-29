"""Paid work is checkpointed before network I/O. Never retry an ambiguous charge."""

from collections import Counter
from datetime import timedelta

from celery import shared_task
from flask import current_app, g
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.modules.contacts.models import Contact, utcnow
from .insights import buckets
from .models import Run, Chunk, Record, Search
from .provider import ProviderError, filters_for, lookup
from .registry import annotate, import_row, passes, chunks, local_row
from .service import (
    prefix,
    get,
    put,
    seal,
    unseal,
    rate,
    lease,
    provider,
    key_for,
    charge,
    check_budget,
    invalidate,
    permission_for,
    rights,
    connection,
    digest,
    audit,
    ready,
    FRESH,
)


def cache_key(cfg, kind, filters, page):
    return prefix(cfg) + "search:" + digest([kind, filters, page])


def reveal_key(cfg, row, kind):
    return prefix(cfg) + "reveal:" + key_for(row, kind)


def retained(cfg, row, kind):
    """Prefer the workspace's previous reveal. Client-supplied fields never establish a paid cache hit."""
    saved = get(reveal_key(cfg, row, kind))
    if not saved:
        return row
    return {**row, **saved, **{k: row[k] for k in ("contact_id", "kind") if row.get(k)}}


def local_rows(space, keys, kind):
    rows = Contact.query.filter(
        Contact.workspace_id == space, Contact.id.in_(keys), Contact.deleted_at.is_(None)
    ).all()
    if len(rows) != len(set(keys)):
        raise ValueError("Contatos inexistentes, removidos ou de outro workspace.")
    return [local_row(x, kind) for x in rows]


def prepare(cfg, kind, rows, opts):
    """Prepare a server-owned quote, deduplicate its identities and charge only missing details."""
    unique, items, summary = set(), [], Counter()
    reveal = opts.get("reveal")
    for group in chunks(rows, 250):
        restored = [retained(cfg, r, kind) if reveal else r for r in group]
        decorated = annotate(cfg.workspace_id, restored, kind)
        for raw, view in zip(restored, decorated):
            summary["selected"] += 1
            if kind == "person" and view["blocked"]:
                summary["conflict" if view["conflict"] else "blocked"] += 1
                continue
            if opts.get("existing") == "skip" and view["registered"]:
                summary["duplicate"] += 1
                continue
            if view.get("local_id") and kind == "person":
                raw = dict(raw, local_id=view["local_id"])
            key = key_for(raw, kind)
            if key in unique:
                summary["duplicate"] += 1
                continue
            unique.add(key)
            missing = []
            if reveal:
                if kind == "company":
                    if not view.get("enriched"):
                        missing.append("company")
                else:
                    needs_email = not view.get("email") or (
                        opts.get("verified") and view.get("email_status") != "VERIFIED"
                    )
                    if reveal in ("email", "both", "full") and needs_email:
                        missing.append("email")
                    if reveal in ("mobile", "both") and not view.get("phone"):
                        missing.append("mobile")
                    if reveal == "full" and not view.get("enriched"):
                        missing.append("full")
            if missing:
                try:
                    lookup(raw, kind)
                except ValueError:
                    summary["invalid"] += 1
                    continue
                summary["required"] += 1
                summary["estimate"] += 10 if "mobile" in missing else 1
            else:
                summary["cached"] += 1
            # Preserve valid local fields for CRM updates but never promote an unverified address.
            if not raw.get("email") and view.get("email"):
                raw = dict(raw, email=view["email"], email_status=view.get("email_status"))
            if not raw.get("phone") and view.get("phone"):
                raw = dict(raw, phone=view["phone"])
            items.append(dict(row=raw, paid=bool(missing), mobile="mobile" in missing))
    return items, dict(summary)


def new_run(space, user, op, kind, nonce, title, opts, rows):
    existing = Run.query.filter_by(workspace_id=space, user_id=user, nonce=nonce).first()
    if existing:
        return existing
    job = Run(
        workspace_id=space,
        user_id=user,
        operation=op,
        kind=kind,
        nonce=nonce,
        title=title[:190],
        opts=opts,
        total=len(rows),
    )
    db.session.add(job)
    db.session.flush()
    # Different price tiers cannot share a mobile request.
    for paid, mobile in ((False, False), (True, False), (True, True)):
        tier = (r for r in rows if (r.get("paid", False), r.get("mobile", False)) == (paid, mobile))
        for group in chunks(tier, 1 if op == "auto" else 50):
            db.session.add(Chunk(workspace_id=space, run_id=job.id, body=seal(group)))
    audit(space, user, "confirmed", len(rows), info=dict(limit=opts["cap"], operation=op), run_id=job.id)
    db.session.commit()
    submit(job)
    return job


def submit(run):
    if current_app.testing:
        process.run(run.id)
        return
    try:
        process.apply_async(args=(run.id,), queue="imports", retry=False)
    except Exception:
        # Beat will recover queued runs. Never reissue a provider request here.
        current_app.logger.warning("Prospecting run %s waiting for broker", run.id)


def active(job):
    cfg = connection(job.workspace_id)
    if not ready(cfg) or cfg.revision != job.opts["revision"]:
        raise ProviderError("disabled", "A integração mudou. Revise e confirme novamente.", 403)
    if not permission_for(job.operation, job.opts) <= rights(job.workspace_id, job.user_id, cfg):
        raise ProviderError("access", "O acesso deste usuário foi revogado.", 403)
    return cfg


def stamp(run, state, message=""):
    run.state = state
    run.message = message[:330]
    run.pulse = utcnow()
    if state in ("completed", "failed", "cancelled", "review"):
        run.finished = utcnow()
        audit(
            run.workspace_id, run.user_id, state, run.done, info={"operation": run.operation}, run_id=run.id
        )
    db.session.commit()


def search_page(job, part, cfg, rows):
    opts = job.opts
    page = rows[0]["page"]
    filters = filters_for(job.kind, opts["filters"])
    key = cache_key(cfg, job.kind, filters, page)
    cached = None if job.operation == "auto" or opts.get("refresh") else get(key)
    if cached:
        results, meta = cached
        cost = 0
    else:
        checkpoint(cfg, job, part, 1)
        try:
            results, meta, cost = provider(cfg).search(job.kind, filters, page)
        except ProviderError as e:
            if e.code != "not_found":
                raise
            results, meta, cost = [], dict(page=page, total=0, pages=1), 0
        charge(
            cfg,
            job,
            cost,
            "search-" + job.kind,
            len(results),
            dict(page=page, cached=False, sizes=buckets(results)),
        )
        part.body = seal(dict(rows=results, meta=meta))
        part.state = "received"
        db.session.commit()
        put(key, [results, meta])
    if cached:
        audit(
            job.workspace_id, job.user_id, "search-cache", len(results), info=dict(page=page), run_id=job.id
        )
    return results, meta


def checkpoint(cfg, job, part, limit):
    rate(job.workspace_id)
    check_budget(cfg, limit, job)
    part.state = "request"
    job.pulse = utcnow()
    db.session.commit()


def enrich_batch(job, part, cfg, items):
    if not items[0].get("paid"):
        return [x["row"] for x in items]
    rows = [x["row"] for x in items]
    # Re-read cache after taking the workspace lease; another run may have just paid.
    refresh, inputs = [], []
    for i, row in enumerate(rows):
        hit = get(reveal_key(cfg, row, job.kind))
        if (
            hit
            and (not items[i]["mobile"] or hit.get("phone_checked"))
            and (not job.opts.get("verified") or hit.get("email_status") == "VERIFIED")
        ):
            rows[i] = {**row, **hit}
        else:
            refresh.append(i)
            inputs.append(row)
    if not inputs:
        return rows
    mobile = items[0]["mobile"]
    limit = len(inputs) * (10 if mobile else 1)
    checkpoint(cfg, job, part, limit)
    matches, cost = provider(cfg).enrich(job.kind, inputs, mobile, job.opts.get("verified", False))
    if len(matches) != len(inputs) or not 0 <= cost <= limit:
        raise ProviderError("offline", "Custo inesperado. Confira o painel da Prospeo.", 503)
    stats = Counter(job.summary)
    for i, match in zip(refresh, matches):
        if not match:
            rows[i] = {**rows[i], "unmatched": True}
            continue
        old = rows[i]
        merged = {**old, **{k: v for k, v in match.items() if v not in (None, "", [])}}
        if old.get("external") and match.get("external") and match["external"] != old["external"]:
            raise ProviderError("offline", "Identidade retornada divergente.", 503)
        merged.update(enriched=True, phone_checked=bool(mobile or old.get("phone_checked")))
        stats["enriched"] += 1
        stats["emails"] += int(bool(match.get("email")) and not old.get("email"))
        stats["phones"] += int(bool(match.get("phone")) and not old.get("phone"))
        rows[i] = merged
    job.summary = dict(stats)
    charge(
        cfg,
        job,
        cost,
        "enrich-" + job.kind,
        len(inputs),
        dict(mobile=mobile, sizes=buckets(rows), matched=sum(bool(x) for x in matches)),
    )
    # Commit the paid result before local contact changes. A CRM failure only replays local work.
    part.body = seal([dict(row=x) for x in rows])
    part.state = "received"
    db.session.commit()
    for source, i in zip(inputs, refresh):
        row = rows[i]
        if row.get("enriched") and not row.get("unmatched"):
            cached = {k: v for k, v in row.items() if k not in ("contact_id", "local_id", "key", "kind")}
            for alias in (source, row):
                put(reveal_key(cfg, alias, job.kind), cached, FRESH)
    return rows


def persist(job, part, cfg, rows):
    workspace = job.workspace_id
    info = Counter(job.summary)
    logs, errors, display = [], [], []
    for row in rows:
        result, local_id, message = "available", None, ""
        if row.get("unmatched"):
            result, message = "missing", "Sem correspondência na Prospeo."
        if job.opts.get("write") and (not row.get("unmatched") or row.get("email")):
            try:
                with db.session.begin_nested():
                    result, local_id, message = import_row(workspace, job.user_id, row, job.opts)
            except (ValueError, IntegrityError) as exc:
                result = "error"
                message = "Conflito ao gravar no CRM." if isinstance(exc, IntegrityError) else str(exc)[:160]
                errors.append(dict(row=row))
        if local_id:
            row = dict(row, contact_id=local_id)
        if result == "blocked":
            row = {k: v for k, v in row.items() if k not in ("email", "phone")}
        info[result] += 1
        info["listed"] += int(bool(message and local_id))
        logs.append(dict(state=result, person=local_id, reason=message))
        display.append(row)
    if job.opts.get("write"):
        audit(
            workspace, job.user_id, "created", info["created"] - job.summary.get("created", 0), run_id=job.id
        )
        audit(
            workspace,
            job.user_id,
            "crm",
            len(rows),
            info=dict(
                created=info["created"] - job.summary.get("created", 0),
                updated=info["updated"] - job.summary.get("updated", 0),
            ),
            run_id=job.id,
        )
    part.body = seal(display)
    part.failures = seal(errors) if errors else None
    part.logs = logs
    part.state = "done"
    job.summary = dict(info)
    job.done += len(rows)


def execute(job, part):
    space = job.workspace_id
    group = unseal(part.body)
    with lease(space, "spending", 180):
        cfg = active(job)
        if job.operation in ("search", "auto"):
            rows, meta = (
                (group["rows"], group["meta"])
                if part.state == "received"
                else search_page(job, part, cfg, group)
            )
            visible = annotate(space, rows, job.kind)
            indices = [
                i for i, row in enumerate(visible) if passes(row, job.opts["filters"].get("internal", {}))
            ]
            part.body = seal([rows[i] for i in indices])
            part.logs = [
                dict(
                    state="page",
                    reason="Página " + str(meta["page"]) + " · " + str(len(indices)) + " resultados locais",
                )
            ]
            part.state = "done"

            job.summary = dict(
                meta,
                found=job.summary.get("found", 0) + len(rows),
                shown=job.summary.get("shown", 0) + len(indices),
            )
            job.done += 1
            if job.operation == "auto" and job.done >= meta["pages"]:
                job.total = job.done
                db.session.execute(
                    delete(Chunk).where(
                        Chunk.run_id == job.id,
                        Chunk.workspace_id == space,
                        Chunk.state == "ready",
                        Chunk.id != part.id,
                    )
                )
        else:
            rows = enrich_batch(job, part, cfg, group)
            persist(job, part, cfg, rows)
        job.pulse = utcnow()
        db.session.commit()


@shared_task(ignore_result=True, name="app.prospecting.tasks.process", acks_late=True)
def process(key):
    # Scope existing Sendra services exactly like a browser request, without a user session.
    with current_app.test_request_context("/s/prospecting/worker"):
        job = db.session.get(Run, key)
        if not job:
            return
        g.workspace_id = job.workspace_id
        g.workspace_models = tuple(m.class_ for m in db.Model.registry.mappers if "workspace_id" in m.columns)
        try:
            with lease(job.workspace_id, "job:" + key, 240):
                work(key)
        except ProviderError as error:
            db.session.rollback()
            job = db.session.get(Run, key)
            if job.state == "queued":
                job.message = str(error)
                db.session.commit()


def work(key):
    job = Run.query.filter_by(id=key).with_for_update().first()
    if not job or job.state != "queued":
        db.session.rollback()
        return
    job.started = job.started or utcnow()
    stamp(job, "running")
    for _ in range(10):
        db.session.expire_all()
        job = db.session.get(Run, key)
        if job.state != "running":
            return
        part = (
            Chunk.query.filter(
                Chunk.run_id == key,
                Chunk.workspace_id == job.workspace_id,
                Chunk.state.in_(("request", "ready", "received")),
            )
            .order_by(Chunk.id)
            .first()
        )
        if not part:
            stamp(job, "completed")
            return
        if part.state == "request":
            stamp(job, "review", "Confirme o consumo no provedor. O lote não será reenviado automaticamente.")
            return
        part_id = part.id
        try:
            execute(job, part)
        except Exception as exc:
            db.session.rollback()
            job = db.session.get(Run, key)
            part = db.session.get(Chunk, part_id)
            if isinstance(exc, ProviderError):
                cfg = connection(job.workspace_id)
                if cfg:
                    invalidate(cfg, exc)
                if exc.code in ("limit", "busy") and job.opts.get("retries", 0) < 3:
                    job.opts = dict(job.opts, retries=job.opts.get("retries", 0) + 1)
                    if part.state == "request":
                        part.state = "ready"
                    stamp(job, "queued", str(exc))
                    if not current_app.testing:
                        process.apply_async(args=(key,), countdown=60, queue="imports")
                    return
                message = str(exc)
                if exc.code not in ("offline", "unknown") and part.state == "request":
                    part.state = "ready"
            else:
                current_app.logger.error("Prospeo job %s: %s", key, type(exc).__name__)
                message = "Não foi possível concluir o lote. Revise o histórico."
            uncertain = part.state == "request"
            if job.state == "running":
                stamp(job, "review" if uncertain else "failed", message)
            else:
                db.session.commit()
            return
    if job.state == "running":
        stamp(job, "queued")
        submit(job)


@shared_task(ignore_result=True, name="app.prospecting.tasks.tick")
def tick():
    now = utcnow()
    # A run commits before dispatch. Claim one search at a time so later locks remain valid.
    for _ in range(40):
        item = (
            Search.query.filter(Search.frequency != "", Search.due <= now)
            .order_by(Search.due)
            .with_for_update(skip_locked=True)
            .first()
        )
        if not item:
            break
        space = item.workspace_id
        # Debit at most the explicitly approved budget per run. Never import or send automatically.
        cfg = connection(space)
        owner = item.user_id
        if not ready(cfg) or not {"schedule", "spend", "read"} <= rights(space, owner, cfg):
            item.frequency = ""
            item.due = None
            db.session.commit()
            continue
        scheduled = item.due.isoformat()
        item.due = next_refresh(now, item.frequency)
        nonce = digest([item.id, scheduled])
        opts = dict(
            filters=unseal(item.filters["sealed"]),
            page=1,
            revision=cfg.revision,
            cap=item.budget,
            search=item.id,
        )
        new_run(
            space,
            owner,
            "auto",
            item.kind,
            nonce,
            item.name,
            opts,
            [dict(page=n) for n in range(1, item.budget + 1)],
        )
    db.session.commit()
    # Only safe states are eligible for recovery after a worker crash.
    for job in Run.query.filter(
        Run.state.in_(("running", "queued")), Run.pulse < now - timedelta(minutes=6)
    ).limit(50):
        job.state = "queued"
        job.pulse = now
        db.session.commit()
        submit(job)
    expired = select(Run.id).where(Run.created < now - timedelta(days=1))
    db.session.execute(delete(Chunk).where(Chunk.run_id.in_(expired)))
    db.session.execute(delete(Record).where(Record.created < now - timedelta(days=365)))
    db.session.commit()


def next_refresh(start, frequency):
    if frequency == "monthly":
        from calendar import monthrange

        year, month = start.year + int(start.month == 12), start.month % 12 + 1
        return start.replace(year=year, month=month, day=min(start.day, monthrange(year, month)[1]))
    return start + timedelta(days={"daily": 1, "weekly": 7}[frequency])
