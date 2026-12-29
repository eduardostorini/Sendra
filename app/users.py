from flask import current_app, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from .extensions import db
from .security import begin_session, revoke_session, store

DUMMY_HASH = generate_password_hash("unused")
from .modules.contacts.models import Workspace, utcnow
from .modules.contacts.validators import normalize_email


# Account directory spans workspaces, just like the workspace management page.
memberships = db.Table(
    "user_workspaces",
    db.Column("user_id", db.Integer, db.ForeignKey("account_users.id", ondelete="CASCADE"), primary_key=True),
    db.Column("workspace_id", db.String(36), db.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True),
)


class AccountUser(db.Model):
    __tablename__ = "account_users"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(320), nullable=False, unique=True)
    password_hash = db.Column(db.String(255))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    workspaces = db.relationship(Workspace, secondary=memberships, order_by=Workspace.name)


def user_directory():
    users = AccountUser.query.options(selectinload(AccountUser.workspaces)).order_by(
        db.func.lower(AccountUser.name), AccountUser.id
    ).all()
    edit = request.args.get("edit", type=int)
    editing = next((user for user in users if user.id == edit), None)
    if edit is not None and not editing:
        flash("User not found.", "error")
    return dict(users=users, editing=editing)


def registration_password(standalone):
    password = request.form.get("password", "")
    if not 12 <= len(password) <= 128:
        raise ValueError("Use de 12 a 128 caracteres na senha." if standalone else "Use 12 to 128 characters for your password.")
    if password != request.form.get("confirm_password"):
        raise ValueError("As senhas não coincidem." if standalone else "Passwords do not match.")
    return password


def login():
    if request.method == "POST":
        try:
            email = normalize_email(request.form.get("email"))
        except ValueError:
            email = None
        password = request.form.get("password", "")
        user = AccountUser.query.filter_by(email=email).first() if email else None
        epoch = store().get(f"sendra:epoch:{user.id}") or "0" if user else "0"
        if user:
            db.session.refresh(user, ["password_hash"])
        stored = user.password_hash if user else None
        valid = check_password_hash(stored or DUMMY_HASH, password[:129])
        if stored and valid and 8 <= len(password) <= 128 and user.workspaces:
            begin_session(user.id, epoch)
            session["workspace_id"] = user.workspaces[0].id
            return redirect(url_for("index"), code=303)
        return render_template("register.html", login=True, error="E-mail ou senha inválidos."), 401
    return render_template("register.html", login=True)


def logout():
    revoke_session()
    return redirect(url_for("login"), code=303)


def register():
    if request.method == "POST":
        code = request.form.get("keyword", "")
        stored = current_app.config["REGISTRATION_CODE_HASH"]
        if not stored or not 1 <= len(code) <= 128 or not check_password_hash(stored, code):
            return render_template("register.html", error="Código de acesso inválido."), 400
        return save_user()
    return render_template("register.html")


def save_user(user_id=None):
    standalone = request.endpoint == "register"
    user = db.get_or_404(AccountUser, user_id) if user_id is not None else None
    try:
        if user is None:
            password = registration_password(standalone)
        name = request.form.get("name", "").strip()
        if not name or len(name) > 120 or "\x00" in name:
            raise ValueError("Informe seu nome completo." if standalone else "Enter a full name up to 120 characters.")
        try:
            email = normalize_email(request.form.get("email"))
        except ValueError:
            if standalone:
                raise ValueError("Informe um e-mail válido.") from None
            raise
        keys = {"default"} if standalone else set(request.form.getlist("workspace_id"))
        if not keys or any(not value or len(value) > 36 or "\x00" in value for value in keys):
            raise ValueError("Select at least one workspace.")
        selected = Workspace.query.filter(Workspace.id.in_(keys)).all()
        if len(selected) != len(keys):
            raise ValueError("Workspace not found. Refresh the page and try again.")
        if user is None:
            user = AccountUser(password_hash=generate_password_hash(password))
            db.session.add(user)
        user.name = name
        user.email = email
        user.workspaces = selected
        db.session.commit()
        if standalone:
            flash("Cadastro concluído.", "registered")
            return redirect(url_for("register"), code=303)
        flash("User updated." if user_id is not None else "User added.", "success")
    except ValueError as error:
        if standalone:
            return render_template("register.html", error=str(error)), 400
        flash(str(error), "error")
    except IntegrityError:
        db.session.rollback()
        if standalone:
            flash("Cadastro concluído.", "registered")
            return redirect(url_for("register"), code=303)
        flash("This email is already registered. Edit the existing user to change workspaces.", "error")
    else:
        return redirect(url_for("settings", section="users"), code=303)
    return redirect(url_for("settings", section="users", edit=user_id), code=303)
