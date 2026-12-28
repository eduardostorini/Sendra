from flask import flash, redirect, request, url_for
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from .extensions import db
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


def save_user(user_id=None):
    user = db.get_or_404(AccountUser, user_id) if user_id is not None else None
    try:
        name = request.form.get("name", "").strip()
        if not name or len(name) > 120 or "\x00" in name:
            raise ValueError("Enter a full name up to 120 characters.")
        email = normalize_email(request.form.get("email"))
        keys = set(request.form.getlist("workspace_id"))
        if not keys or any(not value or len(value) > 36 or "\x00" in value for value in keys):
            raise ValueError("Select at least one workspace.")
        selected = Workspace.query.filter(Workspace.id.in_(keys)).all()
        if len(selected) != len(keys):
            raise ValueError("Workspace not found. Refresh the page and try again.")
        if user is None:
            user = AccountUser()
            db.session.add(user)
        user.name = name
        user.email = email
        user.workspaces = selected
        db.session.commit()
        flash("User updated." if user_id is not None else "User added.", "success")
    except ValueError as error:
        flash(str(error), "error")
    except IntegrityError:
        db.session.rollback()
        flash("This email is already registered. Edit the existing user to change workspaces.", "error")
    else:
        return redirect(url_for("settings", section="users"), code=303)
    return redirect(url_for("settings", section="users", edit=user_id), code=303)
