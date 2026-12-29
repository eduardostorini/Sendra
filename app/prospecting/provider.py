"""Prospeo v2. All endpoints and billable request formats live here."""

from http.client import HTTPSConnection, HTTPException
import json
import re
import unicodedata
from urllib.parse import urlsplit


class ProviderError(Exception):
    def __init__(self, code, message, status=400):
        self.code, self.status = code, status
        super().__init__(message)


class Prospeo:
    host = "api.prospeo.io"
    page_size = 25
    batch_size = 50
    endpoints = {
        "account-information",
        "search-person",
        "search-company",
        "search-suggestions",
        "enrich-person",
        "enrich-company",
        "bulk-enrich-person",
        "bulk-enrich-company",
    }

    def __init__(self, secret):
        self.secret = secret

    def request(self, path, payload=None):
        if path not in self.endpoints:
            raise ValueError("Endpoint desconhecido.")
        connection = HTTPSConnection(self.host, timeout=24)
        try:
            raw = json.dumps(payload, allow_nan=False).encode() if payload is not None else None
            connection.request(
                "GET" if raw is None else "POST",
                "/" + path,
                raw,
                {"X-KEY": self.secret, "Content-Type": "application/json", "Accept": "application/json"},
            )
            response = connection.getresponse()
            body = response.read(16_000_001)
            try:
                data = json.loads(body)
            except (ValueError, UnicodeError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            if response.status == 429:
                raise ProviderError(
                    "limit", "Limite de requisições da Prospeo. Tente novamente em instantes.", 429
                )
            if response.status >= 500 or response.status == 408:
                raise ProviderError("offline", "Prospeo temporariamente indisponível.", 503)
            if data.get("error") or response.status >= 300:
                code = str(data.get("error_code", "")).upper()
                if code in {"INVALID_API_KEY", "UNAUTHORIZED", "API_KEY_REVOKED"} or response.status == 401:
                    raise ProviderError("invalid", "Chave da Prospeo inválida. Confira a integração.", 401)
                if code == "INSUFFICIENT_CREDITS" or response.status == 402:
                    raise ProviderError("empty", "Saldo insuficiente na Prospeo.", 402)
                if code in {"NO_MATCH", "NO_RESULTS", "NO_MATCHES"}:
                    raise ProviderError("not_found", "Nenhum resultado para estes dados.", 404)
                if code in {"INTERNAL_ERROR", "SERVER_ERROR"}:
                    raise ProviderError("offline", "Falha temporária na Prospeo.", 503)
                if "PLAN" in code or "ACCESS" in code or response.status == 403:
                    raise ProviderError("plan", "O plano atual não permite esta consulta.", 403)
                hint = re.sub("[^A-Z_0-9]", "", code)[:60]
                raise ProviderError(
                    "filters", "Confira os filtros e os valores aceitos pela Prospeo. " + hint, 422
                )
            if data.get("error") is not False:
                raise ProviderError("offline", "Resposta incompleta da Prospeo.", 503)
            return data
        except (OSError, HTTPException) as exc:
            raise ProviderError("offline", "A conexão com a Prospeo foi interrompida.", 503) from exc
        finally:
            connection.close()

    def account(self):
        row = self.request("account-information").get("response", {})
        if not isinstance(row, dict) or type(row.get("remaining_credits")) != int:
            raise ProviderError("offline", "Não foi possível consultar o saldo.", 503)
        return dict(
            plan=str(row.get("current_plan") or ""),
            remaining=row["remaining_credits"],
            used=row.get("used_credits"),
            renewal=row.get("next_quota_renewal_date"),
        )

    def suggest(self, name, term):
        field, values = SUGGESTIONS[name]
        result = self.request("search-suggestions", {field: term})
        return [v.get("name") if isinstance(v, dict) else v for v in result.get(values) or []][:25]

    def search(self, kind, filters, page):
        result = self.request("search-" + kind, dict(filters=filters, page=page))
        if not isinstance(result.get("results"), list):
            raise ProviderError("offline", "Resposta de pesquisa incompleta.", 503)
        items = [flatten(x, kind) for x in result["results"]]
        meta = result.get("pagination") or {}
        return (
            items,
            dict(
                page=page,
                pages=min(1000, int(meta.get("total_page") or 1)),
                total=int(meta.get("total_count", len(items))),
            ),
            int(bool(items) and not result.get("free")),
        )

    def enrich(self, kind, items, mobile, verified):
        data = [lookup(row, kind) for row in items]
        multiple = len(items) > 1
        options = {}
        if kind == "person":
            options.update(enrich_mobile=mobile, only_verified_email=verified)
        if multiple:
            options["data"] = [dict(row, identifier=str(i)) for i, row in enumerate(data)]
            response = self.request("bulk-enrich-" + kind, options)
            if not isinstance(response.get("matched"), list) or type(response.get("total_cost")) != int:
                raise ProviderError("offline", "Não foi possível conciliar o lote.", 503)
            matches = {str(x["identifier"]): flatten(x, kind) for x in response["matched"]}
            return [matches.get(str(i)) for i in range(len(data))], response["total_cost"]
        response = self.request("enrich-" + kind, dict(data=data[0], **options))
        if not response.get(kind):
            return [None], 0
        row = flatten(response, kind)
        cost = 10 if mobile and row.get("phone") else int(kind == "company" or bool(row.get("email")))
        return [row], 0 if response.get("free_enrichment") else int(response.get("cost", cost))


SUGGESTIONS = {
    "location": ("location_search", "location_suggestions"),
    "title": ("job_title_search", "job_title_suggestions"),
    "industry": ("industry_search", "industry_suggestions"),
    "technology": ("technology_search", "technology_suggestions"),
}
FIELDS = {
    "name": ("Nome", "person_name"),
    "title": ("Cargo", "person_job_title"),
    "department": ("Departamento", "person_department"),
    "seniority": ("Senioridade", "person_seniority"),
    "location": ("Localização da pessoa", "person_location_search"),
    "past": ("Cargos anteriores", "person_past_job_title"),
    "company": ("Nome da empresa", "company"),
    "domain": ("Domínio", "company"),
    "industry": ("Indústria / segmento", "company_industry"),
    "technology": ("Tecnologias", "company_technology"),
    "hq": ("Sede", "company_location_search"),
    "keywords": ("Palavras-chave da empresa", "company_keywords"),
}
RANGES = {
    "months": ("Meses no cargo", "person_time_in_current_role"),
    "staff": ("Funcionários", "company_headcount_custom"),
    "year": ("Ano de fundação", "company_founded"),
    "revenue": ("Receita estimada", "company_revenue"),
    "growth": ("Crescimento % · 12 meses", "company_headcount_growth"),
}
LOCAL = dict(
    registered="Cadastrado",
    listed="Em alguma lista",
    sent="Recebeu campanha",
    blocked="Bloqueado",
    unsubscribed="Descadastrado",
    bounced="Bounce",
    crm="Empresa no CRM",
    enriched="Enriquecido",
)
SUGGEST_FOR = dict(
    location="location",
    hq="location",
    title="title",
    past="title",
    technology="technology",
    industry="industry",
)
SCOPE = {"domain": "websites", "company": "names", "ids": "company_oids"}


def domain(value):
    value = str(value or "").strip().lower()
    try:
        host = urlsplit(value if "://" in value else "//" + value).hostname or ""
        host = host.removeprefix("www.").rstrip(".").encode("idna").decode()
    except (ValueError, UnicodeError):
        return ""
    return host if len(host) <= 253 and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host) else ""


