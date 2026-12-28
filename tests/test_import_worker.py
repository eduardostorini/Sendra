from app.config import Config


def test_import_task_is_pinned_to_dedicated_queue():
    route = Config.CELERY["task_routes"]["app.modules.contacts.tasks.process_import"]

    assert route == {"queue": "imports"}
