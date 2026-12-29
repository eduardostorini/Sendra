import hashlib, re, time, json, unicodedata, urllib.request, logging
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit
import dns.resolver
from email_validator import validate_email, EmailNotValidError
from pydantic import BaseModel, Field, ConfigDict
from shapely.geometry import Point, shape
from math import radians, sin, cos, asin, sqrt
import scrape as kit
from database import db, cache, query, scalar, settings, text, env


class Search(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_max_length=180,
        str_strip_whitespace=True,
        allow_inf_nan=False,
    )
    keywords: list[str] = Field(min_length=1, max_length=100)
    cities: list[str] = Field(default=[], max_length=100)
    country: str = Field(default="br", pattern="^[a-zA-Z]{2}$")
    lang: str = Field(default="pt", pattern="^[a-zA-Z]{2}$")
    state: str = ""
    district: str = ""
    zip: str = ""
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    radius: float = Field(0, ge=0, le=20000)
    area: dict | None = None
    depth: int = Field(3, ge=1, le=1000)
    grid: int = Field(0, ge=0, le=10)
    deep_scan: bool = False
    email: bool = True
    deep_emails: bool = True
    socials: bool = True
    tech: bool = False
    verify: bool = False
    exclude: bool = False
    limit: int = Field(25, ge=0, le=1000000)
    reviews: int = Field(0, ge=0, le=5)
    timeout: int = Field(300, ge=10, le=7200)
    workers: int = Field(5, ge=1, le=16)
    has_email: bool = False
    has_phone: bool = False
    no_website: bool = False
    min_rating: float = Field(0, ge=0, le=5)
    min_reviews: int = Field(0, ge=0)

    def check(self):
        if not all(self.keywords + self.cities):
            raise ValueError("Termo vazio")
        if (self.lat is None) != (self.lon is None):
            raise ValueError("Informe as duas coordenadas")
        if self.lat is None and not self.cities:
            raise ValueError("Informe cidade ou coordenadas")
        if self.deep_scan and not self.grid:
            self.grid = 3
        if self.grid and self.lat is not None:
            raise ValueError("Grid exige cidade sem coordenadas")
        if (self.verify or self.has_email) and (not self.email or self.no_website):
            raise ValueError("Ative e-mail e desmarque Sem site")
        if self.area and (
            self.area.get("type") != "Polygon" or not shape(self.area).is_valid
        ):
            raise ValueError("Área inválida")
        return self


kit.BASE = "http://engine:" + env["ENGINE_PORT"]
kit._API = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class EngineClient:
    def open(self, request, timeout):
        request.add_header("Host", "localhost")
        return self.client.open(request, timeout=timeout)

    client = kit._API


kit._API = EngineClient()
kit._PROXIED = False
kit._OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    kit._PublicRedirectsOnly,
    kit._PublicHTTPHandler,
    kit._PublicHTTPSHandler,
)
kit.TECH_RE.update(
    gtm=re.compile("GTM-[A-Z0-9]+"), woocommerce=re.compile("woocommerce", re.I)
)
kit.TECH_FIELDS += ["gtm", "woocommerce"]
social = kit.SOCIAL_FIELDS
ads = ["fb_pixel", "google_ads_tag", "bing_ads", "linkedin_insight", "tiktok_pixel"]
profiles = {
    "Sites": dict(no_site=40, phone=15, emails=15, popular=15, rated=15),
    "Marketing": dict(
        website=20, emails=20, no_ga=15, no_meta=15, popular=15, social=15
    ),
}


def score(d, weights):
    flags = dict(
        no_site=not d.get("website"),
        popular=kit._num(d.get("review_count")) > 50,
        rated=kit._num(d.get("review_rating")) > 4,
        no_ga=d.get("analytics") == "no",
        no_meta=d.get("fb_pixel") == "no",
    )
    parts = {
        k: v for k, v in weights.items() if flags.get(k, d.get(k)) and d.get(k) != "no"
    }
    d.update(score=max(0, min(100, sum(parts.values()))), calculation=parts)


def identity(d):
    for k in ["place_id", "cid", "data_id", "link"]:
        if d.get(k) and (k != "link" or not d.get("address")):
            return k + ":" + d[k]
    value = d["title"] + "|" + d["address"]
    value = "".join(
        ch
        for ch in unicodedata.normalize("NFKD", value.casefold())
        if not unicodedata.combining(ch)
    )
    return "address:" + hashlib.sha256(" ".join(value.split()).encode()).hexdigest()


