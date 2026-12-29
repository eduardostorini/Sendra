"""No third-party DNSBL queries without explicit subscription and opt-in."""
from ipaddress import ip_address

from .checks import check, UNKNOWN, PASS, FAIL

# Only implemented responses with a known meaning can contribute to the score.
SOURCES = [
    ("Spamhaus ZEN · SBL/XBL/PBL", "IP", "https://check.spamhaus.org/", "Spamhaus DQS"),
    ("Spamhaus DBL", "Domínio", "https://check.spamhaus.org/", "Spamhaus DQS"),
    ("SpamCop", "IP", "https://www.spamcop.net/bl.shtml", "Requer autorização do operador"),
    ("Barracuda", "IP", "https://www.barracudacentral.org/lookups", "Cadastro de resolvedor"),
    ("SORBS", "IP", "", "Descontinuada"),
    ("UCEPROTECT 1 / 2 / 3", "IP, rede e ASN", "https://www.uceprotect.net/", "Validar licença e escopo"),
    ("SpamRATS", "IP", "https://www.spamrats.com/", "Requer autorização"),
    ("Invaluement", "IP e domínio", "https://www.invaluement.com/", "Assinatura"),
    ("SURBL", "Domínio", "https://www.surbl.org/", "Validar licença"),
    ("URIBL", "Domínio", "https://uribl.com/", "Validar licença"),
    ("SPFBL", "IP e domínio", "https://spfbl.net/", "Validar licença"),
    ("PSBL", "IP", "https://psbl.org/", "Validar disponibilidade"),
    ("Mailspike", "IP", "https://mailspike.org/", "Validar disponibilidade"),
    ("Hostkarma", "IP", "https://ipadmin.junkemailfilter.com/remove.php", "Validar disponibilidade"),
    ("Abusix", "IP e domínio", "https://abusix.com/", "Assinatura"),
    ("Spam Eating Monkey", "IP e domínio", "https://spameatingmonkey.com/", "Validar disponibilidade"),
    ("Backscatterer", "IP", "https://www.backscatterer.org/", "Validar licença"),
]
CODES = {2:"SBL · reputação", 3:"CSS · infraestrutura compartilhada", 4:"XBL · atividade abusiva",
         9:"DROP · infraestrutura", 10:"PBL · política do provedor", 11:"PBL · política de envio"}


def blacklist(dns, name, kind, key):
    zone = "zen" if kind == "ip" else "dbl"
    label = "Spamhaus " + zone.upper()
    action = "Ative uma assinatura DQS autorizada nas configurações."
    state, result = UNKNOWN, "Aguardando autorização"
    if key:
        query = ip_address(name).reverse_pointer.split(".ip6.arpa")[0].split(".in-addr.arpa")[0] if kind == "ip" else name
        suffix = f".{key}.{zone}.dq.spamhaus.net"
        control = "2.0.0.127" if kind == "ip" else "test"
        valid = dns.query(control + suffix, "A")
        # Wildcards and access errors must never be interpreted as a successful test.
        proof = "127.0.0.2" if zone=="zen" else "127.0.1.2"
        codes = dns.query(query + suffix, "A") if valid and proof in valid and all(
            ip_address(code).is_loopback and not code.startswith(("127.255.","127.0.0.1.")) for code in valid) else None
        result = "Limite, erro ou acesso indisponível"
        action = "Confirme o acesso DQS e os limites de consultas."
        if codes == [] and getattr(dns,"responses",{}).get((query+suffix,"A"))=="NXDOMAIN":
            state, result, action = PASS, "Sem listagem", "Acompanhe a reputação."
        elif codes:
            reasons = []
            for value in codes:
                number = int(value.split(".")[-1])
                if zone == "zen" and value.startswith("127.0.0.") and number in CODES:
                    reasons.append(CODES[number])
                elif zone == "dbl" and value.startswith("127.0.1.") and number in (2,4,5,6,102,103,104,105,106):
                    reasons.append("Domínio com atividade abusiva" if number < 100 else "Serviço compartilhado abusado")
            result = ", ".join(codes + reasons)
            if reasons and len(reasons)==len(codes):
                state, action = FAIL, "Confira o motivo, corrija a causa e solicite a revisão no portal da Spamhaus."
    row = check("Blacklists", state, result, "Sem listagem", action, "Rejeição ou filtragem pelo destinatário")
    row.update(source=label, url="https://check.spamhaus.org/", scope="IP" if kind == "ip" else "Domínio")
    row.update(subject=name, scope="IP" if kind=="ip" else "Domínio")
    if state==PASS:
        row["value"]="Consulta autorizada sem listagem · NXDOMAIN"
    if state==FAIL:
        row["codes"]=codes
        row["removal"]="https://check.spamhaus.org/"
    if state==FAIL:
        policy = any("PBL" in reason for reason in reasons)
        network = any("CSS" in reason or "compartilhad" in reason for reason in reasons)
        abuse = any("XBL" in reason or "abus" in reason for reason in reasons)
        row.update(codes=codes, severity="Média" if policy and len(codes)==1 else "Alta",
                   category="Política" if policy else "Infraestrutura compartilhada" if network else
                            "Atividade abusiva" if abuse else "Reputação",
                   removal="https://check.spamhaus.org/")
        if policy:
            row["action"]="Confirme se o IP permite envio direto. Use o relay autorizado da operadora em redes sujeitas a PBL."
        elif network:
            row["action"]="Identifique o serviço compartilhado afetado e peça uma análise ao provedor."
    return row
