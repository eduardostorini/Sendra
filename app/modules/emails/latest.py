from datetime import datetime, timezone

from sqlalchemy import func

from app.extensions import db
from app.settings import browser_time
from .models import CampaignDelivery as Delivery, EmailDraft


def latest_campaign(drafts):
    last = func.max(func.coalesce(Delivery.finished_at, Delivery.started_at, Delivery.queued_at, EmailDraft.created_at))
    campaign = (drafts.with_entities(EmailDraft.id, EmailDraft.internal_name, EmailDraft.created_at)
                .join(Delivery, Delivery.campaign_id == EmailDraft.id)
                .filter(Delivery.status == "Sent")
                .group_by(EmailDraft.id, EmailDraft.internal_name, EmailDraft.created_at)
                .order_by(last.desc(), EmailDraft.id.desc()).first())
    if not campaign:
        return None
    count = func.count()
    sent, bounced, opens, clicks, tracked_opens, tracked_clicks = db.session.query(
        count, count.filter(Delivery.bounced.is_(True)), count.filter(Delivery.opened.is_(True)),
        count.filter(Delivery.clicked.is_(True)), func.count(Delivery.opened), func.count(Delivery.clicked)
    ).filter(Delivery.campaign_id == campaign.id, Delivery.status == "Sent").one()
    values = [sent, sent - bounced, opens if tracked_opens else None, clicks if tracked_clicks else None]
    bars = []
    for i, label in enumerate(("Sent", "Delivered*", "Opened", "Clicked")):
        value = values[i]
        base = values[i-1] if i else None
        bars.append(dict(label=label, value=value, height=100*(value or 0)/max(sent, 1),
                         ratio=f"{value/base:.0%}" if base and value is not None else "—"))
    return dict(campaign=campaign, bars=bars, created=browser_time(campaign.created_at),
                updated=browser_time(datetime.now(timezone.utc)), sent=sent,
                tracked_opens=tracked_opens, tracked_clicks=tracked_clicks)
