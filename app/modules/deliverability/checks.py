"""Bounded DNS checks. Transport failures remain distinct from negative answers."""
import hashlib
import ipaddress
import json
import os
import re
import ssl
import smtplib
from datetime import datetime, timezone

import dns.flags
import dns.resolver
import redis
from flask import current_app

from ..emails.mailbox import SecureSMTP, hostname

PASS, FAIL, WARN, UNKNOWN = "pass", "fail", "warn", "unknown"


def check(key, state, value, expected, action, impact="Autenticação e confiança do remetente", record=""):
    return dict(key=key, state=state, value=str(value or "Sem registro")[:2400], expected=expected,
                action=action, impact=impact, record=record)


class DNS:
    def __init__(self, url):
        self.cache = redis.Redis.from_url(url, socket_timeout=1, socket_connect_timeout=1) if url else None
        self.remaining = 72
        self.authenticated = set()
        self.responses = {}
        self.resolver = dns.resolver.Resolver()
        self.resolver.use_edns(edns=0, ednsflags=dns.flags.DO, payload=1232)

    def query(self, name, rr="TXT"):
        if self.remaining <= 0:
            return None
        self.remaining -= 1
        key = "delivery:dns:" + hashlib.sha256((name.lower()+"|"+rr).encode()).hexdigest()
        if self.cache and rr != "DS":
            try:
                hit = self.cache.get(key)
                if hit:
                    return json.loads(hit)
            except (redis.RedisError, ValueError):
                self.cache = None
        try:
            answer = self.resolver.resolve(name.rstrip(".")+".", rr, lifetime=3, search=False)
        except dns.resolver.NXDOMAIN:
            self.responses[(name,rr)] = "NXDOMAIN"
            return []
        except dns.resolver.NoAnswer:
            self.responses[(name,rr)] = "NODATA"
            return []
        except (dns.exception.DNSException, ValueError, UnicodeError):
            return None
        # The AD flag is evidence only when provided by a trusted validating resolver.
        if answer.response.flags & dns.flags.AD:
            self.authenticated.add((name.lower(), rr))
        values = ["".join(chunk.decode(errors="replace") for chunk in item.strings)
                  if rr == "TXT" else str(item).rstrip(".") for item in answer]
        if self.cache and rr != "DS" and answer.rrset is not None and answer.rrset.ttl > 0:
            try:
                ttl = min(answer.rrset.ttl, max(0, int(answer.expiration - datetime.now().timestamp())))
                if ttl:
                    self.cache.setex(key, ttl, json.dumps(values))
            except redis.RedisError:
                self.cache = None
        return values


def record(dns, name, rr, title, action, prefix="", optional=False):
    values = dns.query(name, rr)
    if values is None:
        return check(title, UNKNOWN, "Consulta inconclusiva", rr, "Confira o resolvedor e repita a consulta.")
    selected = [v for v in values if v.lower().startswith(prefix.lower())]
    state = PASS if selected else WARN if optional else FAIL
    return check(title, state, " · ".join(selected), f"{rr} em {name} {prefix}", action)


def address_match(dns, name, mechanism, target, address):
    """Evaluate A/MX CIDR terms for a concrete sender. Never infer a match from a timeout."""
    import ipaddress
    ip = ipaddress.ip_address(address)
    base, _, size = mechanism.partition("/")
    if target:
        host, _, size = target.partition("/")
    else:
        host = name
    host = hostname(host)
    cidr4, _, cidr6 = size.partition("//")
    if size.startswith("/"):
        cidr4, cidr6 = "", size[1:]
    width = int((cidr4 if ip.version == 4 else cidr6) or ip.max_prefixlen)
    if not 0 <= width <= ip.max_prefixlen:
        raise ValueError
    names = [host]
    if base == "mx":
        answers = dns.query(host, "MX")
        if answers is None or len(answers)>10:
            return None
        names = [v.split()[-1] for v in answers if len(v.split())==2]
    unresolved = False
    for host in names:
        records = dns.query(host,"A" if ip.version==4 else "AAAA")
        if records is None:
            unresolved = True
        if any(ip in ipaddress.ip_network(f"{v}/{width}",strict=False) for v in records or []):
            return True
    return None if unresolved else False


