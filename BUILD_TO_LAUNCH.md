# Tagtical — Build-to-Launch Playbook

A detailed, ordered process for taking this codebase from a zip on your Mac to a
live product with real customers. Written for a solo founder. Each phase lists
**what you do**, **the exact commands**, and **how you know it worked** before
moving on.

The golden rule: **don't skip a phase's verification step.** Each one catches a
class of problem that is 10x more expensive to debug later.

---

## Phase 0 — Prerequisites (one-time, ~15 min)

Install these on your Mac if you don't have them:

| Tool | Check it's installed | If missing |
| --- | --- | --- |
| Python 3.12 | `python3 --version` | `brew install python@3.12` |
| Git | `git --version` | `brew install git` |
| A GitHub account | — | github.com |
| A Render account | — | render.com (free) |

> Why Python 3.12 and not 3.14? The pinned dependencies (`psycopg2-binary`,
> `gunicorn`, etc.) have mature, prebuilt wheels for 3.12, so installs never try
> to compile C code. `runtime.txt` already pins this for the host.

---

## Phase 1 — Get it running locally on SQLite (~10 min)

The goal here is a fast win: see the app work with zero infrastructure before
touching databases or hosting.

```bash
# 1. Unzip and enter the project
unzip tagtical-saas.zip
cd tagtical-saas

# 2. Create an isolated Python environment
python3 -m venv .venv
source .venv/bin/activate           # your prompt should now show (.venv)

# 3. Install dependencies
pip install -r requirements.txt

# 4. Create your local env file (defaults to a local SQLite file — no DB to set up)
cp .env.example .env

# 5. Create tables + realistic demo data
python seed.py

# 6. Run the dev server
python run.py
```

**Verify it worked:**
- Open <http://localhost:5000> — you should be redirected to `/login`.
- Sign in as the super admin: `admin@tagtical.io` / `tagtical123`.
- You should see the **Platform overview** dashboard with 3 tenants and KPI cards.
- Sign out, then sign in as `admin@coastal-coffee-co.example` / `client123` —
  you should see that tenant's dashboard with the taps-per-day chart.

If all of that works, the application logic is sound. Stop the server with
`Ctrl+C`. **Do not proceed until this passes.**

---

## Phase 2 — Understand the three roles you're shipping (~5 min, read-only)

Before you invite anyone, know exactly who can do what. This is enforced in code
(`app/utils/security.py`), but you need it in your head for support and sales.

| Role | Who it's for | Can do |
| --- | --- | --- |
| `platform_super_admin` | You (Tagtical staff) | Everything, across every tenant. |
| `tenant_admin` | Your customer's owner | Full control **within their own tenant**. |
| `tenant_staff` | Your customer's team | Create/edit/archive tags, view analytics. |
| `read_only_analyst` | A viewer/stakeholder | View dashboards + export CSV only. |

The effective tenant is **always** derived server-side from the logged-in
user's membership — a customer can never see another customer's data by
tampering with a URL. This is the core promise of a multi-tenant SaaS; the app
enforces it, but never weaken it as you extend.

---

## Phase 3 — Switch to Postgres locally (optional but recommended, ~15 min)

SQLite is great for the first run, but production uses Postgres. Testing against
Postgres locally catches the handful of behaviors that differ (types, casing,
constraints) before your customers do.

```bash
# Install + start Postgres
brew install postgresql@16
brew services start postgresql@16
createdb tagtical

# Point the app at it (edit .env)
#   DATABASE_URL=postgresql://<your-mac-username>@localhost:5432/tagtical

# Apply the schema via the real migration (not seed.py's create_all)
export FLASK_APP=run.py
flask db upgrade

# Optional: load demo data
python seed.py
```

**Verify:** run `python run.py` again and confirm you can log in exactly as in
Phase 1. Same behavior, now on Postgres. This proves your migration builds a
correct schema from scratch — the same thing that will happen on the host.

> `postgres://` and `postgresql://` URLs are auto-normalized, so paste whatever
> your provider gives you.

---

## Phase 4 — Put the code on GitHub (~10 min)

Hosting deploys from a Git repo, so this is the bridge to production.

