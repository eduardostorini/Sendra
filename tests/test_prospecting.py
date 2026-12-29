"""Regression coverage for the retired integration."""
from app import create_app


def test_retired_integration():
    app = create_app()
    routes = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/s/mapleads" in routes
    assert not any("/s/prospecting" in route or "prospeo" in route for route in routes)
    celery = app.config["CELERY"]
    assert not any("prospecting" in key for key in celery["task_routes"])
    assert not any("prospecting" in item["task"] for item in celery["beat_schedule"].values())
