from alembic import op

revision = "001"
down_revision = None


def upgrade():
    op.execute("""
    CREATE EXTENSION IF NOT EXISTS postgis;
    CREATE TABLE searches(id serial primary key,name text not null,config jsonb not null,
      status text default 'Na fila',info jsonb default '{}',created timestamptz default now(), finished timestamptz);
    CREATE TABLE businesses(id bigserial primary key,identity text unique not null,d jsonb not null,
      point geometry(Point,4326),updated timestamptz default now());
    CREATE INDEX geo ON businesses USING gist(point);
    CREATE INDEX fields ON businesses USING gin(d);
    CREATE TABLE lists(id serial primary key,name text unique not null,filters jsonb);
    CREATE TABLE exports(id serial primary key,fmt text,status text default 'Na fila',created timestamptz default now());
    CREATE TABLE settings(id int primary key,d jsonb);
    CREATE TABLE tags(id serial primary key,name text unique);
    CREATE TABLE business_tags(bid bigint references businesses on delete cascade,tag int references tags on delete cascade,primary key(bid,tag));
    """)
    for table, key, ref in [
        ("search_results", "sid", "searches"),
        ("list_businesses", "lid", "lists"),
    ]:
        op.execute(
            f"CREATE TABLE {table}({key} int references {ref} on delete cascade,bid bigint references businesses on delete cascade,primary key({key},bid)); CREATE INDEX ON {table}(bid)"
        )
    for t in "keywords locations jobs".split():
        op.execute(
            f"CREATE TABLE search_{t}(id serial primary key,sid int references searches on delete cascade,value text,unique(sid,value))"
        )
    for t in "emails phones socials technologies observations".split():
        op.execute(
            f"CREATE TABLE business_{t}(bid bigint references businesses on delete cascade,value text,primary key(bid,value))"
        )
    for t in "users saved_filters scoring_rules activity_logs".split():
        op.execute(
            f"CREATE TABLE {t}(id serial primary key,d jsonb,created timestamptz default now())"
        )
