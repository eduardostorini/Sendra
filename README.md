<p align="center">
  <img src="docs/images/sendra.png" width="230" alt="Sendra">
</p>

<h1 align="center">Turn website visits into sales conversations</h1>

<p align="center">
  A self-hosted CRM for teams that run their own email marketing.<br>
  Capture leads, automate follow-ups and manage deals on your own infrastructure.
</p>

<p align="center">
  <a href="#install-with-docker"><strong>Install with Docker</strong></a> ·
  <a href="https://demo.sendra.lat/login"><strong>Try the live demo</strong></a> ·
  <a href="#product-tour">Explore features</a>
</p>

## Install with Docker

You need Git, Docker with Compose v2, and an available port 17483. Run these commands in Bash or Git Bash.

**1. Clone Sendra and configure your instance**

```bash
git -c core.autocrlf=false clone https://github.com/eduardostorini/Sendra.git
cd Sendra
cp .env.example .env
```

Open `.env` and replace `SECRET_KEY` and `POSTGRES_PASSWORD` with two different random values. Run `openssl rand -hex 32` twice to generate them. Keep this file private. You can explore the CRM before connecting an email provider.

**2. Initialize a new database**

Run this step **once, on a fresh installation only**. It creates the current schema directly because an older migration references a table before creating it. The command checks that the database is empty before marking the schema as current.

```bash
docker compose build web
docker compose run --rm --entrypoint python web -c "from wsgi import app; from app.extensions import db; from flask_migrate import stamp; app.app_context().push(); assert not db.inspect(db.engine).get_table_names(); db.create_all(); stamp()"
```

**3. Start Sendra**

```bash
docker compose up -d --build
docker compose ps
```

