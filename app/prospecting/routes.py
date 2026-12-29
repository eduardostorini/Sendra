"""Prospeo user actions. Opening a view never invokes a billable endpoint."""

import csv
import io
import json
import re
import secrets
import time
from datetime import timezone
from zipfile import ZipFile, BadZipFile

from flask import (
    Response,
    abort,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    stream_with_context,
    url_for,
)
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import delete, select, func
from sqlalchemy.exc import IntegrityError

from app.extensions import db, workspace_key
from app.modules.contacts.models import Tag, utcnow
from app.modules.contacts.imports import read_rows
from app.modules.contacts.validators import safe_csv_value
from app.modules.drip.models import Sequence
from app.modules.emails.models import EmailDraft
from app.modules.segments.models import Segment, Membership
from . import bp
from .models import Connection, Search, Run, Chunk
from .service import (
    SCOPES,
    actor,
    users,
    rights,
    authorize,
    audit,
    check_budget,
    connection,
    digest,
    get,
    iso,
    invalidate,
    keep,
    lease,
    meter,
    permission_for,
    picked,
    prefix,
    provider,
    put,
    rate,
    ready,
    seal,
    sync,
    unseal,
)
from .provider import (
    FIELDS,
    RANGES,
    LOCAL,
    SUGGEST_FOR,
    Prospeo,
    ProviderError,
    filters_for,
    clean,
    domain,
    interpret,
    linkedin,
    lookup,
)
from .registry import annotate, chunks, eligible, email, details, permitted_list
from .tasks import cache_key, local_rows, new_run, next_refresh, prepare, retained, submit

BASE = "/s/prospecting"
PAGES = dict(
    people="Pessoas",
    companies="Empresas",
    credits="Consumo de créditos",
)
ACCESS = dict(
    read="Consultar",
    spend="Usar créditos",
    **{"import": "Gravar no CRM", "export": "Exportar"},
    schedule="Agendar",
)
KIND = ("person", "company")
TERMINAL = {"completed", "failed", "cancelled", "review"}


def payload():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


def positive(value, maximum=10000):
    if type(value) != int or not 1 <= value <= maximum:
        raise ValueError("Verifique quantidades e limites.")
    return value


def kind_of(data):
    kind = data.get("kind", "person")
    if kind not in KIND:
        abort(400)
    return kind


def config_data(cfg):
    return dict(**meter(cfg), revision=cfg.revision if cfg else 0)


@bp.app_context_processor
def navigation():
    if not g.get("workspace_id") or not g.get("user") and not current_app.testing:
        return {}
    space = workspace_key()
    cfg = connection(space)
    if ready(cfg) and "read" in rights(space, actor(), cfg):
        return dict(prospect_menu=PAGES, prospect_credits=cfg.account.get("remaining", 0))
    return {}


@bp.errorhandler(ProviderError)
def provider_error(error):
    db.session.rollback()
    return jsonify(error=str(error), code=error.code), error.status


@bp.errorhandler(ValueError)
@bp.errorhandler(TypeError)
@bp.errorhandler(KeyError)
def bad_value(error):
    db.session.rollback()
    msg = (
        str(error)
        if type(error) == ValueError and not isinstance(error, UnicodeError)
        else "Confira os valores informados."
    )
    return jsonify(error=msg[:250]), 400


@bp.errorhandler(IntegrityError)
def duplicate(error):
    db.session.rollback()
    return jsonify(error="Este registro já existe. Recarregue a página."), 409


@bp.before_request
def before():
    if request.content_length and request.content_length > 13 * 1024 * 1024:
        abort(413)
    if request.endpoint not in ("prospecting.settings", "prospecting.configure"):
        authorize("read")


@bp.after_request
def private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


def lookups(workspace):
    return dict(
        segments=[
            dict(id=r.id, name=r.name, dynamic=r.dynamic)
            for r in Segment.query.filter_by(workspace_id=workspace, status="Ready").order_by(Segment.name)
        ],
        campaigns=[
            dict(id=x.id, name=x.internal_name)
            for x in EmailDraft.query.filter_by(
                workspace_id=workspace, is_campaign=True, cancelled=False
            ).order_by(EmailDraft.internal_name)
        ],
        drips=[
            dict(id=x.id, name=x.name)
            for x in Sequence.query.join(Segment, Segment.id == Sequence.list_id)
            .filter(Sequence.status == "Draft", Segment.workspace_id == workspace)
            .order_by(Sequence.name)
        ],
        tags=[t.name for t in Tag.query.filter_by(workspace_id=workspace).order_by(Tag.name).limit(500)],
    )


