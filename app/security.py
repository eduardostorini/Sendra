"""Server-side revocation and request policy for the Sendra console."""
import hashlib
import json
import secrets
import time
from datetime import datetime, timezone

import click
from flask import render_template, abort, current_app, g, redirect, request, session, url_for
from redis import Redis, RedisError


def store():
    app = current_app
    if "security_store" not in app.extensions:
        if app.testing:
            from fakeredis import FakeRedis
            client = FakeRedis(decode_responses=True)
        else:
            client = Redis.from_url(app.config["REDIS_URL"], decode_responses=True,
                                    socket_timeout=2, socket_connect_timeout=2)
        app.extensions["security_store"] = client
    return app.extensions["security_store"]


def session_key():
    return f"sendra:session:{session['user_id']}:{session['sid']}"


def revoke_session():
    if session.get("sid") and session.get("user_id"):
        store().delete(session_key())
    session.clear()


def begin_session(uid, epoch):
    revoke_session()
    session.update(user_id=uid, sid=secrets.token_urlsafe(32), issued=int(time.time()))
    store().set(session_key(), epoch,
                ex=current_app.config["SESSION_IDLE"])


def authorize(user):
    cfg = current_app.config
    age = time.time() - session.get("issued", 0)
    if (not session.get("sid") or not 0 <= age < cfg["SESSION_ABSOLUTE"]
            or session.get("workspace_id") not in {w.id for w in user.workspaces}
            or store().getex(session_key(), ex=cfg["SESSION_IDLE"]) !=
            (store().get(f"sendra:epoch:{user.id}") or "0")):
        revoke_session()
        return redirect(url_for("login"), code=303)
    g.admin = str(user.id) in cfg["ADMIN_IDS"].split(",")
    if any(action in request.endpoint for action in ("export", "import", "upload", "test_send")):
        blocked = limit(request.endpoint, str(user.id), cfg["TRANSFER_LIMIT"])
        if blocked:
            return blocked
    if (request.url_rule.rule.startswith("/s/settings")
            and request.endpoint != "switch_workspace"):
        if not g.admin:
            abort(403)
        if request.method == "POST" and age > 900:
            revoke_session()
            return redirect(url_for("login"), code=303)


def limit(label, value, maximum):
    now = int(time.time())
    digest = hashlib.sha256(value.encode()).hexdigest()
    key = f"sendra:limit:{label}:{now // 300}:{digest}"
    count, _ = store().pipeline().incr(key).expire(key, 301).execute()
    if count > maximum:
        return {"error": "Too many requests"}, 429, {"Retry-After": str(300 - now % 300)}


def configure(app):
    cfg = app.config
    app.logger.setLevel("INFO")
    if cfg["PRODUCTION"]:
        if (len(cfg.get("SECRET_KEY") or "") < 32 or cfg["DEBUG"] or cfg.get("LOGIN_DISABLED")
                or not cfg.get("WTF_CSRF_ENABLED", True) or not cfg["ADMIN_IDS"]
                or not all(x.isdecimal() for x in cfg["ADMIN_IDS"].split(","))
                or not cfg["SQLALCHEMY_DATABASE_URI"].startswith(("postgresql:", "postgresql+psycopg:"))):
            raise RuntimeError("Invalid Sendra production configuration")
        cfg.update(SESSION_COOKIE_SECURE=True, WTF_CSRF_TIME_LIMIT=3600)
    if min(cfg[k] for k in ("AUTH_LIMIT", "TRANSFER_LIMIT", "SESSION_IDLE", "SESSION_ABSOLUTE")) < 1:
        raise RuntimeError("Invalid security limits")

    @app.cli.command("revoke-sessions")
    @click.argument("uid", type=int)
    def revoke_all(uid):
        store().incr(f"sendra:epoch:{uid}")

    @app.cli.command("issue-reset")
    @click.argument("uid", type=int)
    def issue_reset(uid):
        from .users import AccountUser
        from .extensions import db
        if not db.session.get(AccountUser, uid):
            raise click.ClickException("Unknown user")
        token = secrets.token_urlsafe(32)
        store().set("sendra:reset:" + hashlib.sha256(token.encode()).hexdigest(), f"{uid}:{store().get(f'sendra:epoch:{uid}') or '0'}", ex=900)
        click.echo(token)

    @app.route("/reset-password", methods=["GET", "POST"])
    def reset_password():
        from .users import AccountUser, registration_password, generate_password_hash
        from .extensions import db
        if request.method == "GET":
            return render_template("register.html", reset=True)
        try:
            password = registration_password(True)
        except ValueError as exc:
            return render_template("register.html", reset=True, error=str(exc)), 400
        digest = hashlib.sha256(request.form.get("keyword", "").encode()).hexdigest()
        record = store().getdel("sendra:reset:" + digest)
        if record:
            uid, epoch = record.split(":")
            user = db.session.get(AccountUser, int(uid), with_for_update=True)
            if user and (store().get("sendra:epoch:" + uid) or "0") == epoch:
                user.password_hash = generate_password_hash(password)
                store().incr("sendra:epoch:" + uid)
                db.session.commit()
                revoke_session()
                return redirect(url_for("login"), code=303)
        return render_template("register.html", reset=True, error="Código inválido ou expirado."), 400

    @app.before_request
    def security_checks():
        g.request_id = secrets.token_hex(16)
        if app.testing and cfg.get("LOGIN_DISABLED"):
            return
        if request.method == "POST" and request.endpoint in ("login", "register", "reset_password"):
            request.max_content_length = 16384
            maximum = cfg["AUTH_LIMIT"]
            blocked = limit(request.endpoint, request.remote_addr or "", maximum * 5)
            if blocked or request.endpoint == "reset_password":
                return blocked
            email = request.form.get("email", "")[:320].strip().lower()
            return limit(request.endpoint + ":email", email, maximum)

    @app.errorhandler(500)
    def internal_error(error):
        return {"error": "Internal server error", "request_id": g.get("request_id")}, 500

    @app.errorhandler(RedisError)
    def unavailable(error):
        return {"error": "Service temporarily unavailable"}, 503

    @app.after_request
    def security_headers(response):
        headers = response.headers
        headers["X-Request-ID"] = g.get("request_id", "")
        headers["X-Content-Type-Options"] = "nosniff"
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if cfg["PRODUCTION"]:
            headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.path.startswith("/s/") or request.endpoint in ("login", "register", "logout", "reset_password"):
            headers.setdefault("Permissions-Policy", "camera=(), geolocation=()")
            headers.setdefault("X-Frame-Options", "SAMEORIGIN")
            headers.setdefault("Content-Security-Policy", "base-uri 'self'; object-src 'none'; frame-ancestors 'self'")
            if request.method != "GET" or response.status_code >= 400 or "export" in (request.endpoint or ""):
                app.logger.info(json.dumps(dict(utc=datetime.now(timezone.utc).isoformat(),
                    request_id=headers["X-Request-ID"], action=request.endpoint, status=response.status_code,
                    user=session.get("user_id"), workspace=g.get("workspace_id"))))
        return response