```bash
# From inside tagtical-saas/
git init
git add .
git commit -m "Initial Tagtical SaaS + deployment config"

# Create an EMPTY repo on github.com (no README), then:
git remote add origin https://github.com/<you>/tagtical.git
git branch -M main
git push -u origin main
```

**Critical verification — make sure no secrets leaked:**
```bash
git ls-files | grep -E "\.env$|\.db$"     # MUST print nothing
```
`.env` and `*.db` are gitignored, so this should be empty. If `.env` shows up,
you committed secrets — remove it with `git rm --cached .env`, commit, and
**rotate any real keys** it contained.

---

## Phase 5 — One-click deploy to Render (~15 min)

This repo ships a `render.yaml` Blueprint, so you don't configure services by
hand.

1. Render → **New → Blueprint**.
2. Connect your GitHub account and pick the `tagtical` repo.
3. Render reads `render.yaml` and shows you what it will create:
   - a **web service** (`tagtical`) running gunicorn,
   - a **managed Postgres** database (`tagtical-db`).
4. Click **Apply**.

What Render does automatically (from the Blueprint):
- Generates strong random `SECRET_KEY` and `IP_HASH_SALT` and keeps them stable.
- Wires `DATABASE_URL` from the database into the web service.
- Sets `FLASK_CONFIG=production` and `TRUST_PROXY=1`.
- Runs `pip install -r requirements.txt && flask db upgrade` on build, so the
  Postgres schema is created before the app starts.

**Verify the deploy:**
- Watch the build logs; you want to see `flask db upgrade` run migration
  `1f8e70640999 (initial schema)` with no errors.
- When the service is **Live**, open its `onrender.com` URL. It should redirect
  to `/login` over HTTPS.
- The database is empty of demo data (only the schema exists) — that's correct
  for production. See Phase 6 to create your real admin account.

> The production config **refuses to boot without a real `SECRET_KEY`** — the
> Blueprint provides one, so you're covered. If you ever see a boot error about
> SECRET_KEY, an env var is missing.

---

## Phase 6 — Create your real super-admin account (~5 min)

`seed.py` creates demo tenants you don't want in production. Instead, create one
real super admin, then manage everything from the UI.

Open the Render service → **Shell** tab, then run a short Python snippet against
the live database:

```bash
python - <<'PY'
from app import create_app
from app.extensions import db
from app.models import Tenant, User, Role, Membership

app = create_app("production")
with app.app_context():
    # A platform tenant is what super admins belong to (mirrors seed.py).
    platform = Tenant.query.filter_by(is_platform=True).first()
    if platform is None:
        platform = Tenant(name="Tagtical (Platform)", slug="tagtical-platform",
                          is_platform=True, plan="enterprise", status="active")
        db.session.add(platform); db.session.flush()

    role = Role.query.filter_by(key="platform_super_admin").first()

    u = User(email="you@yourdomain.com", name="Your Name",
             is_platform_admin=True)
    u.set_password("CHANGE-THIS-STRONG-PASSWORD")
    db.session.add(u); db.session.flush()

    db.session.add(Membership(user_id=u.id, tenant_id=platform.id,
                              role_id=role.id, status="active"))
    db.session.commit()
    print("Created super admin:", u.email)
PY
```

Edit the email and password before running. This mirrors exactly how `seed.py`
builds its super admin (`make_user` + `add_membership` with the
`platform_super_admin` role), just without the demo tenants.

Simpler alternative if you'd rather not paste code: run `python seed.py` in the
Render Shell to get a working super admin, then **immediately delete the demo
tenants** from the admin UI and **change the super-admin password**. Either
way, store the real credentials in your password manager.

**Verify:** log into the live site with your real super-admin account and
confirm the dashboard loads with no demo tenants left.

---

## Phase 7 — Onboard your first real customer (~10 min, in the UI)

Now you operate the product the way your customers will experience it.

1. As super admin: **New tenant** → create the customer's workspace (name,
   brand color, plan).
2. Create a `tenant_admin` user for their owner and share credentials securely.
3. Log in as that tenant admin → **New tag** → create their first NFC/QR tag.
4. Open the tag's detail page → copy the `/t/<slug>` public link and the QR code.
5. Program that URL onto a physical NFC tag (or print the QR) and tap it with
   your phone.