def show(tab):
    cfg = authorize("manage", connected=False) if tab == "settings" else authorize("read")
    space, user = workspace_key(), actor()
    grants = rights(space, user, cfg)
    listing = [dict(id=x.id, name=x.name) for x in users(space)]
    common = dict(
        tab=tab,
        config=config_data(cfg),
        grants=sorted(grants),
        workspace=space,
        user=user,
        members=listing,
        owner=cfg.owner if cfg else user,
        scopes=ACCESS,
        nav=PAGES,
    )
    if tab == "settings":
        common["access"] = cfg.grants if cfg else {}
    else:
        common.update(lookups(space))
        common.update(fields=FIELDS, ranges=RANGES, local=LOCAL, suggest=SUGGEST_FOR)
    return render_template(
        "prospecting.html",
        data=common,
        active="settings" if tab == "settings" else "prospecting",
        title=PAGES.get(tab, "Prospeo"),
        tab=tab,
    )


@bp.get("/s/settings/integrations/prospeo", strict_slashes=False)
def settings():
    return show("settings")


@bp.get(BASE, strict_slashes=False)
@bp.get(BASE + "/<tab>")
def view(tab="people"):
    if tab in {"overview", "lists", "saved", "enrichment", "history", "imports"}:
        return redirect(BASE + "/people")
    if tab not in PAGES:
        abort(404)
    return show(tab)


@bp.post("/s/settings/integrations/prospeo")
def configure():
    user, space = actor(), workspace_key()
    authorize("manage", connected=False)
    data = payload()
    action = data.get("action")
    with lease(space, "spending"):
        cfg = connection(space, lock=True)
        if cfg and data.get("revision", cfg.revision) != cfg.revision:
            abort(409)
        if action == "disconnect":
            if cfg:
                cfg.secret = None
                cfg.enabled = False
                cfg.revision += 1
                cfg.state = "disconnected"
                cfg.account = {}
                cfg.synced = None
                revoke(space)
        elif action == "permissions":
            if not cfg:
                abort(409)
            values = data["access"]
            if not isinstance(values, dict):
                abort(400)
            members = {str(x.id) for x in users(space) if x.id != cfg.owner}
            if not set(values) <= members or not all(
                isinstance(x, list) and set(x) <= set(SCOPES) for x in values.values()
            ):
                abort(400)
            cfg.grants = values
        elif action == "disable":
            if not cfg:
                abort(409)
            cfg.state = "disabled"
            cfg.revision += 1
            cfg.enabled = False
            revoke(space)
        elif action in ("save", "test", "sync"):
            key = clean(data.get("key"), 512)
            if key and not re.fullmatch(r"[!-~]{8,512}", key):
                raise ValueError("Confira o formato da API Key.")
            if not key:
                if not cfg or not cfg.secret:
                    raise ValueError("Informe a API Key.")
                key = unseal(cfg.secret)
            encrypted = seal(key)
            same = bool(cfg and cfg.secret and secrets.compare_digest(unseal(cfg.secret), key))
            rate(space)
            try:
                balance = Prospeo(key).account()
            except ProviderError as exc:
                if same:
                    invalidate(cfg, exc)
                    if not cfg.enabled:
                        revoke(space)
                audit(space, user, "connection-failed", info=dict(code=exc.code))
                db.session.commit()
                raise
            if action == "test" and not same:
                return jsonify(valid=True, account=balance)
            if not cfg:
                cfg = Connection(workspace_id=space, owner=user, revision=1, grants={})
                db.session.add(cfg)
            elif not same:
                cfg.revision += 1
                revoke(space)
            cfg.secret = encrypted
            cfg.account = balance
            cfg.synced = utcnow()
            if action == "save":
                cfg.enabled = bool(data.get("enabled", True))
                if same and not cfg.enabled:
                    cfg.revision += 1
                    revoke(space)
            cfg.state = "connected" if cfg.enabled else "disabled"
        else:
            abort(400)
        audit(space, user, "settings:" + action)
        db.session.commit()
        return jsonify(config=config_data(cfg))


