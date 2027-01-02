"""Account-wide, read-only list. Each Sendra installation shares one suppression list."""
from flask import request
from sqlalchemy import text

from .extensions import db


def directory():
    q = request.args.get("q", "").strip()[:320]
    page = min(1000000, max(1, request.args.get("page", 1, type=int)))
    # Explicit events take precedence over contact status, which has no bounce timestamp.
    result = db.session.execute(text("""
        WITH events(email, stamp, source, workspace, priority) AS (
            SELECT lower(trim(value)), created_at, reason, NULL, 1
            FROM global_suppressions
            WHERE kind='email' AND reason IN ('Email validation bounce','Bounce import','Bounce','Hard bounce','Soft bounce')
            UNION ALL
            SELECT lower(trim(c.email)), NULL, 'Contact status', w.name, 0
            FROM contacts c LEFT JOIN workspaces w ON w.id=c.workspace_id
            WHERE c.email_status='Bounced' AND c.deleted_at IS NULL
            UNION ALL
            SELECT lower(trim(d.address)), d.scheduled_at, 'Campaign', NULL, 2
            FROM campaign_deliveries d WHERE d.bounced IS TRUE
            UNION ALL
            SELECT lower(trim(coalesce(d.address,e.address))), o.created,
                   CASE WHEN o.state='hard' THEN 'Hard bounce' ELSE 'Soft bounce' END,
                   w.name, 3
            FROM delivery_outcomes o
            LEFT JOIN campaign_deliveries d ON d.token=o.token
            LEFT JOIN drip_messages m ON m.token=o.token
            LEFT JOIN drip_enrollments e ON e.sequence_id=m.sequence_id AND e.contact_id=m.contact_id
            LEFT JOIN workspaces w ON w.id=o.workspace_id
            WHERE o.state IN ('hard','soft')
        ), ranked AS (
            SELECT *, row_number() OVER (
                PARTITION BY email ORDER BY stamp DESC NULLS LAST, priority DESC, workspace
            ) AS pos,
            min(workspace) OVER (PARTITION BY email) AS first_space,
            max(workspace) OVER (PARTITION BY email) AS last_space
            FROM events WHERE email <> '' AND email LIKE :pattern ESCAPE '!'
        )
        SELECT *, count(*) OVER () AS total FROM ranked WHERE pos=1
        ORDER BY stamp DESC NULLS LAST, email LIMIT 50 OFFSET :start
    """), dict(pattern="%" + q.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%",
               start=(page-1)*50)).mappings().all()
    return dict(entries=result, total=result[0].total if result else 0, q=q, page=page)
