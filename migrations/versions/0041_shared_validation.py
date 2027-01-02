"""Share final email results across workspaces."""
from alembic import op

revision = "0041"
down_revision = "0040"


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
    CREATE TABLE email_results(address text PRIMARY KEY, status text NOT NULL CHECK(status IN ('Valid','Bounced')));
    CREATE INDEX ix_contacts_shared_address ON contacts(lower(trim(email)));
    LOCK TABLE contacts IN SHARE ROW EXCLUSIVE MODE;
    INSERT INTO email_results
    SELECT lower(trim(email)), CASE WHEN bool_or(lower(email_status)='bounced') THEN 'Bounced' ELSE 'Valid' END
    FROM contacts WHERE lower(email_status) IN ('valid','bounced') AND trim(email)<>''
    GROUP BY 1;
    INSERT INTO email_results
    SELECT lower(trim(value)), 'Bounced' FROM global_suppressions
    WHERE kind='email' AND reason IN ('Email validation bounce','Contact marked as bounced','Email bounced')
    ON CONFLICT(address) DO UPDATE SET status='Bounced';
    UPDATE contacts c SET email_status=r.status FROM email_results r
    WHERE lower(trim(c.email))=r.address AND c.email_status<>r.status;

    CREATE FUNCTION inherit_email_result() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE addr text := lower(trim(NEW.email)); known text;
    BEGIN
      IF addr IS NULL OR addr='' THEN RETURN NEW; END IF;
      IF TG_OP='UPDATE' AND lower(trim(OLD.email)) IS DISTINCT FROM addr
         AND OLD.email_status=NEW.email_status THEN NEW.email_status:='Unverified'; END IF;
      SELECT status INTO known FROM email_results WHERE address=addr;
      IF lower(NEW.email_status)='bounced' OR known='Bounced' THEN NEW.email_status:='Bounced';
      ELSIF known='Valid' OR lower(NEW.email_status)='valid' THEN NEW.email_status:='Valid';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER inherit_email_result BEFORE INSERT OR UPDATE OF email,email_status ON contacts
    FOR EACH ROW EXECUTE FUNCTION inherit_email_result();

    CREATE FUNCTION share_email_result() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE addr text := lower(trim(NEW.email)); final_status text;
    BEGIN
      IF addr IS NULL OR addr='' OR NEW.email_status NOT IN ('Valid','Bounced') THEN RETURN NULL; END IF;
      IF EXISTS(SELECT 1 FROM email_results WHERE address=addr AND status=NEW.email_status) THEN RETURN NULL; END IF;
      INSERT INTO email_results VALUES(addr,NEW.email_status)
      ON CONFLICT(address) DO UPDATE SET status='Bounced'
      WHERE excluded.status='Bounced' AND email_results.status='Valid';
      SELECT status INTO final_status FROM email_results WHERE address=addr;
      UPDATE contacts SET email_status=final_status WHERE lower(trim(email))=addr AND email_status<>final_status;
      RETURN NULL;
    END $$;
    CREATE TRIGGER share_email_result AFTER INSERT OR UPDATE OF email,email_status ON contacts
    FOR EACH ROW EXECUTE FUNCTION share_email_result();
    """)


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
        DROP TRIGGER share_email_result ON contacts;
        DROP TRIGGER inherit_email_result ON contacts;
        DROP FUNCTION share_email_result();
        DROP FUNCTION inherit_email_result();
        DROP INDEX ix_contacts_shared_address;
        DROP TABLE email_results;
        """)