def revoke(space):
    Search.query.filter_by(workspace_id=space).update(dict(frequency="", due=None), synchronize_session=False)
    Run.query.filter(Run.workspace_id == space, Run.state.in_(("running", "queued", "paused"))).update(
        dict(state="cancelled", finished=utcnow(), message="Integração desconectada."),
        synchronize_session=False,
    )
    db.session.execute(delete(Chunk).where(Chunk.workspace_id == space))


@bp.post(BASE + "/api/sync")
def refresh_account():
    cfg = authorize("read")
    with lease(cfg.workspace_id, "spending"):
        try:
            rate(cfg.workspace_id)
            sync(cfg)
        except ProviderError as exc:
            invalidate(cfg, exc)
            db.session.commit()
            raise
        db.session.commit()
    return jsonify(config_data(cfg))


@bp.get(BASE + "/api/suggestions")
def suggestions():
    cfg = authorize("read")
    name = request.args.get("field", "")
    term = clean(request.args.get("q"), 120)
    if name not in set(SUGGEST_FOR.values()) or len(term) < 2:
        return jsonify([])
    key = prefix(cfg) + "suggest:" + digest([name, term.lower()])
    values = get(key)
    if values is None:
        rate(cfg.workspace_id)
        try:
            values = provider(cfg).suggest(name, term)
        except ProviderError as exc:
            invalidate(cfg, exc)
            db.session.commit()
            raise
        put(key, values, 21600)
    return jsonify(values)


def check_filters(kind, values, space):
    conditions = values.get("internal", {})
    if not isinstance(conditions, dict) or not set(conditions) <= set(LOCAL) | {"pressure", "lists"}:
        raise ValueError("Filtros internos inválidos.")
    for field, value in conditions.items():
        if field == "pressure":
            if (
                not isinstance(value, list)
                or len(value) != 2
                or not 0 <= int(value[0]) <= int(value[1]) <= 100
            ):
                raise ValueError("Use saturação entre 0 e 100.")
        elif field == "lists":
            for number in value:
                permitted_list(space, number)
        elif value not in ("yes", "no", ""):
            raise ValueError("Filtro do CRM inválido.")
    return filters_for(kind, values)


@bp.post(BASE + "/api/interpret")
def smart():
    data = payload()
    values = interpret(data["text"], kind_of(data))
    local = values.get("internal", {})
    if local.get("lists"):
        names = [str(v).lower() for v in local["lists"]]
        local["lists"] = db.session.scalars(
            select(Segment.id).where(
                Segment.workspace_id == workspace_key(), func.lower(Segment.name).in_(names)
            )
        ).all()
        if not local["lists"]:
            raise ValueError("Lista não encontrada. Revise a seleção de listas.")
    return jsonify(filters=values, review=True)


def owned_search(key, shared=False):
    row = Search.query.filter_by(id=key, workspace_id=workspace_key()).first_or_404()
    if row.user_id != actor() and not (shared and actor() in row.shared):
        abort(404)
    return row


def search_json(row):
    return dict(
        id=row.id,
        name=row.name,
        kind=row.kind,
        filters=unseal(row.filters["sealed"]),
        shared=row.shared if row.user_id == actor() else [],
        owner=row.user_id,
        frequency=row.frequency,
        budget=row.budget,
        due=iso(row.due),
        created=iso(row.created),
    )


@bp.get(BASE + "/api/searches")
def searches():
    q = Search.query.filter_by(workspace_id=workspace_key()).order_by(Search.created.desc())
    return jsonify([search_json(row) for row in q if row.user_id == actor() or actor() in row.shared])


