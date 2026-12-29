import time, logging, os, json, re
import scrape as kit
from flask import Flask, request, render_template, Response, send_file, abort, jsonify
from celery import Celery
from celery.signals import worker_ready
from sqlalchemy.exc import IntegrityError
from database import query, scalar, cache, db, text, broker, settings, env
from results import (
    columns,
    where,
    results,
    markers,
    export,
    ordering,
    filepath,
)
from collector import Search, run, profiles, score

app = Flask(__name__)
app.config.update(MAX_CONTENT_LENGTH=2000000, TRUSTED_HOSTS=["localhost", "127.0.0.1"])
app.json.sort_keys = False
queue = Celery("mapleads", broker=broker)
queue.conf.update(
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    beat_schedule={"cleanup": {"task": "cleanup", "schedule": 86400}},
)
from database import bind, workspace, schemas
from flask import stream_with_context


@queue.task(name="search")
def collect(ws, sid):
    bind(ws)
    run(sid)


@worker_ready.connect
def resume_jobs(**kwargs):
    for ws in schemas():
        bind(ws)
        resume_workspace()


def resume_workspace():
    # As entregas duplicadas são ignoradas pela trava e pelo estado no PostgreSQL.
    for row in query(
        "select id from searches where status in ('Executando','Na fila','Pausada')"
    ):
        collect.delay(workspace.get(), row["id"])


@queue.task(name="cleanup")
def cleanup():
    for ws in schemas():
        bind(ws)
        cleanup_workspace()


def cleanup_workspace():
    days = int(settings().get("retention", env["RETENTION_DAYS"]))
    if days > 0:
        query(
            "delete from businesses where updated<now()-make_interval(days=>:days)",
            days=days,
        )
        for job in query(
            "select value from search_jobs join searches on searches.id=sid where finished<now()-make_interval(days=>:days)",
            days=days,
        ):
            if re.fullmatch(r"[a-zA-Z0-9-]{1,64}", job["value"]):
                try:
                    kit.req("DELETE", "/api/v1/jobs/" + job["value"])
                except Exception:
                    logging.warning("Falha ao expurgar tarefa")
        query(
            "delete from searches where finished<now()-make_interval(days=>:days)",
            days=days,
        )
        for r in query(
            "delete from exports where created<now()-make_interval(days=>:days) returning id,fmt",
            days=days,
        ):
            try:
                os.remove(filepath(r["id"], r["fmt"]))
            except FileNotFoundError:
                pass


@queue.task(name="export")
def generate(ws, i, o):
    bind(ws)
    try:
        written = export(i, o)
        cache.setex(f"export:{workspace.get()}:{i}:written", 86400, written)
        status = "Pronto"
    except Exception:
        logging.exception("Exportação")
        status = "Erro"
    query("update exports set status=:s where id=:i", s=status, i=i)


@app.before_request
def check():
    if request.path != "/health":
        bind(request.headers["X-Map-Workspace"])
    if request.method == "POST" and (
        not request.is_json
        or request.headers.get("Origin", request.host_url.rstrip("/"))
        != request.host_url.rstrip("/")
    ):
        abort(403)


@app.errorhandler(ValueError)
@app.errorhandler(TypeError)
@app.errorhandler(KeyError)
@app.errorhandler(IntegrityError)
def invalid(e):
    return {
        "error": "Registro duplicado ou inexistente"
        if isinstance(e, IntegrityError)
        else str(e)[:350]
    }, 400


@app.get("/")
def home():
    return render_template(
        "index.html",
        columns=columns,
        profiles=profiles,
        google=env.get("GOOGLE_MAPS_KEY", ""),
    )


@app.get("/health")
def health():
    return dict(db=scalar("select 1"), cache=cache.ping())


@app.get("/status")
def status():
    try:
        kit.req("GET", "/api/openapi.json")
        ok = True
    except Exception:
        ok = False
    n = scalar("select count(*) from searches where status in ('Na fila','Executando')")
    return f'<span class="{"green" if ok else "red"}">● Motor {"online" if ok else "offline"}</span>　{n} em execução'


def history(i=0):
    return query(
        """select s.*,extract(epoch from coalesce(finished,now())-created)::int duration,
        count(b.id) amount,count(*) filter(where d->>'email'!='') emails,count(*) filter(where d->>'phone'!='') phones
        from searches s left join search_results r on s.id=r.sid left join businesses b on r.bid=b.id
        where (:i=0 or s.id=:i) group by s.id order by s.id desc limit 500""",
        i=i,
    )