def mx(domain):
    key = "mx:" + domain
    cached = cache.get(key)
    if cached:
        return json.loads(cached)
    try:
        records = dns.resolver.resolve(domain, "MX", lifetime=5)
        hosts = " ".join(str(r.exchange).rstrip(".") for r in records).strip()
        provider = (
            "Google Workspace"
            if re.search(r"google(mail)?\.com\b", hosts)
            else "Microsoft 365"
            if "outlook.com" in hosts
            else "Outro"
        )
        result = ["Encontrado", provider, hosts] if hosts else ["Sem MX", "", ""]
    except dns.resolver.NXDOMAIN:
        result = ["Domínio inexistente", "", ""]
    except dns.resolver.NoAnswer:
        result = ["Sem MX", "", ""]
    except dns.exception.DNSException:
        result = ["Erro temporário", "", ""]
    cache.setex(
        key, 300 if result[0] == "Erro temporário" else 86400, json.dumps(result)
    )
    return result


def normalize(d, a, weights):
    try:
        d.update(json.loads(d.get("complete_address") or "{}"))
    except (ValueError, TypeError):
        pass
    d["domain"] = urlsplit(d.get("website", "")).hostname or ""
    number = re.sub(r"\D", "", d.get("phone", ""))
    d["mobile"] = (
        d["phone"]
        if re.fullmatch(r"(55)?[1-9]\d9\d{8}", number) and a.country.lower() == "br"
        else ""
    )
    emails = []
    for email in re.split(r"[,;\s]+", d.get("emails", "")):
        try:
            emails.append(
                validate_email(email, check_deliverability=False).normalized.lower()
            )
        except EmailNotValidError:
            pass
    emails = list(dict.fromkeys(emails))
    d.update(
        emails=", ".join(emails),
        email=next(iter(emails), ""),
        additional=", ".join(emails[1:]),
        multiple=len(emails) > 1,
        mx="Não verificado",
        provider="",
        email_host="",
        collected=datetime.now(timezone.utc).isoformat(),
        source="Google Maps",
    )
    if emails:
        domain = emails[0].split("@")[1]
        d["free"] = (
            domain
            in "gmail.com yahoo.com outlook.com hotmail.com live.com icloud.com yahoo.com.br bol.com.br uol.com.br".split()
        )
        d["corporate"] = not d["free"] and (
            d["domain"] == domain or d["domain"].endswith("." + domain)
        )
        d["generic"] = (
            emails[0].split("@")[0]
            in "contato comercial vendas atendimento financeiro suporte info".split()
        )
        if a.verify:
            d["mx"], d["provider"], d["email_host"] = mx(domain)
    d.update(
        social=any(d.get(k) for k in social),
        ads=any(d.get(k) == "yes" for k in ads),
        technologies=", ".join(k for k in kit.TECH_RE if d.get(k) == "yes"),
        intent_score=kit.intent_score(d),
    )
    score(d, weights)
    return d


def inside(d, a, center):
    if not a.radius and not a.area:
        return True
    try:
        x, y = float(d["longitude"]), float(d["latitude"])
    except (KeyError, TypeError, ValueError):
        return False
    if a.area and not shape(a.area).covers(Point(x, y)):
        return False
    lat, lon = map(float, center)
    h = (
        sin(radians(y - lat) / 2) ** 2
        + cos(radians(y)) * cos(radians(lat)) * sin(radians(x - lon) / 2) ** 2
    )
    return not a.radius or 12742 * asin(sqrt(min(h, 1))) <= a.radius


def save(sid, rows, a):
    with db.begin() as c:
        for d in rows:
            conflict = (
                "nothing"
                if a.exclude
                else """update set d=businesses.d || excluded.d,
              point=coalesce(excluded.point,businesses.point),updated=now()"""
            )
            bid = c.scalar(
                text(f"""insert into businesses(identity,d,point) values(:key,:data,
                st_setsrid(st_makepoint(cast(:lon as float),cast(:lat as float)),4326)) on conflict(identity) do {conflict} returning id"""),
                dict(
                    key=identity(d),
                    data=json.dumps(d),
                    lat=float(d.get("latitude") or 0) if d.get("latitude") else None,
                    lon=float(d.get("longitude") or 0) if d.get("longitude") else None,
                ),
            )
            if not bid:
                continue
            c.execute(
                text(
                    "insert into search_results values(:sid,:bid) on conflict do nothing"
                ),
                dict(sid=sid, bid=bid),
            )
            for t, values in dict(
                emails=d["emails"].split(", "),
                phones=[d["phone"]],
                socials=[d.get(k) for k in social],
                technologies=d["technologies"].split(", "),
            ).items():
                for v in values:
                    if v and len(v) < 500:
                        c.execute(
                            text(
                                f"insert into business_{t} values(:id,:v) on conflict do nothing"
                            ),
                            dict(id=bid, v=v),
                        )


