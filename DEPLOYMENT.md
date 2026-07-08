# Deploying Tagtical

A simple, low-maintenance production path for a solo founder. The app is a
standard Flask + gunicorn + Postgres stack — it runs on any host that can run a
Python process. Nothing here requires Docker, nginx, or a CDN.

---

## 1. What changed for production

These files were added/updated to make the app deployable. The Flask app logic
and templates are unchanged.

| File | Purpose |
| --- | --- |
| `wsgi.py` | Gunicorn entry point. Defaults `FLASK_CONFIG=production`. |
| `gunicorn.conf.py` | Worker/threads/logging/timeouts. Sensible defaults, all env-overridable. |
| `Procfile` | `web:` (gunicorn) + `release:` (`flask db upgrade`) for Render/Railway/Heroku-style hosts. |
| `render.yaml` | One-click Render Blueprint: web service + managed Postgres, secrets auto-generated. |
| `runtime.txt` | Pins Python 3.12 (mature wheels for every dependency). |
| `app/config.py` | Adds `TRUST_PROXY` and a fail-fast `SECRET_KEY` guard in production. |
| `app/__init__.py` | Wires ProxyFix (HTTPS + real client IP) and WhiteNoise (static files). |
| `requirements.txt` | Adds `whitenoise`. `gunicorn` + `psycopg2-binary` were already present. |
| `migrations/versions/` | Contains the initial-schema migration (previously empty). |

---

## 2. Environment variables

Set these in your host's dashboard (never commit real values). `.env.example`
documents them all.

| Variable | Required? | Value |
| --- | --- | --- |
| `FLASK_CONFIG` | Yes | `production` |
| `SECRET_KEY` | **Yes** | A long random string. The app **refuses to start** in production without a real one. Generate: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `DATABASE_URL` | Yes (prod) | Your Postgres URL. `postgres://` and `postgresql://` are both auto-normalized. Leave blank only for a local SQLite demo. |
| `IP_HASH_SALT` | Yes | A long random string. Hashes visitor IPs (raw IPs are never stored). Keep it stable — changing it breaks unique-visitor continuity. |
| `TRUST_PROXY` | No | Auto-`1` in production. Set `0` only if you terminate TLS inside the app (uncommon). |
| `SESSION_COOKIE_SECURE` | No | Forced `1` (True) in production regardless. |
| `WEB_CONCURRENCY` | No | Override gunicorn worker count on bigger instances. |
| `PORT` | No | Injected automatically by managed hosts. |

**Secret key handling:** `SECRET_KEY` and `IP_HASH_SALT` live only in your
host's environment variables, never in git (`.env` is gitignored). Rotating
`SECRET_KEY` logs everyone out; rotating `IP_HASH_SALT` breaks historical
unique-visitor counts — set both once and leave them.

---

## 3. Gunicorn entry point

The web process is:

```bash
gunicorn "wsgi:app" --config gunicorn.conf.py
```

`gunicorn.conf.py` binds to `$PORT` (or 8000 locally), runs `(2 x CPU) + 1`
threaded workers, recycles workers every ~1000 requests, and logs to
stdout/stderr so the platform captures logs (no log files to rotate). Everything
is overridable via env vars — you will rarely need to touch it.

---

## 4. Database migrations

The app uses Flask-Migrate (Alembic). An **initial-schema migration is now
included** in `migrations/versions/`, so a fresh database gets all tables from a
single command.

**On every deploy, run migrations before/at release time:**

```bash
flask db upgrade
```

- On **Render / Railway / Heroku**: the `Procfile`'s `release:` line runs this
  automatically on each deploy — you don't have to do anything.
- On a **plain VM / systemd**: run `flask db upgrade` in your deploy script
  before restarting gunicorn.

**Seed demo data (optional, first deploy only):**

```bash
python seed.py
```

**When you change a model later:**

```bash
flask db migrate -m "describe the change"   # generates a new migration
flask db upgrade                            # applies it
```