@bp.post(BASE + "/api/searches")
def save_search():
    data = payload()
    cfg = authorize("read")
    key = data.get("id")
    row = owned_search(key) if key else Search(workspace_id=cfg.workspace_id, user_id=actor())
    name = clean(data["name"], 150)
    if not name:
        raise ValueError("Informe um nome.")
    kind = kind_of(data)
    check_filters(kind, data["filters"], cfg.workspace_id)
    frequency = data.get("frequency", "")
    if frequency:
        authorize("schedule", "spend")
        if frequency not in ("daily", "weekly", "monthly") or data.get("approved") is not True:
            raise ValueError("Confirme a frequência e o teto de créditos.")
        row.budget = positive(data["budget"], 100)
        row.due = next_refresh(utcnow(), frequency)
    else:
        row.budget = 0
        row.due = None
    allowed = {u.id for u in users(cfg.workspace_id) if "read" in rights(cfg.workspace_id, u.id, cfg)}
    shared = list(set(data.get("shared") or []))
    if not set(shared) <= allowed:
        abort(403)
    row.name, row.kind, row.frequency, row.shared = name, kind, frequency, shared
    row.filters = dict(sealed=seal(data["filters"]))
    db.session.add(row)
    db.session.flush()
    audit(
        cfg.workspace_id,
        actor(),
        "search-saved",
        info=dict(id=row.id, frequency=frequency, budget=row.budget),
    )
    db.session.commit()
    return jsonify(search_json(row))


@bp.delete(BASE + "/api/searches/<key>")
def remove_search(key):
    row = owned_search(key)
    db.session.delete(row)
    audit(workspace_key(), actor(), "search-deleted", info={"id": key})
    db.session.commit()
    return jsonify(ok=True)


def job(key, lock=False):
    query = Run.query.filter_by(id=key, workspace_id=workspace_key(), user_id=actor())
    return (query.with_for_update() if lock else query).first_or_404()


def parse_file():
    """Use the existing CSV parser and bound decompression for Excel uploads."""
    file = request.files.get("file")
    if not file:
        raise ValueError("Selecione um arquivo.")
    raw = file.read(12 * 1024 * 1024 + 1)
    if len(raw) > 12 * 1024 * 1024:
        raise ValueError("Arquivo acima de 12 MB.")
    ext = (file.filename or "").rpartition(".")[2].lower()
    if ext == "xlsx":
        try:
            with ZipFile(io.BytesIO(raw)) as archive:
                if sum(x.file_size for x in archive.infolist()) > 80_000_000:
                    raise ValueError("Planilha acima do limite.")
            book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
            sheet = book.active
            if sheet.max_column and sheet.max_column > 150:
                raise ValueError("Use no máximo 150 colunas.")
            records = sheet.iter_rows(values_only=True)
            header = next(records, [])
        except (BadZipFile, InvalidFileException, KeyError):
            raise ValueError("Escolha uma planilha XLSX válida.") from None
    elif ext == "csv":
        header, records = read_rows(raw, ext)
    else:
        raise ValueError("Envie CSV ou XLSX.")
    names = {
        "nome": "name",
        "nome completo": "name",
        "full name": "name",
        "name": "name",
        "e-mail": "email",
        "email": "email",
        "linkedin": "linkedin",
        "url do linkedin": "linkedin",
        "linkedin_url": "linkedin",
        "company": "company",
        "empresa": "company",
        "domínio": "domain",
        "dominio": "domain",
        "domain": "domain",
        "company_domain": "domain",
        "website": "domain",
        "company_website": "domain",
        "company_name": "company",
        "full_name": "name",
        "company_linkedin_url": "linkedin",
    }
    fields = [names.get(clean(v).lower()) for v in header]
    allowed = any(fields)
    if not allowed:
        raise ValueError("Use colunas email, linkedin, nome, domínio ou empresa.")
    rows = []
    kind = kind_of(request.form)
    for index, row in enumerate(records, 2):
        if index > 10001:
            raise ValueError("Divida o arquivo em lotes de até 10 mil linhas.")
        data = {k: clean(v, 500) for k, v in zip(fields, row) if k and v}
        if data:
            rows.append(manual(data, kind))
    if ext == "xlsx":
        book.close()
    return kind, rows


def manual(data, kind):
    from .provider import url

    row = dict(
        kind=kind,
        email=email(data.get("email")) if data.get("email") else "",
        linkedin=linkedin(data.get("linkedin")) if kind == "person" else url(data.get("linkedin"), True),
        name=clean(data.get("name")),
        company=clean(data.get("company") or (data.get("name") if kind == "company" else "")),
        domain=domain(data.get("domain")),
    )
    lookup(row, kind)
    return row


