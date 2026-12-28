from celery import Celery, Task
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import MetaData
from flask import g, has_request_context
from sqlalchemy import event
from sqlalchemy.orm import with_loader_criteria
from flask_sqlalchemy.session import Session


metadata = MetaData(naming_convention={
    "ix": "ix_%(column_0_label)s", "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s", "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
})
db = SQLAlchemy(metadata=metadata)
migrate = Migrate()
csrf = CSRFProtect()
celery_app = Celery("sendra")


def workspace_key():
    return g.workspace_id if has_request_context() and "workspace_id" in g else "default"


@event.listens_for(Session, "do_orm_execute")
def scope_workspace_queries(state):
    # Workers use the workspace of the record they process, independent of browser sessions.
    if not has_request_context() or "workspace_id" not in g or state.is_column_load:
        return
    if not (state.is_select or state.is_update or state.is_delete):
        return
    key = workspace_key()
    state.statement = state.statement.options(*(
        with_loader_criteria(model, model.workspace_id == key, include_aliases=True, propagate_to_loaders=False)
        for model in g.workspace_models
    ))


def init_celery(app):
    class FlaskTask(Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                return self.run(*args, **kwargs)
    celery_app.Task = FlaskTask
    celery_app.config_from_object(app.config["CELERY"])
    celery_app.set_default()
    return celery_app