6. Back in the dashboard, confirm the tap appears in **Events** and the
   **taps-per-day** chart increments.

**Verify:** a real-world tap flows end-to-end — physical tag → public redirect →
logged event → dashboard. That's the whole product working.

---

## Phase 8 — Custom domain + go-live hardening (~30 min)

1. **Custom domain:** Render service → **Settings → Custom Domains** → add
   `app.yourdomain.com` and follow the CNAME instructions at your DNS provider.
   HTTPS is issued automatically. `TRUST_PROXY=1` means links and QR URLs will
   correctly use your `https://` domain.
2. **Upgrade off free tiers** in `render.yaml` before real traffic:
   - Free web services **sleep** when idle → set the web `plan:` to `starter`.
   - Free Postgres **expires after 90 days** → set the DB `plan:` to `basic`.
   Commit and push; Render re-applies the Blueprint.
3. **Back up the database:** enable Render's automatic Postgres backups (paid
   plans) so you can restore after a mistake.
4. **Save your secrets:** copy `SECRET_KEY` and `IP_HASH_SALT` from Render's
   env vars into your password manager. Rotating `SECRET_KEY` logs everyone
   out; rotating `IP_HASH_SALT` breaks historical unique-visitor counts — treat
   both as permanent.

**Verify:** visit your custom domain over HTTPS, sign in, and re-run the
tap-to-dashboard test from Phase 7 on the production domain.

---

## Phase 9 — Ongoing operation (the steady state)

**Shipping a change:**
```bash
# make edits locally, test on http://localhost:5000, then:
git add . && git commit -m "describe the change" && git push
```
Render auto-deploys on every push to `main`.

**Changing the database schema (adding a column/table):**
```bash
export FLASK_APP=run.py
flask db migrate -m "add whatever"   # generates a migration file
flask db upgrade                      # apply locally to test
git add migrations/ && git commit -m "migration: add whatever" && git push
```
The migration runs automatically on the host during the next build. **Always
commit the generated file in `migrations/versions/`.**

**Adding your own CSS/JS/images:** drop them in `app/static/`. WhiteNoise serves
that folder in production with cache headers — no extra config.

**Watching for problems:** Render → service → **Logs** shows gunicorn output.
The **health check** hits `/login`; if it fails, the deploy is rejected and the
previous version keeps serving.

---

## Phase 10 — The natural next features (when you have paying users)

The code has labeled extension points — search for these comments:

| Marker | What to build | Why it's ready |
| --- | --- | --- |
| `# STRIPE BILLING` | Real subscriptions/webhooks | `subscriptions` table already has Stripe ID fields. |
| `# API KEYS` | Per-tenant API access | Add a hashed-key model + machine auth. |
| `# WHITE-LABEL` | Customer custom domains | `brand_color` / `logo_url` already flow to templates. |
| `# ADVANCED ANALYTICS` | Scale the event store | `tap_events` is append-only and partition-friendly. |

---

## Troubleshooting — common deploy failures

Symptoms you're likely to hit, what causes them in *this* stack, and the fix.
Most are configuration, not code.

### Build / boot failures

**`RuntimeError: SECRET_KEY is unset or still a placeholder`**
Production refuses to boot without a real secret. On Render the Blueprint
generates one, so this means the `SECRET_KEY` env var is missing or was set to
the `.env.example` placeholder. Fix: set a real value —
`python -c "import secrets; print(secrets.token_hex(32))"` — in the service's
environment, then redeploy.

**App boots but every page is a 500 / "relation does not exist" / "no such table"**
The database has no schema — migrations didn't run. Confirm the build log shows
`flask db upgrade` running migration `1f8e70640999`. If it didn't, check that
`FLASK_APP=run.py` is set (the CLI needs it) and that `buildCommand` includes
`&& flask db upgrade`. Re-run the deploy. To apply by hand: open the Render
Shell and run `flask db upgrade`.

**`ModuleNotFoundError` / `gunicorn: command not found` during deploy**
Dependencies didn't install. Ensure `buildCommand` is
`pip install -r requirements.txt && flask db upgrade` and that `requirements.txt`
is at the repo root. If a package fails to *compile* (rare), it's a Python
version mismatch — confirm `runtime.txt` says `python-3.12.6` and Render's
`PYTHON_VERSION` is `3.12.6`.

