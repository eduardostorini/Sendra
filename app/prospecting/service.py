"""Tenant authorization, encrypted transient records, debit guards and provider health."""

import base64
import hashlib
import json
from contextlib import contextmanager
from datetime import timezone

from cryptography.fernet import Fernet, InvalidToken
from flask import abort, current_app, g

from app.extensions import db, workspace_key
from app.users import AccountUser, memberships
from app.modules.contacts.models import utcnow
from app.queue_data import broker
from .models import Connection, Record
from .provider import Prospeo, ProviderError

SCOPES = ("read", "spend", "import", "export", "schedule")
TTL = 24 * 3600
FRESH = 89 * 86400


def iso(value):
    if value:
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def seal(value):
    secret = current_app.secret_key
    if not secret or (len(secret) < 32 and not current_app.testing):
        raise ValueError("Defina SECRET_KEY de pelo menos 32 caracteres no servidor.")
    key = hashlib.sha256(("prospeo:" + secret).encode()).digest()
    return (
        Fernet(base64.urlsafe_b64encode(key)).encrypt(json.dumps(value, ensure_ascii=False).encode()).decode()
    )


def unseal(blob):
    try:
        key = hashlib.sha256(("prospeo:" + current_app.secret_key).encode()).digest()
        return json.loads(Fernet(base64.urlsafe_b64encode(key)).decrypt(blob.encode()))
    except (InvalidToken, AttributeError, ValueError):
        raise ValueError("Credencial ou lote indisponível. Reconfigure a integração.") from None


def users(space):
    return (
        AccountUser.query.join(memberships, AccountUser.id == memberships.c.user_id)
        .filter(memberships.c.workspace_id == space)
        .order_by(AccountUser.created_at, AccountUser.id)
        .all()
    )


def actor():
    if g.get("user"):
        return g.user.id
    if current_app.testing and current_app.config.get("LOGIN_DISABLED"):
        return 0
    abort(403)


def connection(space, lock=False):
    q = Connection.query.filter_by(workspace_id=space)
    if lock:
        q = q.populate_existing().with_for_update()
    return q.first()


def rights(space, user, link=None):
    if user == 0 and current_app.testing:
        return {"manage", *SCOPES}
    members = users(space)
    if not any(person.id == user for person in members):
        return set()
    if not members:
        return set()
    if user == (link.owner if link else members[0].id):
        return {"manage", *SCOPES}
    return set((link.grants or {}).get(str(user), ())) if link else set()


def ready(link):
    return bool(link and link.enabled and link.secret and link.state not in ("invalid", "disconnected"))


def authorize(*need, connected=True):
    key, user = workspace_key(), actor()
    cfg = connection(key)
    granted = rights(key, user, cfg)
    if not set(need) <= granted:
        abort(403)
    if connected and not ready(cfg):
        abort(403)
    return cfg


def meter(cfg):
    return dict(
        state=cfg.state if cfg else "disconnected",
        enabled=ready(cfg),
        configured=bool(cfg and cfg.secret),
        synced=iso(cfg.synced) if cfg else None,
        **(cfg.account if cfg else {}),
    )


def audit(space, user, action, count=0, cost=0, info=None, run_id=None):
    db.session.add(
        Record(
            workspace_id=space,
            user_id=user,
            action=action,
            count=count,
            cost=cost,
            info=info or {},
            run_id=run_id,
        )
    )


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()


def provider(cfg):
    if not ready(cfg):
        raise ProviderError("disabled", "Ative a integração para continuar.", 403)
    return Prospeo(unseal(cfg.secret))


def sync(cfg, key=None):
    account = (Prospeo(key) if key else provider(cfg)).account()
    if cfg:
        cfg.account = account
        cfg.synced = utcnow()
        cfg.state = "connected" if cfg.enabled else "disabled"
    return account


def invalidate(cfg, error):
    if error.code == "invalid":
        cfg.enabled = False
        cfg.state = "invalid"
    elif error.code == "empty":
        cfg.account = {**cfg.account, "remaining": 0}
    elif error.code in ("offline", "limit"):
        cfg.state = error.code