@app.get("/events/<int:i>")
def events(i):
    def stream():
        for _ in range(12):
            rows = history(i)
            if not rows:
                break
            r = rows[0]
            yield "data: " + app.json.dumps(r) + "\n\n"
            if r["status"] not in ["Na fila", "Pausada", "Executando"]:
                break
            time.sleep(2)

    return Response(
        stream_with_context(stream()), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


@app.get("/download/<int:i>")
def download(i):
    fmt = scalar("select fmt from exports where id=:i and status='Pronto'", i=i)
    if not fmt:
        abort(404)
    return send_file(
        filepath(i, fmt), as_attachment=True, download_name=f"mapleads-{i}.{fmt}"
    )


@app.post("/api/<action>")
def api(action):
    o = request.get_json()
    if not isinstance(o, dict):
        abort(400)
    i = int(o.get("id", 0))
    name = str(o.get("name", "")).strip()[:180]
    f = o.get("filter", {})
    if action == "init":
        return dict(
            settings={"retention": int(env["RETENTION_DAYS"]), **settings()},
            history=history(),
            lists=query("select * from lists order by id desc"),
            saved=query("select * from saved_filters order by id desc"),
            exports=query("select * from exports order by id desc limit 100"),
        )
    if action == "search":
        a = Search(**o["config"]).check()
        i = scalar(
            "insert into searches(name,config) values(:n,:c) returning id",
            n=name or ", ".join(a.keywords + a.cities)[:180],
            c=a.model_dump_json(),
        )
        for t, values in [
            ("keywords", a.keywords),
            ("locations", a.cities or [f"{a.lat},{a.lon}"]),
        ]:
            query(
                f"insert into search_{t}(sid,value) select :i,unnest(cast(:v as text[])) on conflict do nothing",
                i=i,
                v=values,
            )
        query(
            "insert into activity_logs(d) values(:d)",
            d=json.dumps(dict(action="search", sid=i)),
        )
        collect.delay(workspace.get(), i)
        return {"id": i}
    if action == "control":
        new = {"pause": "Pausada", "resume": "Executando", "cancel": "Cancelada"}[
            o["cmd"]
        ]
        query(
            """update searches set status=:s,finished=case when :s='Cancelada' then now() end where id=:i and status in ('Na fila','Executando','Pausada')""",
            i=i,
            s=new,
        )
    elif action == "results":
        return results(f)
    elif action == "map":
        return jsonify(markers(f))
    elif action == "business":
        rows = query("select d, identity from businesses where id=:i", i=i)
        if not rows:
            abort(404)
        return dict(
            rows[0]["d"],
            map_identity=rows[0]["identity"],
            id=i,
            history=[
                r["name"]
                for r in query(
                    "select name from searches join search_results on id=sid where bid=:i",
                    i=i,
                )
            ],
        )
    elif action == "count":
        sql, p = where(f)
        return dict(
            total=scalar(
                "select count(distinct v) from (select unnest(string_to_array(d->>'emails',', ')) v "
                + sql
                + ") e where v!=''",
                **p,
            )
        )
    elif action == "export":
        if (
            o["format"] not in ["csv", "xlsx", "json", "jsonl", "txt"]
            or o.get("separator", ";") not in [";", ","]
            or not set(o.get("keys", [])) <= set(columns)
        ):
            abort(400)
        where(f)
        ordering(f)
        i = scalar(
            "insert into exports(fmt) values(:fmt) returning id", fmt=o["format"]
        )
        generate.delay(workspace.get(), i, o)
        return dict(id=i)
    elif action == "progress":
        rows = query("select * from exports where id=:i", i=i)
        if not rows:
            abort(404)
        return dict(rows[0], written=cache.get(f"export:{workspace.get()}:{i}:written"))
    elif action == "list":
        if not name:
            raise ValueError("Informe um nome")
        return dict(
            id=scalar(
                "insert into lists(name,filters) values(:n,:f) returning id",
                n=name,
                f=json.dumps(f) if f else None,
            )
        )
    elif action in ("add", "remove", "edit", "erase"):
        sql, p = where(f)
        if not isinstance(f, dict) or (not f and action == "erase"):
            abort(400)
        if action == "add":
            query(
                "insert into list_businesses select :lid_new,id"
                + sql
                + " on conflict do nothing",
                lid_new=i,
                **p,
            )
        elif action == "remove":
            query(
                "delete from list_businesses where lid=:current and bid in (select id"
                + sql
                + ")",
                current=i,
                **p,
            )
        elif action == "erase":
            query("delete from businesses where id in (select id" + sql + ")", **p)
        else:
            data = {
                k: v
                for k, v in o["data"].items()
                if k in ("tags", "notes", "favorite") and isinstance(v, (str, bool))
            }
            query(
                "update businesses set d=d || cast(:data as jsonb) where id in (select id"
                + sql
                + ")",
                data=json.dumps(data),
                **p,
            )
    elif action in ("rename", "delete"):
        t = {"search": "searches", "list": "lists", "saved": "saved_filters"}[o["kind"]]
        if action == "delete" and t == "searches":
            for job in query("select value from search_jobs where sid=:i", i=i):
                if re.fullmatch(r"[a-zA-Z0-9-]{1,64}", job["value"]):
                    try:
                        kit.req("DELETE", "/api/v1/jobs/" + job["value"])
                    except Exception:
                        logging.warning("Falha ao excluir tarefa no motor")
        if action == "delete":
            query(f"delete from {t} where id=:i", i=i)
        elif name and t != "saved_filters":
            query(f"update {t} set name=:n where id=:i", n=name, i=i)
    elif action == "save":
        a = Search(**o["config"]).check()
        query(
            "insert into saved_filters(d) values(:d)",
            d=json.dumps(dict(name=name, config=a.model_dump(), filter=f)),
        )
    elif action == "settings":
        data = o["data"]
        if not 0 <= int(data["retention"]) <= 36500 or not re.fullmatch(
            r"https://[a-zA-Z0-9{}./_?=&%-]+", data["tiles"]
        ):
            raise ValueError("Configuração inválida")
        if not all(
            k in set(columns) | {"popular", "rated", "no_ga", "no_meta", "no_site"}
            and type(v) == int
            and abs(v) <= 100
            for k, v in data["weights"].items()
        ):
            raise ValueError("Pesos inválidos")
        Search(**{**data["defaults"], "keywords": ["validação"]})
        query(
            "insert into settings values(1,:d) on conflict(id) do update set d=excluded.d",
            d=json.dumps(data),
        )
        queue.send_task("rescore", args=[workspace.get()])
    elif action == "diagnostics":
        import urllib.request

        out = health()
        out["worker"] = bool(queue.control.inspect(timeout=2).ping())
        for k, url in [
            ("engine", kit.BASE + "/api/openapi.json"),
            ("flower", "http://flower:" + env["FLOWER_PORT"]),
        ]:
            try:
                out[k] = (
                    urllib.request.urlopen(
                        urllib.request.Request(url, headers={"Host": "localhost"}),
                        timeout=3,
                    ).status
                    == 200
                )
            except Exception:
                out[k] = False
        return out
    else:
        abort(404)
    return {"ok": True}


@queue.task(name="rescore")
def rescore(ws):
    bind(ws)
    weights = settings()["weights"]
    last = 0
    while rows := query(
        "select id,d from businesses where id>:last order by id limit 500", last=last
    ):
        with db.begin() as conn:
            updates = []
            for r in rows:
                d = r["d"]
                score(d, weights)
                last = r["id"]
                updates.append(
                    dict(
                        i=last,
                        v=json.dumps(
                            dict(score=d["score"], calculation=d["calculation"])
                        ),
                    )
                )
            conn.execute(
                text("update businesses set d=d || cast(:v as jsonb) where id=:i"),
                updates,
            )


@app.post("/sendra")
def sendra():
    payload = request.get_json()
    f = payload["filter"]
    if not isinstance(f, dict) or not (f.get("ids") or isinstance(f.get("except"), list)):
        abort(400)
    sql, params = where(f)
    with db.begin() as conn:
        rows = conn.execute(text("select id,identity,d" + sql + " order by id"), params).all()
        if not rows:
            return {"error": "Seleção vazia. Atualize os resultados."}, 400
        lid = conn.scalar(text("""
            insert into lists(name) values(:name)
            on conflict(name) do update set name=excluded.name
            where lists.filters is null returning id
        """), {"name": payload["name"]})
        if not lid:
            return {"error": "Já existe uma lista dinâmica com esse nome no MapLeads."}, 409
        conn.execute(text("""
            insert into list_businesses select :lid, unnest(cast(:ids as bigint[]))
            on conflict do nothing
        """), {"lid": lid, "ids": [r.id for r in rows]})
    fields = "email emails title phone website address city category".split()
    return {"rows": [dict({key: r.d.get(key) for key in fields}, identity=r.identity) for r in rows]}
