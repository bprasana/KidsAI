# Render deploy guide

[Render](https://render.com/) is the easiest "click-and-go" target for
this stack — a single blueprint provisions Postgres + backend + frontend,
WebSockets work natively on the standard Web Service, and there are no
per-second pricing surprises.

## Prerequisites

- A Render account (the free tier is enough for the initial deploy; bump
  Postgres to `starter` once you go live).
- Repo pushed to GitHub / GitLab / Bitbucket.

## 1. Generate secrets (locally)

```bash
python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"  # SERVER_KEK_BASE64
python -c "import secrets; print(secrets.token_urlsafe(48))"                     # JWT_SECRET
python -c "import secrets; print(secrets.token_urlsafe(48))"                     # CHILD_LINK_SECRET
```

**Save `SERVER_KEK_BASE64` offline. Losing it makes every encrypted
parent vault unrecoverable.**

## 2. Launch the blueprint

Dashboard route:

1. Render → **New** → **Blueprint**.
2. Connect the repository, point Render at `deploy/render/render.yaml`.
3. Render parses the file and lists 3 resources to provision:
   - `klc-postgres` (managed Postgres)
   - `klc-backend` (Docker web service)
   - `klc-frontend` (Docker web service)
4. Click **Apply**. Wait for the first build (~5 min for backend, ~3 min
   for frontend).

CLI route (render-cli, optional):

```bash
brew install render
render auth login
render blueprint launch --file deploy/render/render.yaml
```

## 3. Set secrets

Render asked you to fill in the `sync: false` values during blueprint
launch. If you skipped them, set them now from the dashboard
(`klc-backend` → Environment → Add Environment Variable) or via:

```bash
render env set --service klc-backend \
    SERVER_KEK_BASE64=... \
    JWT_SECRET=... \
    CHILD_LINK_SECRET=... \
    GEMINI_API_KEY=... \
    SMTP_USERNAME=... \
    SMTP_PASSWORD='abcd efgh ijkl mnop' \
    SMTP_FROM='Kid Learning Coach <you@gmail.com>' \
    ALLOWED_ORIGINS='https://klc-frontend.onrender.com' \
    ADMIN_PARENT_IDS=
```

Render redeploys automatically after each env-var change.

## 4. Apply migrations

The backend image's entrypoint runs `alembic upgrade head` on every
container start. The first deploy will create the schema. To force a
re-run after a manual migration:

```bash
render service ssh klc-backend
# inside the container:
alembic upgrade head
```

## 5. Configure DNS (optional)

`klc-frontend.onrender.com` works out of the box. To use your own
domain:

1. Dashboard → klc-frontend → **Custom Domains** → Add Custom Domain.
2. Add the displayed CNAME at your registrar.
3. Render auto-issues the TLS cert via Let's Encrypt.
4. Update `ALLOWED_ORIGINS` on `klc-backend` and `API_BASE` /
   `WS_BASE` on `klc-frontend` to use the new hostname.

## 6. Smoke test

```bash
curl -fsS https://klc-frontend.onrender.com/
curl -fsS https://klc-backend.onrender.com/api/health
```

Then walk the parent signup → kid URL → chat flow. Tail logs from the
dashboard's "Logs" tab.

## Cost ballpark (May 2026 pricing)

- `klc-backend` Starter: $7/mo
- `klc-frontend` Starter: $7/mo
- `klc-postgres` Starter: $7/mo (free tier expires after 90 days, plan
  to upgrade before launch)
- Disk attached to backend (3 GB): $0.75/mo

**Total: ~$22/mo** at the starter tier. Free tier costs $0 but the
backend sleeps after 15 min of inactivity, which breaks long-lived kid
WebSockets.

## Operations

- "Logs" tab — live tail with structured JSON.
- "Shell" tab — SSH straight into the running container.
- "Manual Deploy" — re-run the latest commit without a code push.
- "Rollback" — revert to a previous deploy in one click.

## Caveats

- **One backend instance only** until the in-memory caches are moved to
  Redis. See `DEPLOYMENT.md` → "what to harden before scaling".
- **Postgres free tier expires after 90 days** — the row-level data is
  preserved, but you'll be forced to upgrade. Budget the $7/mo.
- **Render's Web Service sleeps on the free tier**, breaking sticky
  WebSockets. Always use Starter or higher for `klc-backend`.