**`could not translate host name` / `SSL connection` / `password authentication failed`**
Bad `DATABASE_URL`. With the Blueprint this is wired automatically; if you set
it by hand, paste the **Internal** connection string Render gives you (not the
external one) and don't URL-encode it yourself. `postgres://` and
`postgresql://` are both accepted — the app normalizes them.

### Runtime failures (app is up, but wrong)

**Health check fails / deploy marked unhealthy, previous version keeps serving**
The health check hits `/login` and expects a 200. If it fails, the app isn't
starting — open **Logs** and look for the real error above the health-check
lines (usually the SECRET_KEY or database errors above). The old version stays
live until a healthy deploy succeeds, so you're not down while you fix it.

**Tag public links / QR codes show `http://` or `localhost` instead of your domain**
ProxyFix isn't seeing the proxy headers, so Flask builds URLs with the wrong
scheme/host. Confirm `TRUST_PROXY=1` (the Blueprint sets it; it's also forced on
in production config). This only affects `_external` URLs — the QR code and the
copy-link button on the tag detail page.

**Everyone gets logged out after each deploy**
`SECRET_KEY` is changing between deploys (e.g. you're regenerating it). It signs
session cookies, so it must stay stable. With the Blueprint's `generateValue`
it's created once and kept — don't overwrite it.

**Unique-visitor counts reset or look wrong after a change**
You rotated `IP_HASH_SALT`. That salt anonymizes visitor IPs; changing it makes
old and new hashes incomparable, breaking continuity. Set it once and leave it.

**First request after idle is very slow, or the site is "asleep"**
Expected on Render's **free** web tier — it spins down when idle and cold-starts
on the next hit. Bump the web `plan:` in `render.yaml` from `free` to `starter`
to keep it warm.

**Database suddenly gone / connection refused weeks later**
Render's **free** Postgres expires ~90 days after creation. Upgrade the DB
`plan:` to `basic` before then, and enable automatic backups.

### Local-only issues

**`flask db upgrade` says "Target database is not up to date" or does nothing**
Either `FLASK_APP=run.py` isn't exported, or you're pointed at a different
database than you think. Echo `$DATABASE_URL` to confirm. Run `flask db current`
to see the applied revision and `flask db heads` to see the latest available.

**Changed a model but the new column isn't there**
You need a migration for it: `flask db migrate -m "..."` then `flask db upgrade`,
and **commit the new file in `migrations/versions/`** so it ships. `seed.py`'s
`create_all` won't alter an existing table.

**Git push rejected, or `.env` accidentally committed**
Run `git ls-files | grep -E "\.env$|\.db$"` — it must be empty. If `.env`
appears, run `git rm --cached .env && git commit -m "remove secrets"`, push, and
**rotate any real keys** it exposed.

### The 60-second triage checklist

When a deploy fails, check these in order — it's almost always one of them:

1. Build log: did `pip install` and `flask db upgrade` both succeed?
2. Env vars: are `SECRET_KEY`, `DATABASE_URL`, `FLASK_CONFIG=production`,
   `FLASK_APP=run.py`, `TRUST_PROXY=1` all present?
3. Runtime logs: what's the first ERROR/Traceback line (not the health-check noise)?
4. Database: did the initial migration actually run (`flask db current` in Shell)?
5. Free-tier: is the service asleep or the DB past 90 days?

---

## Quick reference — the whole path in one screen

```
Phase 0  Install Python 3.12, Git, GitHub + Render accounts
Phase 1  venv → pip install → cp .env → seed.py → run.py → log in       [SQLite]
Phase 2  Learn the 4 roles
Phase 3  (optional) Postgres locally → flask db upgrade                  [Postgres]
Phase 4  git init → push to GitHub  (verify no .env committed)
Phase 5  Render → New → Blueprint → Apply  (auto: DB, secrets, migrate)
Phase 6  Create your REAL super admin; remove demo tenants
Phase 7  Create tenant → tag → tap your phone → see it in the dashboard
Phase 8  Custom domain + upgrade off free tiers + backups + save secrets
Phase 9  git push to deploy; flask db migrate for schema changes
Phase 10 Stripe / API keys / white-label / analytics scaling
```