def spf(dns, domain, address):
    lookups, networks, includes, issues = [], [], [], []
    incomplete = False

    def evaluate(name, stack):
        nonlocal incomplete
        if name in stack or len(lookups) > 10:
            issues.append("Ciclo ou mais de 10 consultas")
            return
        records = dns.query(name)
        if records is None:
            incomplete = True
            return
        entries = [v for v in records if v.lower().split()[:1] == ["v=spf1"]]
        if len(entries) != 1:
            issues.append(f"{name} · {len(entries)} registros SPF")
            return
        redirect = None
        matched = None
        for rule in entries[0].lower().split()[1:]:
            qualifier = rule[0] if rule[0] in "-+~?" else "+"
            mechanism, _, value = rule.lstrip("-+~?").partition(":")
            if mechanism == "all":
                if value:
                    issues.append("O mecanismo all não aceita argumentos")
                if qualifier == "+":
                    issues.append("+all autoriza qualquer IP")
                return matched or qualifier
            if mechanism.startswith("exp="):
                continue
            if mechanism.startswith("redirect="):
                redirect = mechanism[9:]
                continue
            try:
                if mechanism in ("ip4", "ip6"):
                    net = ipaddress.ip_network(value, strict=False)
                    if net.version != int(mechanism[-1]):
                        raise ValueError
                    networks.append(qualifier + value)
                    if address and ipaddress.ip_address(address) in net:
                        matched = matched or qualifier
                elif mechanism == "include" and value:
                    includes.append(value)
                    lookups.append(value)
                    if evaluate(hostname(value), stack + [name]) == "+":
                        matched = matched or qualifier
                elif mechanism in ("a", "mx", "ptr", "exists") or mechanism.startswith(("a/", "mx/")):
                    lookups.append(rule)
                    if len(lookups)>10:
                        break
                    if address and not matched:
                        if mechanism in ("ptr","exists") or "%" in value:
                            incomplete = True
                        else:
                            found = address_match(dns,name,mechanism,value,address)
                            if found is None:
                                incomplete = True
                            elif found:
                                matched = qualifier
                elif "=" not in rule:
                    raise ValueError
            except (ValueError, UnicodeError):
                issues.append("Mecanismo inválido: " + rule)
        if redirect and not matched and len(lookups) < 11:
            lookups.append(redirect)
            return matched or evaluate(redirect, stack + [name])
        return matched

    try:
        decision = evaluate(domain, [])
    except (ValueError, UnicodeError):
        decision = None
        issues.append("Domínio inválido no SPF")
    raw = dns.query(domain)
    value = " · ".join(v for v in raw or [] if v.lower().startswith("v=spf1"))
    if len(lookups) > 10:
        issues.append("Limite de 10 consultas excedido")
    state = FAIL if issues else UNKNOWN if incomplete else PASS if (address and decision=="+" or not address and decision=="-") else WARN
    if address and decision != "+" and not incomplete:
        state = FAIL
        issues.append("IP sem autorização explícita")
    extra = f"Termos DNS: {len(lookups)}/10 · includes: {', '.join(includes) or '—'} · redes: {', '.join(networks) or '—'}"
    extra += " · final: " + (next((t for t in value.split() if t.lower() in ("-all","~all","+all","?all","all")), "sem all"))
    if address:
        extra += f" · {address}: " + ("inconclusivo" if incomplete else "autorizado" if decision == "+" else "sem pass")
    return check("SPF", state, " · ".join([value, extra, *issues]), "Um SPF válido com até 10 consultas e -all",
                 "Unifique o TXT, confirme os IPs de saída e os includes antes de adotar -all.",
                 record="")


def tags(raw):
    return {k.strip().lower():v.strip() for chunk in raw.split(";") if "=" in chunk
            for k,v in [chunk.split("=",1)]}


def auth(dns, domain, options):
    import dkim
    checks = [spf(dns, domain, options.get("ip"))]
    selectors = options.get("selectors", [])
    if not selectors:
        checks.append(check("DKIM", UNKNOWN, "Seletor pendente", "Chave pública ativa", "Informe os seletores usados pelo provedor."))
    for selector in selectors:
        name = f"{selector}._domainkey.{domain}"
        values = dns.query(name)
        alias = dns.query(name,"CNAME")
        state, detail = UNKNOWN, "Consulta inconclusiva"
        if values is not None:
            state, detail = FAIL, "Chave ausente, duplicada ou inválida"
            if len(values) == 1:
                try:
                    _, bits, algorithm, _ = dkim.evaluate_pk(name.encode(), values[0].encode())
                    detail = f"{algorithm.decode()} · {bits} bits · {values[0]}"
                    state = PASS if bits >= 2048 or algorithm == b"ed25519" else WARN if bits >= 1024 else FAIL
                except (dkim.DKIMException, ValueError, TypeError, IndexError):
                    pass
        item = check("DKIM", state, f"{selector} · {detail}", "RSA ≥ 2048 bits ou Ed25519",
                            "Publique o TXT ou CNAME fornecido pelo serviço para " + name)
        item["selector"] = selector
        if alias:
            item["value"] += " · CNAME: "+", ".join(alias)
        checks.append(item)
    raw = dns.query("_dmarc." + domain)
    entries = [v for v in raw or [] if re.match(r"(?i)^v=DMARC1(?:;|$)",v)]
    settings = tags(entries[0]) if len(entries) == 1 else {}
    valid = (len(entries)==1 and len([v for v in entries[0].split(";") if v.strip()])==len(settings)
             and all(all(re.fullmatch(r"mailto:[^@,\s]+@[^@,\s]+",url.strip(),re.I)
                         for url in settings[k].split(",")) for k in ("rua","ruf") if k in settings)
             and settings.get("v") == "DMARC1" and settings.get("p") in ("none","quarantine","reject")
             and settings.get("sp","none") in ("none","quarantine","reject")
             and all(settings.get(k,"r") in ("s","r") for k in ("adkim","aspf"))
             and re.fullmatch(r"[0-9]{1,3}",settings.get("pct","100")) and int(settings.get("pct","100")) <= 100)
    state = UNKNOWN if raw is None else FAIL if not valid else WARN if settings["p"]=="none" or int(settings.get("pct",100))<100 else PASS
    description = " · ".join(entries) or ("Erro DNS" if raw is None else "Ausente")
    if valid:
        policy = settings["p"]
        mode = {"r":"relaxado","s":"estrito"}
        description += (f" · Política: {policy} · subdomínios: {settings.get('sp',policy)}"
                        f" · SPF: {mode[settings.get('aspf','r')]} · DKIM: {mode[settings.get('adkim','r')]}"
                        f" · RUA: {settings.get('rua','ausente')} · RUF: {settings.get('ruf','ausente')}")
    checks.append(check("DMARC", state, description,
                        "Uma política válida, com alinhamento SPF ou DKIM",
                        "Revise sp, aspf, adkim, rua e ruf. Confirme os relatórios antes de ativar quarantine ou reject.",
                        record="v=DMARC1; p=none" if raw == [] else ""))
    return checks


