from flask import Flask, flash, redirect, render_template, request, url_for
from .config import Config
from .extensions import db, migrate, csrf, init_celery


MODULES = [
    ("dashboard", "Dashboard", "layout-dashboard"), ("companies", "Companies", "building-2"),
    ("segments", "Segments", "layers"),
    ("stages", "Stages", "milestone"),
    ("website-monitor", "Website Monitor", "monitor"), ("reports", "Reports", "chart-column"),
    ("tags", "Tags", "tags"),
]


def create_app(config_object=Config):
    app = Flask(__name__)
    app.config.from_object(config_object)
    from .security import configure, authorize
    configure(app)
    db.init_app(app); migrate.init_app(app, db); csrf.init_app(app); init_celery(app)
    from .modules.contacts.routes import contacts_bp
    app.register_blueprint(contacts_bp)
    from .modules.contacts.validation_monitor import monitor_bp
    app.register_blueprint(monitor_bp)
    from .modules.companies.routes import companies_bp
    app.register_blueprint(companies_bp)
    from .modules.segments.routes import segments_bp
    app.register_blueprint(segments_bp)
    from .modules.contacts.role_emails import bp as role_emails_bp
    app.register_blueprint(role_emails_bp)
    from .modules.segments.tools import tools
    app.add_url_rule("/s/settings/tools", view_func=tools, methods=["GET", "POST"])
    from .modules.deals.routes import deals_bp
    app.register_blueprint(deals_bp)
    from .modules.emails.routes import emails_bp
    app.register_blueprint(emails_bp)
    from .mail_box import mail_box
    app.register_blueprint(mail_box)
    from .modules.emails.groups import groups_bp
    app.register_blueprint(groups_bp)
    app.register_blueprint(emails_bp, name="campaigns", url_prefix="/s/campaigns")
    from .modules.emails.metrics import events
    app.register_blueprint(events)
    from .modules.emails.tracking import tracking
    app.register_blueprint(tracking)
    from .modules.points.routes import points_bp
    app.register_blueprint(points_bp)
    from .modules.forms.routes import forms_bp
    app.register_blueprint(forms_bp)
    from .modules.forms.public import public_forms
    app.register_blueprint(public_forms)
    from .modules.website.routes import website_bp, collector
    app.register_blueprint(website_bp)
    app.register_blueprint(collector)
    from .modules.automations.routes import automations_bp
    from .modules.automations import tasks as automation_tasks  # noqa: F401
    app.register_blueprint(automations_bp)
    from .modules.drip.routes import drip_bp
    app.register_blueprint(drip_bp)
    from .modules.drip.calendars import bp as calendar_bp
    app.register_blueprint(calendar_bp)
    from .modules.deliverability.routes import bp as deliverability_bp
    app.register_blueprint(deliverability_bp)
    from .dashboard import dashboard
    app.add_url_rule("/s/dashboard", view_func=dashboard)
    from .send_status import status_bp
    app.register_blueprint(status_bp)
    from .saturation_views import saturation
    app.register_blueprint(saturation)
    from .prospecting import models as _legacy_models  # Keep migration 0029 tables in metadata.
    from .mapleads import bp as mapleads_bp
    app.register_blueprint(mapleads_bp)
    from .whatsapp import bp as whatsapp_bp
    app.register_blueprint(whatsapp_bp)
    from .email_tracking import email_tracking, tracking_preview
    app.add_url_rule("/s/email-tracking", view_func=email_tracking)
    app.add_url_rule("/s/email-tracking/<contact_id>/<int:draft_id>/preview", view_func=tracking_preview)
    from .utm import settings_page
    app.add_url_rule("/s/settings/utm-tracking", endpoint="utm_settings", view_func=settings_page, methods=["GET", "POST"])
    from .reports import reports
    app.add_url_rule("/s/reports", view_func=reports)
    from .notifications import notifications
    app.add_url_rule("/s/notifications", view_func=notifications)

    @app.get("/")
    def index(): return redirect(url_for("contacts.list_contacts"))

    @app.get("/health")
    def health(): return {"status": "ok", "service": "sendra"}

    @app.get("/s/<module>")
    def placeholder(module):
        item = next((x for x in MODULES if x[0] == module), None)
        if not item: return render_template("errors/404.html"), 404
        return render_template("placeholders/module.html", title=item[1], icon=item[2], active=module)

    from .settings import GROUPS, PAGES, browser_time, browser_timezone, campaign_timezones, details, page_url
    app.add_template_filter(browser_time)
    app.jinja_env.globals["browser_timezone"] = browser_timezone
    from .users import AccountUser, login, logout, register, save_user, user_directory
    app.add_url_rule("/login", view_func=login, methods=["GET", "POST"])
    app.add_url_rule("/logout", view_func=logout, methods=["POST"])
    app.add_url_rule("/register", view_func=register, methods=["GET", "POST"])
    from .modules.contacts.custom_fields import create_custom_field, field_directory
    app.add_url_rule("/s/settings/custom-fields", view_func=create_custom_field, methods=["POST"])
    app.add_url_rule("/s/settings/users", view_func=save_user, methods=["POST"])
    app.add_url_rule("/s/settings/users/<int:user_id>", view_func=save_user, methods=["POST"])
    from .modules.drip.models import DripSettings
    app.jinja_env.globals.update(settings_groups=GROUPS, settings_url=page_url)
    from .countries import country_flag
    app.add_template_filter(country_flag)

    from flask import g, session
    from .modules.contacts.models import Workspace
    workspace_models = tuple(mapper.class_ for mapper in db.Model.registry.mappers if "workspace_id" in mapper.columns)

    @app.before_request
    def load_workspace():
        if request.endpoint in ("static", "health", "login", "logout", "reset_password"):
            return
        if request.blueprint in ("public_forms", "website_collector", "campaign_events"):
            # The opaque publication token determines the workspace, not a browser session.
            g.workspace_models = workspace_models
            return
        if request.endpoint not in ("register", "points.receive_event", None):
            user_id = session.get("user_id")
            g.user = db.session.get(AccountUser, user_id) if user_id else None
            if g.user and not (app.testing and app.config.get("LOGIN_DISABLED")):
                failure = authorize(g.user)
                if failure is not None:
                    return failure
            if not g.user and not (app.testing and app.config.get("LOGIN_DISABLED")):
                session.clear()
                return redirect(url_for("login"), code=303)
        selected = "default" if request.endpoint in ("register", "points.receive_event", None) else session.get("workspace_id", "default")
        if selected != "default" and db.session.get(Workspace, selected) is None:
            session.pop("workspace_id", None)
            selected = "default"
        if selected == "default" and db.session.get(Workspace, "default") is None:
            db.session.add(Workspace(id="default", name="Acme Workspace"))
            db.session.commit()
        g.workspace_models = workspace_models
        g.workspace_id = selected

    @app.after_request
    def private_pages(response):
        if request.path.startswith("/s/") or request.endpoint in ("login", "register", "logout", "reset_password"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/s/settings/workspaces/switch")
    def switch_workspace():
        key = request.form.get("workspace_id", "")
        if g.get("user") and key not in {w.id for w in g.user.workspaces}:
            return "Forbidden", 403
        if not key or len(key) > 36 or db.session.get(Workspace, key) is None:
            flash("Workspace not found.", "error")
            return redirect(page_url("workspaces"), code=303)
        session["workspace_id"] = key
        section = request.form.get("section")
        if section in PAGES:
            return redirect(page_url(section), code=303)
        return redirect(url_for("contacts.list_contacts"), code=303)

    @app.get("/s/settings", strict_slashes=False)
    def settings_home():
        return redirect(page_url("platform-settings"))

    @app.post("/s/settings/background-jobs/ignored-domains")
    def save_ignored_domains():
        from .extensions import workspace_key
        from .modules.contacts.company_sync import DOMAIN_KEY, parse_domains
        from .modules.contacts.models import ContactPreference

        key = workspace_key()
        try:
            domains = parse_domains(request.form["domains"])
        except ValueError as error:
            flash(str(error), "error")
            return settings("background-jobs"), 400
        pref = ContactPreference.query.filter_by(workspace_id=key).with_for_update().first()
        if pref is None:
            pref = ContactPreference(workspace_id=key)
            db.session.add(pref)
        pref.preferences = {**(pref.preferences or {}), DOMAIN_KEY: sorted(domains)}
        db.session.commit()
        flash(f"Saved {len(domains):,} ignored domains for the next company sync.", "success")
        return redirect(page_url("background-jobs"), code=303)

    @app.get("/s/settings/background-jobs/company-sync")
    def company_sync_progress():
        from .settings import company_sync_status
        return render_template("settings/company_sync.html", sync=company_sync_status())

    @app.get("/s/settings/<section>", strict_slashes=False)
    def settings(section):
        if section == "sending-domains":
            return redirect(url_for("deliverability.view", page="domains"), code=303)
        if section not in PAGES:
            return render_template("errors/404.html"), 404
        if section in ("email-validation", "saturation"):
            return redirect(page_url(section))
        group, title, icon = PAGES[section]
        heading, rows = details(section)
        extra = {}
        if section == "background-jobs":
            from .modules.contacts.company_sync import workspace_domains
            from .extensions import workspace_key
            from .settings import company_sync_status
            extra["sync"] = company_sync_status()
            extra["ignored_domains"] = sorted(workspace_domains(workspace_key()))
        if section == "users":
            extra.update(user_directory())
        if section == "custom-fields":
            extra["custom_fields"], extra["field_counts"] = field_directory()
        if section == "localization":
            extra.update(timezones=campaign_timezones(), selected_timezone=DripSettings.timezone_name(),
                         browser_override=request.cookies.get("sendra_timezone"))
        if section in ("workspaces", "platform-settings"):
            from .settings import workspace_totals
            extra["workspace_totals"] = workspace_totals()
        if section == "blacklist":
            from sqlalchemy import func
            from .modules.contacts.models import GlobalSuppression
            extra["blacklist_counts"] = dict(db.session.query(
                GlobalSuppression.kind, func.count()
            ).group_by(GlobalSuppression.kind).all())
            extra["suppressions"] = GlobalSuppression.query.order_by(
                GlobalSuppression.created_at.desc(), GlobalSuppression.id.desc()
            ).paginate(page=max(1, request.args.get("page", 1, type=int)), per_page=100, error_out=False)
        return render_template("settings/page.html", title=title, active="settings", section=section,
                               group=group, icon=icon, heading=heading, rows=rows, **extra)

    @app.post("/s/settings/localization")
    def save_localization():
        if "browser_timezone" in request.form:
            zone = request.form["browser_timezone"]
            response = redirect(page_url("localization"), code=303)
            if zone == "auto":
                response.delete_cookie("sendra_timezone")
            elif zone in campaign_timezones():
                response.set_cookie("sendra_timezone", zone, max_age=31536000, httponly=True,
                                    secure=request.is_secure, samesite="Lax")
            else:
                flash("Choose a valid time zone.", "error")
                return response
            flash("Browser time zone saved.", "success")
            return response
        zone = request.form.get("timezone")
        if zone not in campaign_timezones():
            flash("Choose a valid time zone.", "error")
        else:
            db.session.merge(DripSettings(id=1, timezone=zone))
            db.session.commit()
            flash("Drip campaign time zone saved.", "success")
        return redirect(page_url("localization"), code=303)

    @app.post("/s/settings/workspaces")
    def save_workspace():
        from sqlalchemy.exc import SQLAlchemyError
        from .modules.contacts.models import Workspace
        name = request.form.get("name", "").strip()
        workspace_id = request.form.get("workspace_id", "").strip()
        destination = "platform-settings" if request.form.get("section") == "platform-settings" else "workspaces"
        inline = request.accept_mimetypes.best == "application/json"

        def fail(message, status):
            if inline:
                return {"error": message}, status
            flash(message, "error")
            return redirect(page_url(destination), code=303)

        if not name or len(name) > 120 or "\x00" in name:
            return fail("Enter a workspace name up to 120 characters.", 400)
        try:
            if workspace_id:
                workspace = db.session.get(Workspace, workspace_id)
                if workspace is None:
                    return fail("Workspace not found.", 404)
                workspace.name = name
            else:
                workspace = Workspace(name=name)
                db.session.add(workspace)
                if g.get("user"):
                    g.user.workspaces.append(workspace)
            db.session.flush()
            key = workspace.id
            created = workspace.created_at.strftime("%d/%m/%Y")
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("Workspace save failed")
            return fail("Could not save the workspace. Please try again.", 503)
        message = "Workspace name updated." if workspace_id else "Workspace created."
        if inline:
            return {"id": key, "name": name, "created": created, "message": message}, 200 if workspace_id else 201
        flash(message, "success")
        return redirect(page_url(destination), code=303)

    from .modules.contacts.blacklist import import_blacklist
    app.add_url_rule("/s/settings/blacklist/import", view_func=import_blacklist, methods=["POST"])

    from .modules.emails.accounts import accounts
    app.register_blueprint(accounts)

    @app.post("/s/settings/email-accounts/<int:key>/default")
    def default_email_account(key):
        from .modules.drip.models import SendingAccount
        accounts = SendingAccount.query.order_by(SendingAccount.id).with_for_update().all()
        target = next((account for account in accounts if account.id == key), None)
        if target is None:
            return render_template("errors/404.html"), 404
        if not target.is_default:
            for account in accounts:
                account.is_default = False
            db.session.flush()
            target.is_default = True
            db.session.commit()
        flash("Default sending account updated.", "success")
        return redirect(page_url("email-accounts"))

    @app.post("/s/settings/blacklist")
    def save_blacklist():
        from sqlalchemy.exc import IntegrityError
        from .modules.contacts.models import GlobalSuppression
        raw = request.form.get("value", "")
        try:
            kind, value = GlobalSuppression.normalize(raw)
            db.session.add(GlobalSuppression(kind=kind, value=value, reason="Manual blacklist"))
            db.session.flush()
            GlobalSuppression.sync_contacts()
            db.session.commit()
            flash("Address added to the global blacklist.", "success")
        except ValueError as error:
            flash(str(error), "error")
        except IntegrityError:
            db.session.rollback(); flash("This address is already blacklisted.", "error")
        return redirect(page_url("blacklist"))

    @app.post("/s/settings/blacklist/<int:item_id>/delete")
    def delete_blacklist(item_id):
        from .modules.contacts.models import GlobalSuppression
        item = db.get_or_404(GlobalSuppression, item_id)
        db.session.delete(item)
        db.session.flush()
        GlobalSuppression.sync_contacts(removed=True)
        db.session.commit()
        flash("Address removed from the global blacklist.", "success")
        return redirect(page_url("blacklist"))

    @app.context_processor
    def globals_():
        workspaces = []
        if g.get("admin") or (app.testing and app.config.get("LOGIN_DISABLED")):
            workspaces = Workspace.query.order_by(Workspace.created_at, Workspace.name).all()
        elif g.get("user"):
            workspaces = g.user.workspaces
        workspace = next((row for row in workspaces if row.id == g.get("workspace_id", "default")), None)
        return {"nav_modules": MODULES, "current_workspace": workspace, "workspaces": workspaces}
    return app
