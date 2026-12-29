import re
import ipaddress
import http.client
from concurrent.futures import ThreadPoolExecutor

from .checks import DNS, auth, check, record, reverse, locate, smtp, PASS, FAIL, WARN, UNKNOWN
from .sources import blacklist
from ..emails.mailbox import hostname


def addresses(dns, host):
    data = (dns.query(host, "A") or []) + (dns.query(host, "AAAA") or [])
    return [ip for ip in data if ipaddress.ip_address(ip).is_global][:16]


def inspect(asset, config, redis_url):
    name, kind, opts = asset.name, asset.kind, asset.options
    dns = DNS(redis_url)
    info, checks = {}, []
    if kind == "domain":
        checks = auth(dns, name, opts)
        for key, label, rr, prefix, action in (
            ("MX",name,"MX","","Configure o servidor de recebimento e sua prioridade."),
            ("A",name,"A","","Confira a configuração IPv4."),
            ("AAAA",name,"AAAA","","Publique IPv6 se houver suporte."),
            ("CNAME",name,"CNAME","","Use um alias apenas em nomes compatíveis."),
            ("NS",name,"NS","","Confira a delegação no registrador."),
            ("MTA-STS","_mta-sts."+name,"TXT","v=STSv1","Publique a política HTTPS e seu identificador TXT."),
            ("TLS-RPT","_smtp._tls."+name,"TXT","v=TLSRPTv1","Indique o endereço para relatórios TLS."),
            ("BIMI","default._bimi."+name,"TXT","v=BIMI1","Valide o logotipo e a política DMARC."),
            ("DNSSEC",name,"DS","","Confira a cadeia de confiança no registrador e no resolvedor validador."),
        ):
            item = record(dns,label,rr,key,action,prefix,optional=key not in ("NS","MX"))
            if key == "DNSSEC" and item["state"] == PASS:
                if (name.lower(),rr) in getattr(dns,"authenticated",set()):
                    item["value"] = "DS autenticado pelo resolvedor (AD) · " + item["value"]
                else:
                    item["state"] = UNKNOWN
                    item["value"] = "DS publicado. Cadeia sem confirmação do resolvedor. " + item["value"]
            checks.append(item)
        for key, field in (("Return-Path","return_path"), ("Rastreamento","tracking")):
            target = opts.get(field)
            if target:
                checks.append(record(dns,target,"MX" if field == "return_path" else "A",key,
                                     "Confira o domínio configurado no seu provedor."))
            else:
                checks.append(check(key, UNKNOWN, "Domínio pendente", "Nome resolvível", "Edite o domínio e informe o endereço."))
        if not opts.get("ip"):
            checks.append(check("PTR", UNKNOWN, "IP de saída não informado", "Identidade de envio confirmada",
                                "Informe o IP efetivo de saída na edição do domínio."))
        if opts.get("ip"):
            checks.append(reverse(dns, opts["ip"]))
        if opts.get("server"):
            checks.extend(smtp(opts["server"], opts))
        else:
            checks.extend(check(key, UNKNOWN, "SMTP sem vínculo", "Servidor de saída autorizado",
                                "Associe o domínio ao servidor usado para enviar mensagens.") for key in ("TLS","SMTP"))
        for key in ("List-Unsubscribe","List-Unsubscribe-Post"):
            checks.append(check(key, UNKNOWN, "Amostra pendente", "Cabeçalho verificado",
                                "Envie uma mensagem original em Autenticação DNS."))
    if kind == "smtp":
        info["ips"] = addresses(dns, name)
        info["domains"] = [opts["domain"]] if opts.get("domain") else []
        checks.extend(smtp(name, opts))
        checks.extend(reverse(dns, ip) for ip in info["ips"][:4])
    if kind == "ip":
        checks.append(reverse(dns, name))
        info.update(locate(name))
        if config.get("ipinfo"):
            from .connectors import ipinfo
            try:
                details = ipinfo(name, config["ipinfo"])
                for key,value in details.items():
                    if not info.get(key):
                        info[key]=value
            except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException):
                info["location_source"]="IPinfo indisponível. Confira a licença, a chave e o limite de consultas."
        info["hostname"] = (dns.query(ipaddress.ip_address(name).reverse_pointer,"PTR") or [None])[0]
    if kind in ("domain","ip"):
        checks.append(blacklist(dns, name, kind, config.get("dqs")))
    return {"checks":checks, "info":info}