Commit the generated file in `migrations/versions/` so it ships with your deploy.

> Note: `flask init-db` (raw `create_all`) still exists for a quick local
> throwaway SQLite start, but **use `flask db upgrade` for anything real** so
> your schema stays versioned.

---

## 5. Static asset handling

The dashboard currently loads all CSS/JS (Bootstrap, Bootstrap Icons, Chart.js,
Inter) from a public CDN, so there are **no build steps and nothing to compile**.

If you add your own local assets later, drop them in `app/static/`. WhiteNoise
(wired in `app/__init__.py`) serves that folder directly from the gunicorn
process with proper cache headers — **no nginx, no separate static host, no CDN
config required**. It's a no-op until you add files, so it costs nothing today.

---

## 6. Recommended hosting (solo founder)

All three below are managed, git-push-to-deploy, and include managed Postgres —
no servers to patch. Pick one:

### Render (simplest — recommended, one-click Blueprint)
This repo ships a `render.yaml` Blueprint, so you don't configure anything by
hand:
1. Push this repo to GitHub.
2. Render → **New → Blueprint** → connect the repo.
3. Render reads `render.yaml` and provisions **everything at once**: the web
   service + a managed Postgres DB, with `SECRET_KEY` and `IP_HASH_SALT`
   auto-generated and `DATABASE_URL` wired automatically.
4. Click **Apply**. Migrations run during build (`flask db upgrade`); the app
   comes up at `/login`.

That's it — no manual env vars. Free tier sleeps after inactivity and free
Postgres expires after 90 days, so bump the `plan:` values in `render.yaml`
(`starter` web, `basic` DB) before you go live. To seed demo data once, open
the service **Shell** and run `python seed.py`.

<details><summary>Manual setup (without the Blueprint)</summary>

1. Render → **New → Web Service** → connect the repo.
2. Build command: `pip install -r requirements.txt && flask db upgrade`
3. Start command: `gunicorn "wsgi:app" --config gunicorn.conf.py`
4. Add a **Render Postgres** instance; it sets `DATABASE_URL` for you.
5. Add env vars: `FLASK_CONFIG=production`, `SECRET_KEY`, `IP_HASH_SALT`.
</details>

### Railway
1. `railway init` / connect the GitHub repo.
2. Add the **Postgres** plugin (sets `DATABASE_URL`).
3. Set `FLASK_CONFIG`, `SECRET_KEY`, `IP_HASH_SALT`.
4. Railway auto-detects the `Procfile` (web + release). Done.

### Fly.io (cheapest at scale, slightly more setup)
1. `fly launch` (detects Python; generates a `fly.toml`).
2. `fly postgres create` then `fly postgres attach` (sets `DATABASE_URL`).
3. `fly secrets set SECRET_KEY=... IP_HASH_SALT=... FLASK_CONFIG=production`.
4. Set the start command to
   `gunicorn "wsgi:app" --config gunicorn.conf.py` and add a release command
   `flask db upgrade` in `fly.toml`.

### Local production check (before you deploy)
```bash
export FLASK_CONFIG=production
export SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
export IP_HASH_SALT=$(python -c "import secrets; print(secrets.token_hex(32))")
export DATABASE_URL="postgresql://user:pass@localhost:5432/tagtical"   # or leave blank for SQLite
flask db upgrade
gunicorn "wsgi:app" --config gunicorn.conf.py
```

---

## 7. First-deploy checklist

- [ ] Repo pushed to GitHub (`.env` is gitignored — confirm it's not committed).
- [ ] Postgres provisioned; `DATABASE_URL` set by the host.
- [ ] `FLASK_CONFIG=production`, `SECRET_KEY`, `IP_HASH_SALT` set (long random values).
- [ ] Deploy runs `flask db upgrade` (via `Procfile` release, or manually).
- [ ] (Optional, first time) `python seed.py` for demo data.
- [ ] Visit `/login` over HTTPS and sign in.
