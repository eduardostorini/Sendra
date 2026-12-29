from app.config import Config


def test_import_task_is_pinned_to_dedicated_queue():
    route = Config.CELERY["task_routes"]["app.modules.contacts.tasks.process_import"]

    assert route == {"queue": "imports"}


def test_import_email_matches_regular_validation():
    import pytest
    from app.modules.contacts.imports import import_email
    from app.modules.contacts.validators import normalize_email

    for address in (" Ana.SILVA+123@example.org ", "a_b-c@example.org", "ação@café.com",
                    "a+tag@xn--caf-dma.com", "two..dots@example.org", "x@a.invalid",
                    "a@bad-.com", "mail@localhost", "a@a..com", "no-at-sign", "a"*65+"@example.org"):
        try:
            normalized = normalize_email(address)
        except ValueError:
            with pytest.raises(ValueError):
                import_email(address)
        else:
            assert import_email(address) == normalized
