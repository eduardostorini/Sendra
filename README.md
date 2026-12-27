# Sendra

Sendra is an open-source, self-hosted marketing intelligence and contact management platform. This first release establishes the product foundation and ships a functional Contacts workspace with a premium, responsive interface.

## Included

- Flask application factory and modular blueprint architecture
- PostgreSQL 17, Redis, Celery and optional Flower
- Contact CRUD, soft delete and restore, favorites, search, filters, sorting and server pagination
- Real database-backed metrics and contact activity timeline
- CSV/TSV/JSON import with email normalization and SHA-256 duplicate-file protection
- CSV/TSV/JSON streaming-friendly export with CSV-injection protection
- Bulk favorite, unsubscribe and trash operations
- Responsive sidebar, settings navigation, light/dark themes and future-module placeholders
- CSRF protection, input validation, unique workspace/email constraint and UTC timestamps

## Quick start

1. Copy `.env.example` to `.env` and replace the secrets.
2. Start the stack:

```bash
docker compose up -d --build
```

3. Open <http://localhost:17483>.

PostgreSQL and Redis are internal-only. Flower is opt-in and bound to localhost:

```bash
docker compose --profile dev up -d flower
```

Flower is available at <http://localhost:17486>.

## Local development

```bash
python -m venv .venv
pip install -r requirements.txt
flask --app wsgi:app db upgrade
flask --app wsgi:app run --port 17483 --debug
```

The default local configuration uses SQLite for convenience. Docker uses PostgreSQL.

## Tests

```bash
pytest -q
```

## Segments

Open `/s/segments` and choose **New segment**. Give the segment a unique name.

- **Manual list** starts empty. Add an existing contact by email or select the list in the contact import wizard. Both new contacts and active contacts matching a normalized email are linked. Reusing a completed file requires an explicit manual destination. Membership is unique per contact and list. Removing a membership keeps the contact.
- **Dynamic segment** accepts up to 20 rules. Choose **Match all** for AND or **Match any** for OR. For example, combine Country equals Brazil, Points greater than 50 and Segment Membership in a manual list. Use manual lists for membership conditions to avoid circular dependencies.
- The Celery worker computes membership in SQL. Imports, contact changes and changes to a manual list queue refreshes. **Rebuild** requests an immediate refresh. Check the worker with `docker compose logs --tail 50 worker`. The previous list stays available while a new version builds. A failed job can be retried from the segment page.

### Filter data

The editor uses contact fields, tags, list memberships and the same company grouping as Companies. Additional columns such as `points`, `annual_revenue`, `employee_count`, `company_country` and `utm_source` can be mapped during import. They are stored for new contacts. Use ISO dates (`YYYY-MM-DD`), plain numbers and yes/no or true/false for flags. Duplicate contacts retain their stored field values.

Behavior rules read existing contact activities. For example, page visits use `page_visited` with URL, referrer, source, source ID and title in event metadata. Email and asset events use the email and asset identifiers. See `app/modules/segments/filters.py` for the event keys. Additional tracking producers must supply events and request a refresh using `contacts_changed()` after committing their changes. A zero count represents zero recorded events.

## Architecture

Contacts, Companies and Segments live in `app/modules`. Shared layouts, navigation and visual components live in `app/templates` and `app/static`.

## License

This project is prepared for open-source distribution. Add the license that matches your organization before publishing.