@bp.post(BASE + "/api/upload")
def upload():
    cfg = authorize("import")
    kind, rows = parse_file()
    if not rows:
        raise ValueError("Arquivo sem contatos.")
    token = secrets.token_hex(16)
    put(prefix(cfg) + str(actor()) + ":file:" + token, dict(kind=kind, rows=rows), 3600)
    return jsonify(file=token, total=len(rows), kind=kind)


def source_rows(cfg, data, kind):
    if data.get("file"):
        file = get(prefix(cfg) + str(actor()) + ":file:" + data["file"])
        if not file or file["kind"] != kind:
            raise ValueError("Arquivo expirado.")
        return file["rows"]
    if data.get("contacts"):
        params = data["contacts"]
        if not isinstance(params, dict) or not any(params.get(k) for k in ("q", "company", "list", "all")):
            raise ValueError("Escolha um contato, uma empresa ou uma lista.")
        records = eligible(cfg.workspace_id, params)
        ids = db.session.scalars(records.limit(10001)).all()
        if len(ids) > 10000:
            raise ValueError("Divida a seleção em grupos de até 10 mil.")
        return [r for batch in chunks(ids) for r in local_rows(cfg.workspace_id, batch, kind)]
    if data.get("manual"):
        return [manual(data["manual"], kind)]
    if data.get("retry"):
        previous = job(data["retry"])
        if (
            previous.operation in ("search", "auto")
            or previous.kind != kind
            or previous.state not in ("completed", "failed", "cancelled")
        ):
            raise ValueError("Este lote precisa de revisão.")
        rows = []
        for c in Chunk.query.filter_by(workspace_id=cfg.workspace_id, run_id=previous.id):
            if c.failures:
                rows.extend(r["row"] for r in unseal(c.failures))
            if c.state in ("ready", "received") and c.body:
                rows.extend(r["row"] for r in unseal(c.body))
        return rows
    return picked(cfg, actor(), kind, data["keys"])


def destinations(space, data):
    opts = {
        key: bool(data.get(key, default))
        for key, default in dict(fill=True, overwrite=False, associate=True, verified=False).items()
    }
    if opts["overwrite"] and data.get("replace_confirmed") is not True:
        raise ValueError("Confirme a substituição de campos preenchidos.")
    if data.get("existing", "merge") not in ("skip", "merge"):
        abort(400)
    opts["existing"] = data.get("existing", "merge")
    opts["lists"] = sorted({permitted_list(space, k, manual=True).id for k in data.get("lists", [])})
    opts["tags"] = list(dict.fromkeys(clean(v, 80) for v in data.get("tags", []) if clean(v)))
    if len(opts["lists"]) > 30 or len(opts["tags"]) > 40:
        raise ValueError("Limite de 30 listas e 40 tags por operação.")
    name = clean(data.get("new_list"), 120)
    if name:
        opts.update(new_list=name, description=clean(data.get("description"), 500))
    if data.get("campaign"):
        draft = EmailDraft.query.filter_by(
            id=int(data["campaign"]), workspace_id=space, is_campaign=True, cancelled=False
        ).first_or_404()
        from app.modules.emails.models import CampaignDelivery

        if CampaignDelivery.query.filter_by(campaign_id=draft.id).first():
            raise ValueError("Use um rascunho de campanha sem envios.")
        opts["campaign"] = draft.id
        opts.setdefault("new_list", "Prospeo · " + draft.internal_name[:81] + " · " + secrets.token_hex(3))
    if data.get("drip"):
        draft = (
            Sequence.query.join(Segment, Sequence.list_id == Segment.id)
            .filter(
                Sequence.id == int(data["drip"]), Segment.workspace_id == space, Sequence.status == "Draft"
            )
            .first_or_404()
        )
        dest = permitted_list(space, draft.list_id, manual=True)
        opts["lists"] = sorted(set(opts["lists"] + [dest.id]))
        opts["drip"] = draft.id
    return opts


