import csv, json, re, sqlite3, tempfile
from openpyxl import Workbook
from database import db, query, text
from collector import kit, social

columns = dict(
    title="Empresa",
    category="Categoria",
    email="E-mail",
    phone="Telefone",
    website="Website",
    review_rating="Nota",
    review_count="Avaliações",
    score="Score",
    additional="Outros e-mails",
    emails="E-mails",
    mobile="Celular",
    whatsapp="WhatsApp",
    domain="Domínio",
    address="Endereço",
    borough="Bairro",
    city="Cidade",
    state="Estado",
    postal_code="CEP",
    country="País",
    instagram="Instagram",
    facebook="Facebook",
    linkedin="LinkedIn",
    tiktok="TikTok",
    youtube="YouTube",
    x="X",
    technologies="Tecnologias",
    cms="CMS",
    analytics="Google Analytics",
    google_ads_tag="Google Ads",
    fb_pixel="Meta Pixel",
    gtm="Tag Manager",
    bing_ads="Microsoft Ads",
    linkedin_insight="LinkedIn Insight",
    tiktok_pixel="TikTok Pixel",
    woocommerce="WooCommerce",
    provider="Provedor",
    mx="Status MX",
    email_host="Servidor MX",
    free="Gratuito",
    generic="Genérico",
    corporate="Corporativo",
    latitude="Latitude",
    longitude="Longitude",
    place_id="Place ID",
    link="Google Maps",
    collected="Data da coleta",
    source="Origem",
    intent_score="Intent score",
    notes="Observações",
    tags="Tags",
    favorite="Favorito",
    calculation="Cálculo",
)
for k in "input_id open_hours popular_times plus_code reviews_per_rating cid status descriptions reviews_link thumbnail timezone price_range data_id street_view_url images reservations order_online menu owner complete_address credit_cards_accepted about user_reviews user_reviews_extended categories mobile_friendly street ads social multiple".split():
    columns[k] = k


def present(k):
    if k not in columns:
        raise ValueError("Campo inválido")
    return f"coalesce(d->>'{k}','') not in ('','false','no')"


quick = {
    k: present(k)
    for k in [
        "email",
        "phone",
        "website",
        "instagram",
        "ads",
        "linkedin",
        "whatsapp",
        "corporate",
        "favorite",
        "multiple",
        "social",
        "generic",
        "free",
    ]
}
quick.update(
    no_email="not (" + quick["email"] + ")",
    no_site="not (" + quick["website"] + ")",
    high="(d->>'score')::int>=80",
    mx_found="d->>'mx'='Encontrado'",
    no_ads="d->>'analytics' in ('yes','no') and not (" + quick["ads"] + ")",
    complete=" and ".join(quick[k] for k in ("email", "phone", "website")),
    unrated="coalesce(d->>'review_count','') in ('','0')",
)
numbers = [
    "review_count",
    "review_rating",
    "score",
    "intent_score",
    "latitude",
    "longitude",
]


def expr(k):
    if k not in columns:
        raise ValueError("Coluna inválida")
    return f"cast(nullif(d->>'{k}','') as float)" if k in numbers else f"d->>'{k}'"


def where(f):
    conditions = ["true"]
    p = {}
    if f.get("sid"):
        conditions.append("id in (select bid from search_results where sid=:sid)")
        p["sid"] = int(f["sid"])
    if f.get("lid"):
        conditions.append("id in (select bid from list_businesses where lid=:lid)")
        p["lid"] = int(f["lid"])
    for key, op in [("ids", "in"), ("except", "not in")]:
        if key in f:
            conditions.append(f"id {op} (select unnest(cast(:{key} as bigint[])))")
            p[key] = list(map(int, f[key]))
    for k in f.get("quick", []):
        if k not in quick:
            raise ValueError("Filtro inválido")
        conditions.append("(" + quick[k] + ")")
    if f.get("q"):
        conditions.append(
            "(coalesce(d->>'title','') || ' ' || coalesce(d->>'email','') || ' ' || coalesce(d->>'address','') || ' ' || coalesce(d->>'phone','') || ' ' || coalesce(d->>'category','') || ' ' || coalesce(d->>'tags','') || ' ' || coalesce(d->>'website','')) ilike :q"
        )
        p["q"] = "%" + f["q"] + "%"
    for i, (k, v) in enumerate(f.get("fields", {}).items()):
        expr(k)
        conditions.append(f"d->>'{k}' ilike :v{i}")
        p["v" + str(i)] = "%" + str(v) + "%"
    anysocial = []
    for k, v in f.get("has", {}).items():
        cond = present(k)
        if v == "no":
            cond = f"d->>'{k}'='no'" if k in kit.TECH_RE else "not (" + cond + ")"
        if k in social and v == "yes" and f.get("any"):
            anysocial.append(cond)
        else:
            conditions.append(cond)
    if anysocial:
        conditions.append("(" + " or ".join(anysocial) + ")")
    for k in ["mx", "provider", "cms"]:
        if f.get(k):
            conditions.append(f"d->>'{k}'=:{k}")
            p[k] = f[k]
    for k in numbers[:2]:
        for bound, op in [("min", ">="), ("max", "<=")]:
            name = bound + k
            if f.get(name, "") != "":
                conditions.append(f"coalesce({expr(k)},0){op}:{name}")
                p[name] = float(f[name])
    return " from businesses where " + " and ".join(conditions), p