def sample(raw, domain):
    import dkim
    from email import policy
    from email.parser import BytesParser
    message = BytesParser(policy=policy.default).parsebytes(raw)
    authors = getattr(message["From"], "addresses", ())
    if len(authors) != 1 or (authors[0].domain or "").lower() != domain:
        raise ValueError("Escolha um arquivo .eml do domínio monitorado.")
    output = []
    envelope = str(message.get("Return-Path","")).strip("<> ").lower()
    if "@" in envelope:
        from .checks import spf
        header = str(message.get("Received-SPF",""))
        source = re.search(r"client-ip=([0-9a-fA-F:.]+)",header,re.I)
        path = envelope.rsplit("@",1)[1]
        path = hostname(path)
        if source:
            address = str(ipaddress.ip_address(source[1]))
            analysis = spf(DNS(None), path, address)
            aligned = path == domain
            analysis.update(key="Alinhamento SPF", value=path+" · alinhamento estrito: "+("sim" if aligned else "não")+" · "+analysis["value"])
            if not aligned and analysis["state"]==PASS:
                analysis["state"]=WARN
            output.append(analysis)
        else:
            output.append(check("Alinhamento SPF",UNKNOWN,path,"IP de origem registrado no Received-SPF",
                                "Envie o original recebido pelo destinatário, com os cabeçalhos de transporte."))
    signatures = message.get_all("DKIM-Signature", [])
    valid_unsubscribe = False
    for index, entry in enumerate(signatures[:5]):
        from .checks import tags
        fields = tags(str(entry))
        try:
            instance = dkim.DKIM(raw,timeout=4)
            ok = instance.verify(idx=index)
        except (dkim.DKIMException, ValueError, TypeError, IndexError, KeyError, OSError):
            ok = False
        covered = {name.strip().lower() for name in fields.get("h","").split(":")}

        aligned = fields.get("d","").lower() == domain
        valid_unsubscribe |= bool(ok and aligned and {"list-unsubscribe","list-unsubscribe-post"}.issubset(covered))
        detail = f"d={fields.get('d')} · s={fields.get('s')} · assinatura {'válida' if ok else 'sem validação'} · alinhamento estrito {'sim' if aligned else 'não'}"
        output.append(check("DKIM", PASS if ok and aligned else WARN if ok else FAIL, detail,
                            "Assinatura válida e alinhada", "Verifique o seletor e preserve o conteúdo assinado."))
        output[-1]["selector"] = fields.get("s","")
        output[-1]["aligned"] = bool(ok and aligned)
    if not signatures:
        output.append(check("DKIM", FAIL, "Sem assinatura", "DKIM-Signature presente", "Ative a assinatura no provedor."))
    valid_links = True
    for header, rule in (("List-Unsubscribe",r"<https://[^>]+>"),("List-Unsubscribe-Post",r"List-Unsubscribe=One-Click")):
        found = str(message.get(header, ""))
        valid_links &= bool(re.search(rule,found,re.I))
        output.append(check(header, PASS if re.search(rule,found,re.I) else FAIL,
                            "Presente" if found else "Ausente", rule, "Habilite o descadastro com um clique."))
    if not valid_unsubscribe or not valid_links:
        output.append(check("One-click",FAIL,"Descadastro sem URL ou cabeçalhos autenticados",
                            "List-Unsubscribe e List-Unsubscribe-Post na mesma assinatura",
                            "Inclua os dois cabeçalhos no campo h= da assinatura DKIM."))
    else:
        output.append(check("One-click",PASS,"Cabeçalhos protegidos pela assinatura DKIM",
                            "Chamada de descadastro autenticada","Mantenha a assinatura após o processamento dos links."))
    if not envelope or "@" not in envelope:
        output.append(check("Alinhamento SPF",UNKNOWN,"Return-Path ausente","Domínio de envelope identificado",
                            "Use o arquivo entregue com os cabeçalhos originais."))
    return output