def clean(value, n=250):
    return " ".join(str(value or "").replace("\x00", "").split())[:n]


def url(value, linkedin=False):
    try:
        address = urlsplit(str(value or "").strip())
        host = (address.hostname or "").lower().removeprefix("www.")
        if address.scheme in ("http", "https") and host and not address.username:
            if linkedin and host != "linkedin.com" and not host.endswith(".linkedin.com"):
                return ""
            return address.geturl()[:500]
    except ValueError:
        pass
    return ""


def linkedin(value):
    match = re.search(r"(?:^|[./])linkedin\.com/in/([^?#/ ]+)", str(value or "").lower())
    return "https://www.linkedin.com/in/" + match[1][:390] if match else ""


def phone(value):
    digits = re.sub(r"\D", "", str(value or ""))
    return digits.lstrip("0") if 7 <= len(digits) <= 18 and "*" not in str(value) else ""


def lookup(item, kind):
    if item.get("external"):
        return {kind + "_id": item["external"]}
    if kind == "person" and item.get("email"):
        return {"email": item["email"]}
    if item.get("linkedin"):
        return {"linkedin_url" if kind == "person" else "company_linkedin_url": item["linkedin"]}
    base = (
        {"company_website": item["domain"]} if item.get("domain") else {"company_name": item.get("company")}
    )
    if kind == "person":
        base["full_name"] = item.get("name")
    if not all(base.values()):
        raise ValueError("Informe e-mail, LinkedIn ou nome e domínio.")
    return base