def estimate_request(cfg, data):
    space, user = cfg.workspace_id, actor()
    operation = data["operation"]
    kind = kind_of(data)
    opts = dict(revision=cfg.revision)
    title = clean(data.get("title"), 140)
    if operation == "search":
        page = positive(data.get("page", 1), 1000)
        filters = data["filters"]
        if not isinstance(filters, dict):
            abort(400)
        external = check_filters(kind, filters, space)
        cached = get(cache_key(cfg, kind, external, page))
        opts.update(page=page, filters=filters, refresh=bool(data.get("refresh")))
        amount = 0 if cached and not opts["refresh"] else 1
        summary = dict(
            selected=1, estimate=amount, pages=1, page=page, cached=int(not amount), required=amount
        )
        batch = [{"page": page}]
        title = title or ("Pesquisa de pessoas" if kind == "person" else "Pesquisa de empresas")
    else:
        if operation not in ("import", "enrich", "update") or operation == "import" and kind != "person":
            abort(400)
        opts["write"] = operation in ("update", "import")
        if opts["write"]:
            authorize("import")
            opts.update(destinations(space, data))
        reveal = data.get("reveal", "")
        if reveal not in ("", "email", "mobile", "both", "full") or not reveal and operation != "import":
            raise ValueError("Escolha o tipo de enriquecimento.")
        if reveal:
            authorize("spend")
        opts.update(reveal=reveal, verified=data.get("verified") is True)
        candidates = source_rows(cfg, data, kind)
        batch, summary = prepare(cfg, kind, candidates, opts)
        amount = summary.get("estimate", 0)
        title = title or ("Importação" if operation == "import" else "Enriquecimento")
        if not batch:
            raise ValueError("Nenhum registro elegível. Verifique contatos, duplicatas e bloqueios.")
    if amount:
        authorize("spend")
    opts.update(cap=amount, quote=summary)
    return dict(
        space=space,
        user=user,
        kind=kind,
        opts=opts,
        operation=operation,
        rows=batch,
        title=title,
        limit=amount,
        revision=cfg.revision,
    )


@bp.post(BASE + "/api/estimate")
def estimate():
    cfg = authorize("read")
    data = payload()
    quote = estimate_request(cfg, data)
    amount = quote["limit"]
    user = actor()
    value = secrets.token_urlsafe(24)
    # Only a server-created quote can authorize a debit. Quotes expire after 15 minutes.
    put(prefix(cfg) + str(user) + ":quote:" + value, quote, 900)
    remaining = cfg.account.get("remaining", 0)
    return jsonify(
        token=value,
        amount=amount,
        remaining=remaining,
        after=remaining - amount,
        stats=quote["opts"]["quote"],
        eligible=len(quote["rows"]),
        enough=amount <= remaining,
    )


@bp.post(BASE + "/api/confirm")
def confirm():
    cfg = authorize("read")
    key, user = cfg.workspace_id, actor()
    body = payload()
    token = body.get("token", "")
    if not isinstance(token, str) or not re.fullmatch(r"[\w-]{32}", token):
        abort(400)
    with lease(key, "confirm:" + token):
        previous = Run.query.filter_by(user_id=user, workspace_id=key, nonce=token).first()
        if previous:
            return jsonify(dump_run(previous))
        quote = get(prefix(cfg) + str(user) + ":quote:" + token)
        if not quote or quote["user"] != user or quote["space"] != key or quote["revision"] != cfg.revision:
            raise ValueError("Estimativa expirada. Revise a seleção.")
        if body.get("max_cost") != quote["limit"] or body.get("approved") is not True:
            raise ValueError("Confirme o limite apresentado antes de continuar.")
        opts = quote["opts"]
        authorize(*permission_for(quote["operation"], opts))
        if quote["limit"]:
            # Refresh before the first debit after renewal or an external team purchase.
            with lease(key, "spending"):
                rate(key)
                try:
                    sync(cfg)
                except ProviderError as exc:
                    invalidate(cfg, exc)
                    db.session.commit()
                    raise
                db.session.commit()
        check_budget(cfg, quote["limit"])
        if opts.get("new_list"):
            new = Segment(workspace_id=key, name=opts["new_list"], description=opts.get("description", ""))
            db.session.add(new)
            db.session.flush()
            opts.update(lists=opts["lists"] + [new.id], created_list=new.id)
        run = new_run(
            key, user, quote["operation"], quote["kind"], token, quote["title"], opts, quote["rows"]
        )
        db.session.expire_all()
        return jsonify(dump_run(job(run.id))), 202