def ordering(f):
    return (
        " order by "
        + expr(f["sort"])
        + (" desc" if f.get("desc") else " asc")
        + " nulls last,id"
        if f.get("sort")
        else " order by id"
    )


def results(f):
    sql, p = where(f)
    size = min(500, max(1, int(f.get("size", 25))))
    stats = query(
        "select count(*) as total,"
        + ",".join(f'count(*) filter(where {v}) as "{k}"' for k, v in quick.items())
        + sql,
        **p,
    )[0]
    rows = query(
        "select id,d" + sql + ordering(f) + " limit :size offset :offset",
        size=size,
        offset=max(0, int(f.get("page", 1)) - 1) * size,
        **p,
    )
    points = query("select st_extent(point)::text as box" + sql, **p)[0]["box"]
    return dict(
        counts=stats,
        data=[dict(r["d"], id=r["id"]) for r in rows],
        box=[float(v) for v in re.findall(r"-?[\d.]+", points)] if points else [],
    )


def markers(f):
    sql, p = where(f)
    w, s, e, n = map(float, f["bounds"])
    sql += " and point && st_makeenvelope(:w,:s,:e,:n,4326)"
    p.update(w=w, s=s, e=e, n=n)
    rows = query(
        "select id,st_x(point) x,st_y(point) y,d->>'title' title,"
        + ",".join(f"({quick[k]}) as {k}" for k in ["phone", "email", "website", "ads"])
        + sql
        + " limit 1501",
        **p,
    )
    if len(rows) <= 1500:
        return rows
    return query(
        "select avg(st_x(point)) x,avg(st_y(point)) y,count(*) amount"
        + sql
        + " group by floor(st_x(point)/:dx),floor(st_y(point)/:dy)",
        dx=max(0.000001, (e - w) / 32),
        dy=max(0.000001, (n - s) / 20),
        **p,
    )


def safe(v):
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(v if v is not None else ""))
    return (
        "'" + value
        if value.lstrip().startswith(("=", "+", "-", "@"))
        or value.startswith(("\t", "\r", "\n"))
        else value
    )


def filepath(i, fmt):
    from database import workspace
    return f"/downloads/{workspace.get()}-{int(i)}.{fmt}"


def export(i, o):
    fmt = o["format"]
    sql, p = where(o["filter"])
    keys = o.get("keys") or list(columns)
    path = filepath(i, fmt)
    book = Workbook(write_only=True) if fmt == "xlsx" else None
    sheet = book.create_sheet() if book else None
    with (
        open(
            path, "w", encoding="utf-8-sig" if fmt == "csv" else "utf-8", newline=""
        ) as file,
        db.connect().execution_options(isolation_level="REPEATABLE READ") as c,
        tempfile.TemporaryDirectory() as tmp,
    ):
        seen = sqlite3.connect(tmp + "/seen")
        seen.execute("create table seen(v text primary key)")
        writer = csv.writer(file, delimiter=o.get("separator", ";"))

        def emit(row):
            if book:
                sheet.append([safe(v)[:32767] for v in row])
            elif fmt == "csv":
                writer.writerow(map(safe, row))
            else:
                file.write("\t".join(map(str, row)) + "\n")

        if o.get("header") and fmt not in ("json", "jsonl"):
            emit([columns[k] for k in keys])
        if fmt == "json":
            file.write("[")
        total = c.scalar(text("select count(*)" + sql), p)
        written = 0
        first = True
        for index, d in enumerate(
            c.execution_options(yield_per=250)
            .execute(text("select d" + sql + ordering(o["filter"])), p)
            .scalars()
        ):
            if index % 250 == 0:
                query(
                    "update exports set status=:s where id=:i",
                    s=f"{index}/{total}",
                    i=i,
                )
            for email in (
                d["emails"].split(", ") if o.get("split") else [d.get("email", "")]
            ):
                row = {
                    k: (
                        email
                        if k == "email" or (k == "emails" and o.get("split"))
                        else d.get(k, "")
                    )
                    for k in keys
                }
                if o.get("lower"):
                    for k in set(row) & {"email", "emails", "additional"}:
                        row[k] = row[k].lower()
                if o.get("required") and not row.get(
                    o["required"], d.get(o["required"])
                ):
                    continue
                value = json.dumps(row, ensure_ascii=False)
                if (
                    o.get("unique")
                    and not seen.execute(
                        "insert or ignore into seen values(?)", (value,)
                    ).rowcount
                ):
                    continue
                if fmt == "json":
                    file.write(("" if first else ",") + value)
                elif fmt == "jsonl":
                    file.write(value + "\n")
                else:
                    emit(row.values())
                written += 1
                first = False
        seen.close()
        if fmt == "json":
            file.write("]")
    if book:
        book.save(path)
    return written