class Cancel(Exception):
    pass


def run(sid):
    # A conexão dedicada mantém a trava até a saída do processo, inclusive em falha.
    with db.connect() as lock:
        if not lock.scalar(
            text("select pg_try_advisory_lock(hashtext(current_schema()::text),:sid)"), dict(sid=sid)
        ):
            return
        try:
            return _run(sid)
        finally:
            lock.execute(text("select pg_advisory_unlock(hashtext(current_schema()::text),:sid)"), dict(sid=sid))


def _run(sid):
    while scalar("select status from searches where id=:i", i=sid) == "Pausada":
        time.sleep(2)
    cfg = scalar(
        "update searches set status='Executando' where id=:i and status in ('Na fila','Executando') returning config",
        i=sid,
    )
    if not cfg:
        return
    a = Search(**cfg).check()
    info = dict(
        found=0,
        done=0,
        total=len(a.keywords) * (1 if a.lat is not None else len(a.cities)),
        errors=0,
        duplicates=0,
        sites=0,
        areas=0,
    )
    weights = settings().get("weights", profiles["Sites"])
    previous = iter(
        r["value"]
        for r in query("select value from search_jobs where sid=:i order by id", i=sid)
    )
    stored = {
        r["identity"]
        for r in query(
            "select identity from businesses join search_results on id=bid where sid=:i",
            i=sid,
        )
    }
    seen = set()
    if stored:
        info["sites"] = (
            scalar("select info from searches where id=:i", i=sid) or {}
        ).get("sites", 0)

    def step(stage):
        info["stage"] = stage
        while True:
            status = scalar(
                "update searches set info=:data where id=:i returning status",
                i=sid,
                data=json.dumps(info),
            )
            if status in [None, "Cancelada"]:
                raise Cancel()
            if status != "Pausada":
                return
            time.sleep(2)

    original = kit.run_job
    request = kit.req

    def monitor(method, path, body=None):
        response = request(method, path, body)
        if method == "POST" and path == "/api/v1/jobs":
            jid = json.loads(response[1]).get("id", "")
            if re.fullmatch(r"[a-zA-Z0-9-]{1,64}", jid):
                query(
                    "insert into search_jobs(sid,value) values(:i,:v) on conflict do nothing",
                    i=sid,
                    v=jid,
                )
        if method == "GET" and re.fullmatch(r"/api/v1/jobs/[a-zA-Z0-9-]+", path):
            progress = json.loads(response[1]).get("Progress") or {}
            info["engine_found"] = progress.get("places", 0)
            info["engine_percent"] = progress.get("percent", 0)
            step("Coletando empresas")
        return response

    kit.req = monitor

    def job(body):
        step("Coletando empresas")
        jid = next(previous, None)
        if jid:
            jid, rows = kit._poll(body, jid)
        else:
            jid, rows = original(body)
        info["areas"] += 1
        return jid, rows

    kit.run_job = job
    geo = kit.geocode

    def cached(place, with_bbox=False):
        provider = settings().get("geocoder", "Nominatim")
        key = "geo:" + provider + place.casefold()
        if provider == "GeoNames" and not with_bbox and not a.district and not a.zip:
            city = place.split(",")[0]
            matches = json.loads(
                request("GET", "/api/v1/cities?q=" + urllib.parse.quote(city))[1]
            )
            for item in matches or []:
                if (
                    item["country"].lower() == a.country.lower()
                    and item["label"].split(",")[0].casefold() == city.casefold()
                ):
                    return item["lat"], item["lon"]
        data = cache.get(key)
        if not data:
            with cache.lock("geocoder", timeout=65):
                result = geo(place, True)
                if not result:
                    return
                cache.setex(key, 2592000, json.dumps(result))
        else:
            result = json.loads(data)
        return result if with_bbox else result[:2]

    kit.geocode = cached
    count = lambda: scalar("select count(*) from search_results where sid=:i", i=sid)
    try:
        step("Preparando pesquisa")
        for city in [""] if a.lat is not None else a.cities:
            location = (
                ", ".join(
                    filter(None, [a.district, city, a.state, a.zip, a.country.upper()])
                )
                if city
                else ""
            )
            step("Identificando localização")
            center = cached(location) if city else (a.lat, a.lon)
            if not center:
                raise ValueError("Localização não encontrada")
            for term in a.keywords:
                keyword = term + " " + location if city else term
                body = dict(
                    keywords=[keyword],
                    lang=a.lang,
                    country=a.country.lower(),
                    zoom=15,
                    fast_mode=False,
                    radius=10000,
                    depth=a.depth,
                    email=False,
                    max_time=a.timeout,
                    reviews_max=a.reviews,
                )
                opts = SimpleNamespace(**cfg)
                opts.lat, opts.lon = map(str, center)
                jid, raw, errors, _ = kit.scrape_place(
                    opts, body, location if a.grid else "", [keyword]
                )
                if not jid:
                    raise RuntimeError(
                        "O motor não concluiu a coleta. Consulte os logs."
                    )
                info["errors"] += errors
                info["found"] += len(raw)
                info["engine_found"] = 0
                info["engine_percent"] = 0
                todo = []
                for d in raw:
                    key = identity(d)
                    if key in stored:
                        continue
                    if key in seen:
                        info["duplicates"] += 1
                        continue
                    seen.add(key)
                    d["website"] = kit.clean_website(d.get("website", ""))
                    if not inside(d, a, center) or not kit.keep_row(
                        d,
                        SimpleNamespace(
                            has_email=False,
                            has_phone=a.has_phone,
                            no_website=a.no_website,
                            min_rating=a.min_rating,
                            min_reviews=a.min_reviews,
                        ),
                    ):
                        continue
                    if a.exclude and scalar(
                        "select 1 from businesses where identity=:k", k=key
                    ):
                        continue
                    todo.append(d)
                while todo:
                    n = min(a.workers, a.limit - count()) if a.limit else a.workers
                    if n <= 0:
                        break
                    batch, todo = todo[:n], todo[n:]
                    step("Analisando websites")
                    if a.email:
                        step("Extraindo contatos")
                        kit.enrich_emails(batch, deep=a.deep_emails, workers=a.workers)
                    if a.socials:
                        step("Identificando redes sociais")
                        kit.enrich_sites(
                            batch,
                            kit._find_socials,
                            social,
                            "Redes",
                            workers=a.workers,
                            deep=a.deep_emails,
                        )
                    if a.tech:
                        step("Identificando tecnologias")
                        kit.enrich_sites(
                            batch,
                            kit._find_tech,
                            kit.TECH_FIELDS,
                            "Tags",
                            workers=a.workers,
                        )
                    for d in batch:
                        if (
                            d.get("website")
                            and (a.email or a.socials or a.tech)
                            and not kit.is_social(d["website"])
                        ):
                            html = kit._fetch_cached(d["website"])
                            if html and kit.owns_site(html, d):
                                info["sites"] += 1
                                wa = re.search(
                                    r"https?://(?:wa\.me/|api\.whatsapp\.com/send\?phone=)\+?\d{8,15}",
                                    html,
                                )
                                if wa:
                                    d["whatsapp"] = wa.group()
                    if a.verify:
                        step("Verificando registros MX")
                    batch = [normalize(d, a, weights) for d in batch]
                    step("Removendo duplicidades")
                    save(sid, [d for d in batch if not a.has_email or d["email"]], a)
                info["done"] += 1
                info["keywords"] = min(info["done"], len(a.keywords))
                info["cities"] = info["done"] // len(a.keywords)
                if a.limit and count() >= a.limit:
                    break
            if a.limit and count() >= a.limit:
                break
        step("Finalizando pesquisa")
        status = "Concluída parcialmente" if info["errors"] else "Concluída"
    except Cancel:
        return
    except Exception as exc:
        logging.exception("Coleta")
        info.update(error=str(exc)[:400], errors=info["errors"] + 1)
        status = "Concluída parcialmente" if count() else "Erro"
    finally:
        kit.geocode = geo
        kit.run_job = original
        kit.req = request
        kit._fetch_cached.cache_clear()
    query(
        "update searches set status=:s,info=:d,finished=now() where id=:i and status!='Cancelada'",
        s=status,
        d=json.dumps(info),
        i=sid,
    )
