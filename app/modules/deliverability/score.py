from collections import Counter

WEIGHTS = {"SPF":10, "DKIM":15, "DMARC":15, "PTR":10, "Blacklists":20, "TLS":5,
           "Bounce":10, "Spam":10, "SMTP":5}
GRADES = [(90, "Excelente", "#16a34a"), (75, "Bom", "#65a30d"), (60, "Regular", "#ca8a04"),
          (40, "Ruim", "#f97316"), (0, "Crítico", "#dc2626")]
STATES = {"pass":"Aprovado", "warn":"Atenção", "fail":"Falha", "unknown":"Indisponível"}


def rate(count, total):
    return round(100 * count / total, 3) if total else None


def stats(rows):
    result = Counter()
    for row in rows:
        result["sent"] += 1
        result[row.state] += 1
        result["spam"] += int(row.complaint)
    result["bounce"] = result["hard"] + result["soft"]
    # Acceptance and complaints are provider observations, not inferred from submission.
    result["confirmed"] = sum(result[k] for k in ("accepted","hard","soft","rejected"))
    complete = result["sent"] and result["confirmed"] == result["sent"]
    for name,key in (("delivery","accepted"),("bounce","bounce"),("spam","spam")):
        observed = result[key] or (complete and name!="spam")
        result[name+"_rate"] = rate(result[key],result["sent"]) if observed else None
    return dict(result)


def grade(value):
    if value is None:
        return "Sem dados", "#94a3b8"
    return next((label, color) for floor, label, color in GRADES if value >= floor)


def score(results, totals, config):
    weights = config.get("weights", WEIGHTS)
    observations = {key:[] for key in weights}
    for name, result in results.items():
        grouped = {}
        for check in result.get("checks", []):
            key = check["key"]
            if key in observations:
                grouped.setdefault(key, []).append(check["state"])
        for key, states in grouped.items():
            # A second selector or feed must not dilute an existing failure.
            state = max(states, key=["pass","warn","unknown","fail"].index)
            observations[key].append((name,state))
    for name, key, default in (("Bounce", "bounce", 2), ("Spam", "spam", .1)):
        value = totals.get(key + "_rate")
        if value is not None:
            ok = value <= config.get(key, default)
            observations[name].append(("Envios", "pass" if ok else "fail"))
    points = coverage = 0
    issues = []
    for key, weight in weights.items():
        samples = observations[key]
        if not samples:
            continue
        part = weight / len(samples)
        for name, state in samples:
            if state == "unknown":
                continue
            coverage += part
            gained = part * {"pass":1, "warn":.5, "fail":0}[state]
            points += gained
            if gained < part:
                issues.append(dict(name=name, key=key, gain=round(part-gained, 2)))
    points = round(points, 1) if coverage else None
    label, color = grade(points)
    return dict(points=points, coverage=round(coverage, 1), label=label, color=color,
                issues=sorted(issues, key=lambda x:-x["gain"]))