def reverse(dns, ip):
    addr = ipaddress.ip_address(ip)
    hosts = dns.query(addr.reverse_pointer, "PTR")
    state = UNKNOWN if hosts is None else FAIL
    for host in (hosts or [])[:5]:
        forward = dns.query(host, "A" if addr.version == 4 else "AAAA")
        if forward is None:
            state = UNKNOWN
        elif addr in {ipaddress.ip_address(v) for v in forward}:
            state = PASS
            break
    value = ", ".join(hosts or []) if hosts is not None else "Consulta inconclusiva"
    return check("PTR", state, ip+" → "+(value or "sem PTR")+" · FCrDNS: "+{PASS:"confirmado",FAIL:"divergente",UNKNOWN:"inconclusivo"}[state],
                 "PTR com retorno ao IP de origem (FCrDNS)", "Solicite o PTR ao provedor e confira o registro direto.",
                 "Identidade do servidor de saída")


def locate(ip):
    import geoip2.database
    data = {}
    for key in ("CITY", "ASN"):
        path = os.getenv("GEOLITE2_" + key)
        if not path:
            continue
        try:
            with geoip2.database.Reader(path) as reader:
                if key == "CITY":
                    city = reader.city(ip)
                    data.update(country=city.country.name, code=city.country.iso_code, region=city.subdivisions.most_specific.name,
                                city=city.city.name, lat=city.location.latitude, lon=city.location.longitude)
                else:
                    asn = reader.asn(ip)
                    data.update(asn=asn.autonomous_system_number, org=asn.autonomous_system_organization, cidr=str(asn.network))
        except (OSError, ValueError, geoip2.errors.AddressNotFoundError):
            continue
    return data


def smtp(name, options):
    expected = "EHLO, TLS e certificado válido"
    if not options.get("authorized"):
        return [check(k, UNKNOWN, "Aguardando autorização", expected, "Autorize o servidor nas configurações.") for k in ("SMTP","TLS")]
    port = options.get("port", 587)
    client = SecureSMTP(timeout=8)
    client._host = name
    client.context = ssl.create_default_context()
    client.implicit_tls = port == 465
    checks = []
    try:
        if client.connect(name, port)[0] != 220 or client.ehlo()[0] != 250:
            raise ValueError
        hello = client.ehlo_resp.decode(errors="replace").splitlines()
        identity = hello[0].split()[0].rstrip(".") if hello and hello[0].strip() else ""
        method = "TLS implícito" if client.implicit_tls else "STARTTLS" if client.has_extn("starttls") else "STARTTLS ausente"
        try:
            hostname(identity)
            identified = True
        except (ValueError, UnicodeError):
            identified = False
        checks.append(check("SMTP", PASS if identified else WARN, f"EHLO · {identity} · {method}",
                            expected, "Use um nome público qualificado no banner EHLO."))
        checks.append(check("EHLO", PASS if identified else WARN, " · ".join(hello), "Nome de host válido e extensões disponíveis",
                            "Ajuste a identificação pública e as extensões do servidor SMTP."))
        if not client.implicit_tls:
            client.starttls(context=client.context)
            if client.ehlo()[0] != 250:
                raise ValueError
        cert = client.sock.getpeercert()
        days = int((ssl.cert_time_to_seconds(cert["notAfter"]) - datetime.now(timezone.utc).timestamp()) / 86400)
        checks.append(check("TLS", WARN if days < 21 else PASS, f"{client.sock.version()} · {days} dias restantes · validade até {cert['notAfter']} · {name}",
                            "Certificado válido por mais de 21 dias", "Renove a cadeia de certificados TLS."))
    except (OSError, ValueError, smtplib.SMTPException) as error:
        if not checks:
            checks.append(check("TLS", UNKNOWN, "Sem negociação", expected, "Restabeleça o SMTP para validar o TLS."))
            checks.insert(0, check("SMTP", FAIL, type(error).__name__, expected, "Confira porta e disponibilidade."))
            return checks
        checks.append(check("TLS", FAIL, type(error).__name__, expected,
                            "Confira porta, disponibilidade e certificado do servidor."))
    finally:
        client.close()
    return checks
