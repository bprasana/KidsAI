# Fly.io deploy guide

Fly.io is the **recommended** target for a hobbyist / small-pilot
deployment of Kid Learning Coach because:

- WebSockets work out of the box (no per-platform tuning).
- Managed Postgres (`flyctl postgres create`) at $5–10/mo for this scale.
- A single-instance app with a Fly Volume gives us durable
  `data/` + `vault/` storage without rewriting to S3/GCS yet.
- `flyctl deploy` is the single command after first launch.

## Prerequisites

```bash
brew install flyctl                    # macOS
flyctl auth login
flyctl auth signup                     # if you don't have an account
```

## 1. Generate secrets (do this once, on the operator's laptop)

```bash
python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"  # SERVER_KEK_BASE64
python -c "import secrets; print(secrets.token_urlsafe(48))"                     # JWT_SECRET
python -c "import secrets; print(secrets.token_urlsafe(48))"                     # CHILD_LINK_SECRET
```

**Save `SERVER_KEK_BASE64` offline (1Password / Bitwarden / paper safe).
Losing it makes every encrypted parent vault unrecoverable.**

## 2. Launch the backend app (without deploying)

From the repo root (`kid-learning-coach/`):

```bash
flyctl launch \
    --no-deploy \
    --config deploy/fly/fly.backend.toml \
    --dockerfile backend/Dockerfile.prod \
    --name klc-backend \
    --region iad \
    --copy-config
```

`--no-deploy` lets us attach Postgres + set secrets first.

## 3. Provision managed Postgres + attach

```bash
flyctl postgres create \
    --name klc-pg \
    --region iad \
    --vm-size shared-cpu-1x \
    --initial-cluster-size 1 \
    --volume-size 10
flyctl postgres attach klc-pg --app klc-backend
```

`postgres attach` injects `DATABASE_URL` as a secret on `klc-backend`. The
backend Dockerfile expects an asyncpg URL; Fly's value uses `postgres://`
which SQLAlchemy treats as the synchronous psycopg2 driver. Override:

```bash
flyctl secrets set --app klc-backend \
    DATABASE_URL="$(flyctl postgres attach klc-pg --app klc-backend | grep -o 'postgres://[^ ]*' | sed 's|postgres://|postgresql+asyncpg://|')" \
    ALEMBIC_DATABASE_URL="$(flyctl postgres attach klc-pg --app klc-backend | grep -o 'postgres://[^ ]*' | sed 's|postgres://|postgresql://|')"
```

(Run the inner `flyctl postgres attach` only once; afterwards copy
`DATABASE_URL` from `flyctl secrets list --app klc-backend`.)

## 4. Set the rest of the backend secrets

```bash
flyctl secrets set --app klc-backend \
    ENV=prod \
    SERVER_KEK_BASE64=... \
    JWT_SECRET=... \
    CHILD_LINK_SECRET=... \
    GEMINI_API_KEY=... \
    EMAIL_PROVIDER=gmail \
    RUN_LIVE_SMTP=1 \
    SMTP_HOST=smtp.gmail.com \
    SMTP_PORT=587 \
    SMTP_USERNAME=you@gmail.com \
    SMTP_PASSWORD='abcd efgh ijkl mnop' \
    SMTP_FROM='Kid Learning Coach <you@gmail.com>' \
    ALLOWED_ORIGINS='https://klc-frontend.fly.dev' \
    ADMIN_PARENT_IDS=
```

**Set `ADMIN_PARENT_IDS` AFTER your first signup**: read the parent UUID
from `parents.id` (via `flyctl postgres connect -a klc-pg`) and put it
in this env var, then `flyctl deploy` again.

## 5. Provision the persistent volume + deploy backend

```bash
# Volume is referenced as `klc_data` in fly.backend.toml; create it before
# the first deploy.
flyctl volumes create klc_data --app klc-backend --region iad --size 3
flyctl deploy --config deploy/fly/fly.backend.toml \
    --dockerfile backend/Dockerfile.prod
```

The release_command (`alembic upgrade head`) runs once per deploy.

## 6. Launch + deploy the frontend app

```bash
flyctl launch \
    --no-deploy \
    --config deploy/fly/fly.frontend.toml \
    --dockerfile frontend/Dockerfile.prod \
    --name klc-frontend \
    --region iad \
    --copy-config

flyctl secrets set --app klc-frontend \
    BACKEND_UPSTREAM='http://klc-backend.internal:8000' \
    API_BASE='https://klc-backend.fly.dev' \
    WS_BASE='wss://klc-backend.fly.dev'

flyctl deploy --config deploy/fly/fly.frontend.toml \
    --dockerfile frontend/Dockerfile.prod
```

`klc-backend.internal` is Fly's private 6PN DNS name — no public traffic
is involved when nginx proxies `/api/`.

## 7. Add a custom domain (optional)

```bash
flyctl certs add app.example.com --app klc-frontend
flyctl certs show app.example.com --app klc-frontend
# Add the displayed DNS records at your registrar.
```

Then update the backend `ALLOWED_ORIGINS` to include the new origin and
the frontend `API_BASE` / `WS_BASE` to use the new hostname.

## 8. Smoke test

```bash
curl -fsS https://klc-frontend.fly.dev/             # serves index.html
curl -fsS https://klc-backend.fly.dev/api/health    # {"status":"ok","env":"prod"}
```

Then walk Parent signup → child create → kid URL → chat in a real
browser. Watch logs with `flyctl logs -a klc-backend` in another tab.

## Cost ballpark (monthly, May 2026 pricing)

- 1× backend `shared-cpu-1x@1024` machine: ~$5–7
- 1× frontend `shared-cpu-1x@256` machine (auto-stop): ~$1–2
- 1× managed Postgres `shared-cpu-1x` + 10 GB disk: ~$5
- 1× 3 GB volume on backend: ~$0.45
- Egress: well within the free tier at this scale.

**Total: ~$12–15/mo** for the documented hobbyist target.

## Operations

- `flyctl logs -a klc-backend` — tail logs.
- `flyctl ssh console -a klc-backend` — exec into the running machine.
- `flyctl postgres connect -a klc-pg` — psql to the managed PG.
- `flyctl scale memory 2048 -a klc-backend` — bump RAM if Gemini buffers
  pile up.
- `flyctl secrets unset KEY -a klc-backend` — remove a secret.

## Rollback

```bash
flyctl releases --app klc-backend          # find the previous release id
flyctl deploy --image registry.fly.io/klc-backend:deployment-XXXX --app klc-backend
```

Your last 5 release images are kept in `registry.fly.io` automatically.