Open **[Create your account](http://localhost:17483/register)**, then [sign in](http://localhost:17483/login). Check [service health](http://localhost:17483/health) if the application is still starting.

For a public deployment, configure HTTPS, restrict access to registration and set `CAMPAIGN_PUBLIC_URL` to your public HTTPS address. Keep the default port behind your reverse proxy. The registration page grants access to the default workspace.

## Try the live demo

**[Open Sendra in your browser](https://demo.sendra.lat/login)** — both fields are already filled in.

| Login | Password | Data reset |
| --- | --- | --- |
| `admin` | `admin` | Every 30 minutes, on the hour and half hour |

Start with the [sales pipeline](https://demo.sendra.lat/s/deals), open the [webinar automation](https://demo.sendra.lat/s/automations?draft=1), then inspect the [three-email follow-up](https://demo.sendra.lat/s/drip-campaign?id=1).

This is a shared sandbox. Use fictional data only. Other visitors can see your changes until the next reset. Live email delivery and Prospeo are disabled. The demo credentials apply only to the hosted demo.

## Product tour

![Sendra dashboard showing contact growth, email quality, subscriber counts and open deal value](docs/images/dashboard.png)

### Know who to follow up with

Find the people behind an opportunity. Open a contact to see their company, list memberships, points, notes and activity before you write.

- **Contacts** — search, filter, sort and save views. Manage custom fields, tags, favorites, lifecycle stages, consent and subscription status. Apply bulk actions, restore deleted contacts and review activity history.
- **Imports and exports** — preview CSV, TSV, TXT or JSON files, map columns and choose a destination list. Track background progress, review errors and spot duplicates. Export contacts as CSV, TSV or JSON.
- **Companies** — group contacts by company and domain, browse employees and manage domain exclusions for company discovery.
- **Email validation** — run background checks, monitor progress and filter contacts by email status. Manage suppressed addresses and domains.
- **Prospecting** — connect an optional Prospeo account to search for people and companies, save searches, estimate credit usage, monitor jobs and export results.

![Contact directory with saved views, email validation, subscription filters and lead scores](docs/images/contacts.png)

### Give every deal a next step

Build separate pipelines for different sales motions. Customize stages, set currencies, link several contacts to one deal and track owners, amounts, expected close dates and deal history. Compare open, won and lost value at a glance.

![Sales pipeline with opportunities grouped by stage and deal value](docs/images/deals.png)

### Turn interest into action

A webinar signup can trigger a follow-up without a spreadsheet handoff. In the demo workflow, an email open adds 15 points and creates a deal. The other branch adds the contact to a newsletter list.

- **Forms** — design and publish lead capture forms, embed them on your site, collect responses and connect submissions to contact records.
- **Segments** — build manual lists or combine up to 20 dynamic rules using all or any matching. Filter by contact and company data, tags, points, memberships and recorded behavior. Rebuild on demand or let the scheduler refresh dynamic segments every 15 minutes.
- **Visual automations** — start from a list, form submission or contact filter. Connect delays and decision branches, update fields and tags, change list membership, adjust points and create or move deals. Test flows before activation and pause, resume or cancel them.
- **Lead scoring** — define point rules and triggers, review balances, accept events through a token-protected endpoint and push contact data to a configured webhook.

![Automation editor showing the webinar trigger, an email-open decision and two connected paths](docs/images/automations.png)

### Run newsletters and personal follow-ups

Use a designed campaign for a product launch or a timed sequence for a sales conversation. Review recipient overlap and sending limits before scheduling the next message.

- **Email builder** — start with a template, arrange content blocks, style the message, personalize it with contact fields and fallback values, preview the result and add attachments.
- **Campaigns** — select a segment, configure sender and reply settings, schedule delivery and follow progress. Review sends, opens, clicks, replies and bounces when tracking data is available.
- **Drip campaigns** — write a series of emails, choose the day for each step, assign a sender and list, set daily limits and monitor enrollments. Connect IMAP for reply detection.
- **Send groups** — prevent overlapping campaigns in the same group from sending to the same address twice.
- **Sending accounts** — configure SMTP, SendGrid, Resend or Postal. Manage sender identities, mailboxes, daily limits, campaign time zones and custom tracking domains.

![Campaign library comparing recipient counts, sends, open rates and click rates](docs/images/campaigns.png)

### See what visitors do after the click

Install the Website Monitor snippet to see active visitors, recent pages and referral sources. Link identified visits to contact timelines through form submissions. Compare traffic over 24 hours, 7 days or 30 days by page, location, device and source. Geographic detail depends on the location headers your infrastructure provides.

![Website Monitor with a 30-day traffic chart, visitor counts, locations and acquisition sources](docs/images/website-monitor.png)

### Protect your audience and measure results

| Workspace | What you can do |
| --- | --- |
| Dashboard | Review new contacts, subscriber counts, email quality, missing profile data and open deal value. |
| Reports | Compare email performance across sending domains over 7, 30 or 90 days. |
| Send status | Inspect queued, running, completed and failed jobs. Open individual records to investigate delivery issues. |
| Saturation | Set contact and company frequency policies, simulate audience impact, inspect holds and review sending history. |
| Deliverability | Monitor domains and IPs, inspect DNS and email authentication checks, review blocklist results and export findings. |
| Administration | Create workspaces, assign users, manage settings and review background activity and notifications. |

## Run and maintain Sendra

Docker Compose runs Flask and Gunicorn alongside PostgreSQL 17, Redis and Celery. Dedicated workers handle imports, validation, company discovery, segment updates and automations. Celery Beat schedules recurring work, and a separate service processes drip sequences.

```bash
# Inspect startup and background jobs
docker compose logs --tail 100 web import-worker segments-worker automations-worker

# Stop the stack while keeping named volumes
docker compose down

# Restart an existing installation
docker compose up -d

# Optional local task monitor at http://localhost:17486
docker compose --profile dev up -d flower
```

Back up PostgreSQL, uploaded files and your private configuration before upgrading. Keep the same secrets across restarts. Review [the environment template](.env.example) and [Compose services](compose.yaml) for email, event and webhook settings. External providers require their own credentials and may charge for usage.

### Development

Install the [Python dependencies](requirements.txt) in a virtual environment and run `pytest -q` to execute the test suite. Feature modules live in [app/modules](app/modules), shared templates in [app/templates](app/templates) and frontend assets in [app/static](app/static).

**[Explore the demo](https://demo.sendra.lat/login)** · **[Install Sendra](#install-with-docker)**
