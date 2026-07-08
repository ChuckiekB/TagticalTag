# Tagtical — Multi-tenant NFC Analytics SaaS (Flask MVP)

Starter Flask application for the Tagtical NFC/QR analytics platform. It is
built to be **launched, demoed, and extended** by a solo founder, and to be
**exported and kept building from**.

- **Stack:** Flask 3 · SQLAlchemy · Flask-Login (session auth) · Flask-Migrate
  (Alembic) · Jinja2 · Bootstrap 5 + Chart.js (CDN).
- **Database:** PostgreSQL in production, **SQLite fallback** with zero setup
  for a first run / demo.
- **Tenancy:** **row-based multi-tenancy** — every scoped query leads with
  `tenant_id`, and non-super-admins are locked to their own tenant.

---

## Quick start (SQLite, zero setup)

```bash
cd tagtical-saas
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env               # defaults use a local SQLite file

python seed.py                     # creates tables + realistic demo data
python run.py                      # http://localhost:5000
```

Then open <http://localhost:5000> and sign in.

### Demo logins

| Role                       | Email                                   | Password     |
| -------------------------- | --------------------------------------- | ------------ |
| Platform super admin       | `admin@tagtical.io`                     | `tagtical123`|
| Client admin (Coastal Coffee) | `admin@coastal-coffee-co.example`    | `client123`  |
| Client staff (Coastal Coffee) | `staff@coastal-coffee-co.example`    | `client123`  |
| Client admin (Harbor Realty)  | `admin@harbor-realty-group.example`  | `client123`  |

Try a public tap: open any tag's detail page to see its `/t/<slug>` link and QR.

---

## Using PostgreSQL

Set `DATABASE_URL` in `.env`:

```
DATABASE_URL=postgresql://user:password@localhost:5432/tagtical
```

`postgres://` and `postgresql://` URLs are auto-normalized. Then either:

```bash
python seed.py                     # quick: drops/creates tables + demo data
```

or use real migrations (recommended once you have data):

```bash
export FLASK_APP=run.py
flask db migrate -m "initial schema"
flask db upgrade
```

`flask init-db` is also available to just create tables (no seed data).

---

## Production / Deployment

**One-click deploy to Render:** this repo ships a `render.yaml` Blueprint.
In Render, go to **New → Blueprint**, connect the repo, and click **Apply** —
it provisions the web service + a managed Postgres database, auto-generates
`SECRET_KEY` and `IP_HASH_SALT`, wires `DATABASE_URL`, and runs migrations for
you. No manual configuration.

Run it yourself with gunicorn:

```bash
gunicorn "wsgi:app" --config gunicorn.conf.py
```

**See [DEPLOYMENT.md](DEPLOYMENT.md)** for the full guide — production config,
environment variables, database migration notes, static assets (WhiteNoise),
secure secret handling, and step-by-step hosting options (Render, Railway,
Fly.io) for a solo founder.

---

## Project structure

```
tagtical-saas/
├── run.py                     # dev server entry point
├── wsgi.py                    # production gunicorn entry point
├── gunicorn.conf.py           # gunicorn workers/logging/timeouts
├── Procfile                   # web + release (migrate) for PaaS hosts
├── render.yaml                # one-click Render Blueprint
├── runtime.txt                # pins Python 3.12
├── DEPLOYMENT.md              # full deployment guide
├── BUILD_TO_LAUNCH.md         # step-by-step: zip → live product
├── seed.py                    # demo data
├── requirements.txt
├── .env.example
├── migrations/                # Alembic env + initial-schema migration
└── app/
    ├── __init__.py            # app factory, blueprint registration, CLI
    ├── config.py              # env-driven config + SQLite fallback
    ├── extensions.py          # db, migrate, login_manager singletons
    ├── models.py              # all 9 models (see schema below)
    ├── auth/routes.py         # session login / logout
    ├── admin/routes.py        # platform (super admin) — tenants, users
    ├── client/routes.py       # tenant workspace — dashboard, tags, events, CSV
    ├── taps/routes.py         # PUBLIC /t/<slug> tap + /collect beacon
    ├── services/
    │   ├── analytics.py       # tenant-scoped analytics queries
    │   └── redirects.py       # tap logging + redirect resolution
    ├── utils/security.py      # hashing, RBAC decorators, tenant isolation
    └── templates/             # Jinja (Bootstrap 5 + Chart.js)
```

### Data model (9 tables)

Global: `tenants`, `users`, `roles`, `memberships`.
Billing: `subscriptions` (Stripe placeholder).
Tenant-scoped: `campaigns`, `destinations`, `tags`, `tap_events`, `conversions`,
`audit_logs`.

Key choices: **TEXT + CHECK** for enums (not native ENUM), **conversions as a
separate table** linked to `tap_events` with a dedup unique constraint
(idempotency prevents double-counting), `tap_events.conversion_flag` as a
cached rollup, JSONB only for flexible/sparse fields.

---

## Roles (RBAC)

| Role                   | Can do                                                        |
| ---------------------- | ------------------------------------------------------------- |
| `platform_super_admin` | Everything, across all tenants (Tagtical staff).              |
| `tenant_admin`         | Full control within their tenant.                             |
| `tenant_staff`         | Create/edit/archive tags; view analytics.                     |
| `read_only_analyst`    | View dashboards, events, and export CSV.                      |

Enforced by `@super_admin_required`, `@role_required(...)`, and
`@min_role_required(...)`. The **effective tenant** is always derived
server-side from the logged-in user's membership — a client-supplied
`tenant_id` is never trusted.

---

## Analytics honesty (what's reliable vs. approximate)

NFC/QR analytics have real measurement limits. The app surfaces these in the
dashboard and documents them in code:

| Signal                          | Quality      | Why                                                          |
| ------------------------------- | ------------ | ------------------------------------------------------------ |
| device / browser / OS / method  | **reliable** | Parsed server-side from the User-Agent; method set by route. |
| referrer / UTM                  | often empty  | NFC opens the URL directly — no referring page.              |
| country / region                | approximate  | Coarse IP geolocation.                                       |
| city                            | weak         | City-level IP geo is unreliable.                             |
| unique visitors                 | estimate     | Daily-rotating hash; shared IPs (offices, carriers) undercount. |
| precise GPS                     | consent-only | Requires an in-page `navigator.geolocation` prompt.          |
| conversions                     | needs a ping | Server postback or browser beacon; blockers reduce them, so conversions are legitimately ≤ taps and never double-counted. |

**Privacy:** IP addresses are hashed (salted SHA-256) on capture and **never
stored raw**.

---

## Where to extend later

Search the code for these markers:

- `# STRIPE BILLING` — wire real Stripe customers/subscriptions/webhooks
  (the `subscriptions` table already holds `stripe_customer_id` /
  `stripe_subscription_id`).
- `# API KEYS` — add a per-tenant hashed API-key model + machine auth.
- `# WHITE-LABEL` — `tenants.brand_color` / `logo_url` already flow into the
  templates; add custom domains next.
- `# ADVANCED ANALYTICS` — `tap_events` is append-only and partition-friendly;
  add monthly partitions or rollup tables for scale.