def cache():
    if current_app.testing:
        return current_app.extensions.setdefault("prospeo_cache", {})
    return broker()


def put(key, item, ttl=TTL):
    data = seal(item)
    if current_app.testing:
        cache()[key] = data
    else:
        cache().setex(key, ttl, data)


def get(key):
    stored = cache().get(key)
    if stored:
        return unseal(stored.decode() if isinstance(stored, bytes) else stored)


def prefix(cfg):
    return "prospeo:" + cfg.workspace_id + ":" + str(cfg.revision) + ":"


def key_for(row, kind):
    identifier = (
        row.get("external")
        or row.get("email")
        or row.get("linkedin")
        or ((row.get("name") or "").lower(), row.get("domain"))
    )
    return digest([kind, identifier])


def keep(cfg, user, kind, row):
    item = key_for(row, kind)
    put(prefix(cfg) + str(user) + ":result:" + item, row)
    return item


def picked(cfg, user, kind, keys):
    if not isinstance(keys, list) or not 1 <= len(keys) <= 10000:
        raise ValueError("Selecione de 1 a 10 mil registros.")
    key = prefix(cfg) + str(user) + ":result:"
    ids = list(dict.fromkeys(keys))
    if any(not isinstance(k, str) or len(k) != 64 for k in ids):
        raise ValueError("Seleção inválida.")
    if current_app.testing:
        data = [cache().get(key + k) for k in ids]
    else:
        data = cache().mget([key + k for k in ids])
    result = []
    for entry in data:
        if not entry:
            raise ValueError("Seleção expirada. Refaça a pesquisa antes de continuar.")
        row = unseal(entry.decode() if isinstance(entry, bytes) else entry)
        if row.get("kind", kind) != kind:
            raise ValueError("Tipo de resultado incorreto.")
        result.append(row)
    return result


@contextmanager
def lease(space, name, ttl=120):
    """A crash may expire the lease. The database checkpoint still forbids a paid replay."""
    if current_app.testing:
        yield
        return
    try:
        key = broker().lock("prospeo:" + space + ":" + name, timeout=ttl, blocking_timeout=1)
        if not key.acquire():
            raise ProviderError("busy", "Já há uma operação em andamento. Aguarde e tente novamente.", 409)
    except ProviderError:
        raise
    except Exception as exc:
        raise ProviderError("offline", "Redis indisponível. Tente novamente.", 503) from exc
    try:
        yield
    finally:
        try:
            key.release()
        except Exception:
            pass


def rate(space):
    if not current_app.testing:
        key = "prospeo:rate:" + space
        redis = broker()
        if redis.incr(key) == 1:
            redis.expire(key, 60)
        if int(redis.get(key) or 0) > 110:
            raise ProviderError("limit", "Muitas solicitações. Aguarde um minuto.", 429)


def charge(cfg, run, cost, action, count, info=None):
    """Reconcile only the provider-reported charge. Never charge a local cache hit."""
    cfg.account = dict(
        cfg.account,
        remaining=max(0, cfg.account.get("remaining", 0) - cost),
        used=(cfg.account.get("used") or 0) + cost,
    )
    cfg.state = "connected"
    run.spent += cost
    audit(cfg.workspace_id, run.user_id, action, count, cost, info, run.id)


def check_budget(cfg, amount, run=None):
    if not ready(cfg):
        raise ProviderError("disabled", "Integração inativa.", 403)
    if amount and (not cfg.account.get("remaining") or amount > cfg.account["remaining"]):
        raise ProviderError("balance", "Créditos insuficientes para o limite estimado.", 402)
    if run and (run.opts["revision"] != cfg.revision or run.spent + amount > run.opts["cap"]):
        raise ProviderError("cap", "Autorização expirada ou limite de créditos atingido.", 409)


def permission_for(operation, opts):
    result = {"read"}
    if operation in ("search", "auto", "enrich") or opts.get("reveal"):
        result.add("spend")
    if operation in ("import", "update") or opts.get("write"):
        result.add("import")
    if operation == "auto":
        result.add("schedule")
    return result