def dump_run(row):
    start = row.started or row.created
    end = row.finished or utcnow()
    duration = max(
        0,
        (
            (end if end.tzinfo else end.replace(tzinfo=timezone.utc))
            - (start if start.tzinfo else start.replace(tzinfo=timezone.utc))
        ).total_seconds(),
    )
    speed = round(row.done / max(1, duration), 2)
    opts = row.opts
    draft = opts.get("campaign")
    drip = opts.get("drip")
    link = None
    if row.state == "completed" and draft and opts.get("created_list"):
        link = url_for("campaigns.editor", key=draft, prospect_list=opts["created_list"])
    elif row.state == "completed" and drip:
        link = "/s/drip-campaign?id=" + str(drip)
    return dict(
        id=row.id,
        kind=row.kind,
        operation=row.operation,
        title=row.title,
        state=row.state,
        progress=int(100 * row.done / max(1, row.total)),
        total=row.total,
        done=row.done,
        remaining=row.total - row.done,
        stats=row.summary,
        spent=row.spent,
        cap=opts["cap"],
        quote=opts.get("quote", {}),
        filters=opts.get("filters"),
        page=opts.get("page"),
        target=link,
        lists=opts.get("lists", []),
        reveal=opts.get("reveal", ""),
        created=iso(row.created),
        finished=iso(row.finished),
        speed=speed,
        elapsed=int(duration),
        eta=int((row.total - row.done) / speed) if speed and not row.finished else None,
        message=row.message,
        final=row.state in TERMINAL,
    )


def job_scope():
    return Run.query.filter_by(workspace_id=workspace_key(), user_id=actor())


@bp.get(BASE + "/api/jobs")
def runs():
    q = job_scope()
    tab = request.args.get("type")
    if tab in ("search", "imports"):
        search = Run.operation.in_(("search", "auto"))
        q = q.filter(search if tab == "search" else ~search)
    if request.args.get("state"):
        q = q.filter(Run.state == request.args["state"])
    page = max(1, request.args.get("page", 1, type=int))
    return jsonify(
        total=q.count(),
        items=[dump_run(r) for r in q.order_by(Run.created.desc()).offset((page - 1) * 30).limit(30)],
    )


def parts_for(run):
    return Chunk.query.filter_by(workspace_id=run.workspace_id, run_id=run.id).order_by(Chunk.id)


def progress(run, after=0):
    data = dump_run(run)
    logs = []
    for part in parts_for(run).filter(Chunk.state == "done", Chunk.id > after).limit(8):
        logs.extend(part.logs)
        data["cursor"] = part.id
    data["logs"] = logs
    data["config"] = meter(connection(run.workspace_id))
    return data


@bp.get(BASE + "/api/jobs/<key>")
def run_info(key):
    return jsonify(progress(job(key), request.args.get("after", 0, type=int)))