def value_of(detail, key):
    value = detail.get(key)
    if not value or "*" in str(value) or detail.get("revealed") is False:
        return ""
    return clean(value, 320)


def flatten(data, kind):
    p = data.get("person") or {}
    c = data.get("company") or {}
    place = p.get("location") or c.get("location") or {}
    email = p.get("email") or {}
    mobile = p.get("mobile") or {}
    address = value_of(email, "email").lower()
    number = value_of(mobile, "mobile")
    return dict(
        external=clean(p.get("person_id") if kind == "person" else c.get("company_id"), 128),
        org=clean(c.get("company_id"), 128),
        name=clean(p.get("full_name") or c.get("name")),
        first=clean(p.get("first_name"), 120),
        last=clean(p.get("last_name"), 120),
        title=clean(p.get("current_job_title")),
        department=", ".join(p.get("departments") or [])[:120],
        seniority=clean(p.get("seniority")),
        company=clean(c.get("name"), 180),
        legal=clean(c.get("legal_name")),
        linkedin=linkedin(p.get("linkedin_url")) if kind == "person" else url(c.get("linkedin_url"), True),
        domain=domain(c.get("domain") or c.get("website")),
        website=url(c.get("website")),
        logo=url(c.get("logo_url")),
        photo=url(p.get("profile_picture_url") or p.get("photo_url")),
        city=clean(place.get("city"), 120),
        state=clean(place.get("state"), 120),
        country=clean(place.get("country"), 120),
        industry=clean(c.get("industry"), 120),
        staff=c.get("employee_count") or c.get("employee_range"),
        year=c.get("founded") or c.get("founded_year"),
        revenue=c.get("revenue_range") or c.get("revenue"),
        description=clean(c.get("description"), 3000),
        technology=c.get("technologies") or c.get("technology") or [],
        email=address if "@" in address else "",
        phone=number if phone(number) else "",
        email_status=clean(email.get("status")).upper(),
        phone_status=clean(mobile.get("status")).upper(),
    )


