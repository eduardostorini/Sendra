"""Bootstrap only an empty schema. Existing installations always use Alembic."""
from sqlalchemy import inspect, text
from alembic.config import Config
from alembic.script import ScriptDirectory
from .extensions import db


def prepare():
    from wsgi import app
    from .modules.contacts.models import Workspace
    from .modules.drip.models import DripSettings
    with app.app_context(), db.engine.begin() as conn:
        if conn.dialect.name=="postgresql":
            conn.execute(text("select pg_advisory_xact_lock(87413271)"))
        tables=set(inspect(conn).get_table_names())
        if tables - {"alembic_version"}:
            return
        if "alembic_version" in tables and conn.scalar(text("select version_num from alembic_version")):
            return
        db.metadata.create_all(conn)
        conn.execute(Workspace.__table__.insert().values(id="default",name="Acme Workspace"))
        conn.execute(DripSettings.__table__.insert().values(id=1,timezone="America/Sao_Paulo"))
        config=Config()
        config.set_main_option("script_location","migrations")
        head=ScriptDirectory.from_config(config).get_current_head()
        conn.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num varchar(32) primary key)"))
        conn.execute(text("INSERT INTO alembic_version VALUES (:rev)"),{"rev":head})


if __name__=="__main__":
    prepare()