@bp.get(BASE + "/api/jobs/<key>/events")
def stream(key):
    row = job(key)
    space, user = row.workspace_id, row.user_id
    cursor = request.args.get("after", 0, type=int)

    @stream_with_context
    def changes():
        nonlocal cursor
        for _ in range(12):
            db.session.remove()
            cfg = connection(space)
            if not ready(cfg) or "read" not in rights(space, user, cfg):
                return
            data = progress(job(key), cursor)
            cursor = data.get("cursor", cursor)
            db.session.remove()
            yield "retry: 2000\\ndata: " + json.dumps(data, ensure_ascii=True) + "\\n\\n"
            if current_app.testing or (data["final"] and not data["logs"]):
                return
            time.sleep(1)

    return Response(
        changes(),
        mimetype="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )


@bp.post(BASE + "/api/jobs/<key>/<action>")
def control(key, action):
    run = job(key, True)
    allowed = {
        "pause": (("queued", "running"), "paused"),
        "resume": (("paused", "failed"), "queued"),
        "cancel": (("queued", "running", "paused", "failed"), "cancelled"),
    }
    if action not in allowed or run.state not in allowed[action][0]:
        abort(409)
    authorize(*permission_for(run.operation, run.opts))
    if run.state == "failed" and run.opts.get("retries"):
        run.opts = dict(run.opts, retries=0)
    run.state = allowed[action][1]
    run.pulse = utcnow()
    if run.state == "cancelled":
        run.finished = utcnow()
    if run.state == "queued":
        run.finished = None
    audit(run.workspace_id, actor(), "job-" + action, run_id=key)
    db.session.commit()
    if run.state == "queued":
        submit(run)
    return jsonify(dump_run(run))


def selection(cfg, data):
    return picked(cfg, actor(), kind_of(data), data["keys"])


@bp.get(BASE + "/api/jobs/<key>/results")
def results(key):
    run = job(key)
    cfg = authorize("read")
    if cfg.revision != run.opts["revision"]:
        abort(410)
    page = max(1, request.args.get("page", 1, type=int))
    limit = 25
    skip = (page - 1) * limit
    seen = 0
    rows = []
    for part in parts_for(run).filter_by(state="done").yield_per(5):
        group = unseal(part.body)
        if seen + len(group) > skip and len(rows) < limit:
            rows.extend(group[max(0, skip - seen) : max(0, skip - seen) + limit - len(rows)])
        seen += len(group)
    if not seen and run.done and not parts_for(run).count():
        raise ValueError("O cache de resultados expirou após 24 horas.")
    merged = []
    for x in rows:
        row = retained(cfg, x, run.kind)
        row["kind"] = run.kind
        merged.append(row)
    final = annotate(cfg.workspace_id, merged, run.kind)
    for original, entry in zip(merged, final):
        entry["key"] = keep(cfg, actor(), run.kind, original)
    return jsonify(rows=final, total=seen, metadata=run.summary, job=dump_run(run))


@bp.post(BASE + "/api/details")
def inspect():
    cfg = authorize("read")
    data = payload()
    kind = kind_of(data)
    row = selection(cfg, data)[0]
    row = annotate(cfg.workspace_id, [row], kind)[0]
    extra = details(cfg.workspace_id, row) if kind == "company" else {}
    return jsonify(row=row, extra=extra)


@bp.post(BASE + "/api/export")
def download():
    cfg = authorize("export")
    data = payload()
    kind = kind_of(data)
    items = selection(cfg, data)
    ext = data["format"]
    if ext not in ("csv", "xlsx"):
        abort(400)
    fields = [
        "name",
        "title",
        "company",
        "email",
        "phone",
        "city",
        "state",
        "country",
        "linkedin",
        "domain",
        "website",
        "industry",
        "staff",
        "year",
        "revenue",
        "email_status",
        "score",
        "external",
        "org",
        "lists",
    ]

    def lines():
        yield fields
        for group in chunks(items):
            for entry in annotate(cfg.workspace_id, group, kind):
                yield [
                    safe_csv_value(
                        ", ".join(map(str, entry[x])) if isinstance(entry.get(x), list) else entry.get(x)
                    )
                    for x in fields
                ]

    audit(cfg.workspace_id, actor(), "export", len(items), info=dict(format=ext))
    db.session.commit()
    file = io.BytesIO()
    if ext == "xlsx":
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("Prospeo")
        for row in lines():
            sheet.append(row)
        workbook.save(file)
    else:
        buffer = io.StringIO()
        csv.writer(buffer).writerows(lines())
        file.write(buffer.getvalue().encode("utf-8-sig"))
    return Response(
        file.getvalue(),
        content_type="text/csv; charset=utf-8"
        if ext == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="prospeo.' + ext + '"'},
    )


@bp.get(BASE + "/api/lists")
def lists():
    key = workspace_key()
    return jsonify(
        [
            dict(id=s.id, name=s.name, description=s.description, dynamic=s.dynamic, count=n)
            for s, n in db.session.query(Segment, func.count(Membership.contact_id))
            .outerjoin(Membership, Membership.segment_id == Segment.id)
            .filter(Segment.workspace_id == key)
            .group_by(Segment.id)
            .order_by(Segment.name)
        ]
    )


@bp.post(BASE + "/api/lists")
def create_list():
    cfg = authorize("import")
    data = payload()
    name = clean(data.get("name"), 120)
    if not name:
        raise ValueError("Informe o nome da lista.")
    item = Segment(name=name, description=clean(data.get("description"), 500), workspace_id=cfg.workspace_id)
    db.session.add(item)
    db.session.flush()
    audit(cfg.workspace_id, actor(), "list-created", info=dict(id=item.id))
    db.session.commit()
    return jsonify(id=item.id, name=item.name, dynamic=False), 201


@bp.get(BASE + "/api/overview")
def overview():
    from .insights import overview_data

    return jsonify(overview_data(workspace_key(), request.args, actor(), connection(workspace_key())))