def filters_for(kind, values):
    """Build a positive, documented search. Sendra-only filters never reach Prospeo."""
    if kind not in ("person", "company") or not isinstance(values, dict):
        raise ValueError("Tipo de pesquisa inválido.")
    exact, details, filters = {}, {}, {}
    allowed = set(FIELDS) | set(RANGES) | {"email", "mobile", "similar", "ids", "internal", "people_per_org"}
    if set(values) - allowed:
        raise ValueError("Filtro desconhecido.")
    for key, raw in values.items():
        if key == "internal" or not raw:
            continue
        if kind == "company" and key in (
            "name",
            "title",
            "past",
            "seniority",
            "department",
            "location",
            "months",
            "email",
            "mobile",
            "ids",
            "people_per_org",
        ):
            raise ValueError("Filtro disponível apenas em Pessoas.")
        if key in FIELDS or key == "ids":
            if not isinstance(raw, dict) or set(raw) - {"include", "exclude"}:
                raise ValueError("Confira a seleção do filtro.")
            limits = 100 if key in ("title", "location", "hq", "past") else 500
            part = {}
            for mode, terms in raw.items():
                if not isinstance(terms, list) or len(terms) > limits:
                    raise ValueError(f"Use até {limits} valores por filtro.")
                clean_terms = [domain(x) if key == "domain" else clean(x, 200) for x in terms]
                if not all(clean_terms):
                    raise ValueError("Domínio ou termo inválido.")
                if terms:
                    part[mode] = list(dict.fromkeys(clean_terms))
            if not part:
                continue
            if key in SCOPE:
                exact[SCOPE[key]] = part
            else:
                if key in ("name", "department", "seniority") and len(part) > 1:
                    raise ValueError("Escolha incluir ou excluir nesse filtro.")
                if key == "title":
                    part["match_mode"] = "CONTAINS"
                filters[FIELDS[key][1]] = part
        elif key in RANGES:
            attrs = {
                k: (clean(v, 30) if key == "revenue" else int(v))
                for k, v in raw.items()
                if k in ("min", "max") and v not in (None, "")
            }
            if attrs:
                if key == "growth":
                    attrs["timeframe_month"] = 12
                filters[RANGES[key][1]] = attrs
        elif key in ("email", "mobile"):
            if raw != "VERIFIED" and (key != "mobile" or raw != "UNAVAILABLE"):
                raise ValueError("Status de contato não suportado.")
            details[key] = [raw]
        elif key == "people_per_org":
            filters["max_person_per_company"] = int(raw)
        elif key == "similar":
            if not domain(raw):
                raise ValueError("Use um domínio de referência.")
            filters["company_lookalike"] = dict(domain=domain(raw))
    if details:
        filters["person_contact_details"] = dict(details, operator="AND")
    if exact:
        filters["company"] = exact
    if not any(
        (
            "include" in x
            or any("include" in y for y in x.values() if isinstance(y, dict))
            or any(key not in ("exclude", "match_mode") for key in x)
            and k != "company"
        )
        for k, x in filters.items()
        if isinstance(x, dict)
    ):
        raise ValueError("Use pelo menos um filtro inclusivo da Prospeo.")
    return filters


# Multi-label nearest-neighbour classifier. Keep the training examples local to
# the module; neither CRM data nor a user's prompt leaves Sendra during review.
_INTENTS = {
    ("sent", "no"): (
        "nunca abordados",
        "sem contato comercial",
        "ainda nao contatados",
        "nunca receberam campanhas",
        "sem prospeccao anterior",
        "sem abordagem previa",
        "ninguem da equipe entrou em contato",
        "fora das campanhas anteriores",
    ),
    ("sent", "yes"): ("ja receberam campanhas", "ja abordados pela equipe", "receberam nossos emails"),
    ("blocked", "no"): ("excluir pessoas bloqueadas", "livres de bloqueios", "sem restricoes de envio"),
    ("blocked", "yes"): ("somente bloqueados", "apenas bloqueados"),
    ("listed", "no"): ("fora das listas", "ainda sem listas", "nenhuma lista", "nao pertencem a listas"),
    ("listed", "yes"): ("ja estao nas listas", "incluidos em listas"),
    ("registered", "no"): ("fora da base", "novos leads", "ainda nao registrados", "ainda nao cadastrados"),
    ("registered", "yes"): ("ja cadastrados", "ja fazem parte da base", "ja sao contatos"),
    ("unsubscribed", "no"): ("excluir descadastrados", "sem descadastro", "evitar opt out"),
    ("bounced", "no"): ("sem bounces", "excluir devolucoes", "ignorar emails invalidos"),
    ("enriched", "no"): ("ainda nao enriquecidos", "nunca enriquecidos", "sem enriquecimento"),
    ("enriched", "yes"): ("ja enriquecidos", "apenas enriquecidos"),
    ("crm", "no"): ("empresas fora do crm", "empresas ausentes do crm"),
    ("crm", "yes"): ("empresas ja no crm", "empresas no crm"),
}


def _features(words):
    return frozenset(word[i : i + 3] for word in words for i in range(len(word) - 2))


_EXAMPLES = [
    (label, _features(text.split()), len(text.split())) for label, texts in _INTENTS.items() for text in texts
]


def _intent_scores(plain):
    words = plain.split()
    best = {}
    for start in range(len(words)):
        for size in range(2, min(6, len(words) - start) + 1):
            features = _features(words[start : start + size])
            if not features:
                continue
            for (field, value), example, length in _EXAMPLES:
                if length != size:
                    continue
                similarity = 2 * len(features & example) / (len(features) + len(example))
                if similarity >= 0.81 and similarity > best.get(field, (0, None))[0]:
                    best[field] = similarity, value
    return {key: v for key, (_, v) in best.items()}


