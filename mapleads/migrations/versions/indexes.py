from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    op.execute("""
    CREATE INDEX businesses_updated ON businesses(updated);
    CREATE INDEX searches_status ON searches(status);
    CREATE INDEX businesses_score ON businesses(((d->>'score')::int));
    CREATE INDEX businesses_name ON businesses((d->>'title'));
    CREATE INDEX businesses_email ON businesses((d->>'email')) WHERE d->>'email'<>'';
    CREATE INDEX business_tags_reverse ON business_tags(tag,bid);
    CREATE INDEX search_jobs_search ON search_jobs(sid,id);
    CREATE EXTENSION IF NOT EXISTS pg_trgm;
    CREATE INDEX businesses_lookup ON businesses USING gin ((coalesce(d->>'title','') || ' ' ||
        coalesce(d->>'email','') || ' ' || coalesce(d->>'address','') || ' ' ||
        coalesce(d->>'phone','') || ' ' || coalesce(d->>'category','') || ' ' ||
        coalesce(d->>'tags','') || ' ' || coalesce(d->>'website','')) gin_trgm_ops);
    CREATE FUNCTION sync_business_annotations() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF (NEW.d->>'tags') IS DISTINCT FROM (OLD.d->>'tags') THEN
            DELETE FROM business_tags WHERE bid=NEW.id;
            INSERT INTO tags(name) SELECT DISTINCT left(trim(t),120)
            FROM unnest(string_to_array(NEW.d->>'tags',',')) t WHERE trim(t)<>'' ON CONFLICT DO NOTHING;
            INSERT INTO business_tags(bid,tag) SELECT NEW.id,id FROM tags WHERE name IN
            (SELECT left(trim(t),120) FROM unnest(string_to_array(NEW.d->>'tags',',')) t)
            ON CONFLICT DO NOTHING;
        END IF;
        IF (NEW.d->>'notes') IS DISTINCT FROM (OLD.d->>'notes') THEN
            DELETE FROM business_observations WHERE bid=NEW.id;
            IF coalesce(NEW.d->>'notes','')<>'' THEN
                INSERT INTO business_observations(bid,value) VALUES(NEW.id,left(NEW.d->>'notes',500));
            END IF;
        END IF;
        RETURN NEW;
    END$$;
    CREATE TRIGGER update_annotations AFTER UPDATE OF d ON businesses
    FOR EACH ROW EXECUTE FUNCTION sync_business_annotations();
    """)
