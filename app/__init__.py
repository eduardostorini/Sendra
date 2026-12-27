from flask import Flask, redirect, render_template, url_for
from .config import Config
from .extensions import db, migrate, csrf, init_celery


MODULES = [
    ("dashboard", "Dashboard", "layout-dashboard"), ("companies", "Companies", "building-2"),
    ("segments", "Segments", "layers"), ("forms", "Forms", "clipboard-list"),
    ("campaigns", "Campaigns", "megaphone"),
    ("drip-campaign", "Drip Campaign", "workflow"),
    ("stages", "Stages", "milestone"),
    ("reports", "Reports", "chart-column"),
    ("tags", "Tags", "tags"),
]


def create_app(config_object=Config):
    app = Flask(__name__)
    app.config.from_object(config_object)
    db.init_app(app); migrate.init_app(app, db); csrf.init_app(app); init_celery(app)
    from .modules.contacts.routes import contacts_bp
    app.register_blueprint(contacts_bp)
    from .modules.contacts.validation_monitor import monitor_bp
    app.register_blueprint(monitor_bp)
    from .modules.companies.routes import companies_bp
    app.register_blueprint(companies_bp)
    from .modules.segments.routes import segments_bp
    app.register_blueprint(segments_bp)
    from .modules.deals.routes import deals_bp
    app.register_blueprint(deals_bp)
    from .modules.emails.routes import emails_bp
    app.register_blueprint(emails_bp)
    from .modules.points.routes import points_bp
    app.register_blueprint(points_bp)

    @app.get("/")
    def index(): return redirect(url_for("contacts.list_contacts"))

    @app.get("/health")
    def health(): return {"status": "ok", "service": "sendra"}

    @app.get("/s/<module>")
    def placeholder(module):
        item = next((x for x in MODULES if x[0] == module), None)
        if not item: return render_template("errors/404.html"), 404
        return render_template("placeholders/module.html", title=item[1], icon=item[2], active=module)

    @app.get("/s/settings/<path:section>")
    def settings(section):
        title = section.replace("-", " ").title()
        return render_template("placeholders/settings.html", title=title, active="settings")

    @app.context_processor
    def globals_(): return {"nav_modules": MODULES}
    return app