def interpret(prompt, kind):
    """Map unambiguous language to editable filters. Never run a search here."""
    phrase = clean(prompt, 1500)
    plain = unicodedata.normalize("NFKD", phrase).encode("ascii", "ignore").decode().lower()
    out, local = {}, _intent_scores(plain)

    def add(field, value):
        values = out.setdefault(field, {"include": []})["include"]
        if value not in values:
            values.append(value)

    if kind == "person":
        roles = {
            "CEO": r"\bceos?\b|diretor(?:a|es)? executiv",
            "Founder": r"fundador|founder",
            "Marketing Director": r"diretor\w* (?:de )?marketing",
            "CMO": r"\bcmos?\b",
            "CTO": r"\bctos?\b|diretor\w* (?:de )?tecnologia",
            "Sales Director": r"diretor\w* (?:de )?vendas",
            "Marketing Manager": r"gerente\w* (?:de )?marketing",
            "Owner": r"proprietari|donos?\b",
        }
        for role, pattern in roles.items():
            if re.search(pattern, plain):
                add("title", role)
        if re.search(r"\be-?mail", plain) and not re.search(r"sem e-?mail", plain):
            out["email"] = "VERIFIED"
        if "telefone" in plain or "celular" in plain:
            out["mobile"] = "VERIFIED"
    for pattern, location in (
        (r"\bbrasil", "Brazil"),
        (r"portugal", "Portugal"),
        (r"estados unidos", "United States"),
    ):
        if re.search(pattern, plain):
            add("hq", location)
    for pattern, location in (
        (r"sao paulo", "São Paulo"),
        (r"rio de janeiro", "Rio de Janeiro"),
        ("curitiba", "Curitiba"),
        ("belo horizonte", "Belo Horizonte"),
        ("porto alegre", "Porto Alegre"),
    ):
        if re.search(pattern, plain):
            add("location" if kind == "person" else "hq", location)
    for term, label in [
        ("tecnologia", "Software Development"),
        ("software", "Software Development"),
        ("marketing", "Advertising Services"),
        ("saude", "Hospitals and Health Care"),
        ("financeir", "Financial Services"),
        ("educacao", "Higher Education"),
    ]:
        if term in plain and (term != "marketing" or re.search(r"empresa\\w* (?:de )?marketing", plain)):
            add("industry", label)
    for term in ("saas", "b2b", "e-commerce", "fintech", "startup"):
        if term in plain:
            add("keywords", term)
    match = re.search(
        r"(\d+)\s*(?:a|ate|e|-|to)\s*(\d+)\s*(?:funcionario|colaborador|pessoa|employee)", plain
    )
    if match:
        out["staff"] = dict(min=int(match[1]), max=int(match[2]))
    elif match := re.search(
        r"(?:mais de|acima de|over)\s*(\d+)\s*(?:funcionario|colaborador|employee)", plain
    ):
        out["staff"] = dict(min=int(match[1]) + 1)
    if re.search("ainda nao|nunca|nao (?:foram|tenham sido|abordad)|sem abordagem", plain):
        local["sent"] = "no"
    if "novos contatos" in plain or "nao cadastrad" in plain:
        local["registered"] = "no"
    if "sem lista" in plain:
        local["listed"] = "no"
    if "sem bloqueio" in plain or "sem restric" in plain:
        local["blocked"] = "no"
    if "baixa saturacao" in plain:
        local["pressure"] = [0, 30]
    if "crm" in plain and "crm" not in local:
        local["crm"] = "no" if "fora do crm" in plain else "yes"
    if "alta saturacao" in plain:
        local["pressure"] = [70, 100]
    if match := re.search(r"saturacao (?:entre )?(\d+) (?:e|a|ate) (\d+)", plain):
        local["pressure"] = [int(match[1]), int(match[2])]
    if match := re.search(r"(?:da lista|na lista) [\"']([^\"']+)[\"']", phrase, re.I):
        local["lists"] = [match[1]]
    if local:
        out["internal"] = local
    return out
