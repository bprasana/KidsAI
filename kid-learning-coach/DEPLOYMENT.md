# Kid Learning Coach — Deployment Guide

> **Status:** production Dockerfiles + compose are shipped and verified to
> build locally. Cloud configs for Fly.io, Render, and Google Cloud Run
> live under `deploy/`. No live cloud deploy has been run; this document
> is the deploy-day playbook.

---

## 1. Workload constraints (deployment-relevant)

These are the constraints that drive every platform decision below.
Read them once before you click "Deploy".

- **Long-lived WebSockets.** The kid chat (`/api/chat/ws`) and the
  parent live mirror are full-duplex bearer-subprotocol-authenticated
  WebSockets that stay open for the entire kid session
  (`MAX_TOTAL_SESSION_MINUTES`, default 90 min). This rules out
  platforms that aggressively cut idle TCP, including Cloudflare
  Workers without paid Durable Objects, Vercel serverless functions,
  and Cloud Run **without** `sessionAffinity: true`.
- **Postgres required.** The `parents`, `children`, `child_sessions`,
  `audit_log`, and `otp_challenges` tables drive every flow. We need
  managed Postgres 16 (Fly PG, Render PG, Cloud SQL, Neon, Supabase)
  or a self-hosted instance with daily backups.
- **Stateful in-process caches.** `services.alert_service.LATEST_PARENT_EMAILS`
  + `services.live_session_bus` (parent live mirror) live in process
  memory. The current architecture is **single-instance friendly**
  OR needs sticky sessions; either way you cannot horizontally scale
  the backend until both are migrated to Redis. See §4 for the migration
  checklist. (Already noted in `HANDOFF.md` open issues #1 / #6.)
- **Encrypted-at-rest filesystem for `vault/` + `data/`.** Per-child
  encrypted wikis and the server vault sit on disk. Cloud Run's
  ephemeral `/tmp` will lose them on every revision restart. You need
  either a persistent volume (Fly Volume, Render Disk) or to migrate
  to S3/GCS with envelope encryption (deferred — see §4).
- **SMTP outbound on port 587 (Gmail).** OTP delivery uses
  `aiosmtplib` to Gmail. The egress IP must be allowed to reach
  `smtp.gmail.com:587`. All three recommended platforms allow this
  by default; AWS Lambda does not.
- **Secrets management.** `SERVER_KEK_BASE64` is irreplaceable: losing
  it bricks every encrypted parent vault. `JWT_SECRET`,
  `CHILD_LINK_SECRET`, `GEMINI_API_KEY`, `SMTP_PASSWORD` are all
  per-environment. Use the platform's secrets manager — never bake
  these into the image.
- **HTTPS-only cookies + SameSite=Lax.** The `klc_device` HttpOnly
  cookie that dedupes a same-browser kid session needs TLS termination
  at the edge. Every recommended platform issues a Let's Encrypt cert
  for free.
- **Cost target:** hobbyist / small-pilot scale, < 100 daily active
  families. Anything that costs more than $25/mo at this scale is
  out of scope.

---

## 2. Platform comparison (top 3 + honourable mentions)

### Top recommendation: **Fly.io** (~$12–15/mo)

| | Fly.io |
|---|---|
| WebSockets | Native, no tuning |
| Postgres | `flyctl postgres create` ($5–10/mo) |
| Sticky sessions | Single-machine (`min=max=1`) — implicitly sticky |
| Filesystem | Fly Volumes — durable across restarts |
| Secrets | `flyctl secrets set` |
| TLS | Automatic per app + per custom domain |
| Cold start | ~0 (machines stay warm by default) |
| 60-min connection cap | None |
| Deploy ergonomics | `flyctl deploy` from laptop, single command |

Fly.io fits this workload like a glove: WebSockets work, Postgres is
cheap, the Fly Volume gives durable storage without rewriting `vault/`
code, and `min=max=1` machines make the in-process pubsub work without
sticky-session config. The fly.toml files in `deploy/fly/` are
production-ready; `deploy/fly/README.md` walks you through every command.

### Strong alternative: **Render** (~$22/mo)

| | Render |
|---|---|
| WebSockets | Native on Web Service |
| Postgres | Free tier (90 days) → $7/mo |
| Sticky sessions | Single-instance (`numInstances: 1`) |
| Filesystem | Persistent Disk attached to service |
| Secrets | Dashboard / `render env set` |
| TLS | Automatic per service + per custom domain |
| Cold start | None on Starter; free tier sleeps |
| Blueprint support | `render.yaml` provisions everything in one go |
| Deploy ergonomics | Push to git → auto-deploy |

Render is the easiest to operate if you don't already use Fly. The
blueprint at `deploy/render/render.yaml` provisions all 3 resources in
one go. Slightly more expensive than Fly, but the developer experience
is even simpler.

### Viable but more complex: **Google Cloud Run** (~$26–30/mo)

| | Cloud Run |
|---|---|
| WebSockets | Requires `run.googleapis.com/sessionAffinity: "true"` |
| Postgres | Cloud SQL `db-f1-micro` (~$10/mo) |
| Sticky sessions | Best-effort with the annotation; no guarantee |
| Filesystem | `tmpfs` only — `vault/` lost on every restart |
| Secrets | Secret Manager |
| TLS | Google Frontend, automatic |
| Cold start | ~1s with startup boost |
| 60-min connection cap | **Hard limit** on a single WS |
| Deploy ergonomics | Cloud Build + `gcloud run services replace` |

Cloud Run is **viable but more complex**. The 60-min connection cap is
fine for `MAX_TOTAL_SESSION_MINUTES=90` only because the parent live
mirror's reconnect logic kicks in, but it will produce noticeable
disconnects right at the 60-min mark. The `tmpfs`-only filesystem is a
**blocker** for keeping `vault/`; you must migrate to GCS-backed
encrypted storage before going prod-grade. The configs in
`deploy/cloudrun/` are starter material — review the README carefully.

### Honourable mentions

- **AWS ECS Fargate.** Comparable to Cloud Run on capability (sticky
  sessions via target group attribute, EFS for persistent storage),
  but higher operational overhead — you also have to manage VPC,
  ALB, target groups, and IAM. No advantage over Fly at this scale.
- **Railway.** Good developer experience, similar shape to Render, but
  Postgres pricing is per-GB-hour and the WebSocket support has had
  reliability complaints in 2025. Pass.
- **Azure Container Apps.** Functionally equivalent to Cloud Run; the
  Azure ecosystem is overkill for a single-tenant family pilot.

---

## 3. First-deploy checklist

Run through this in order on deploy day. The whole list takes ~30 min
on Fly.io if you've already got an account.

- [ ] **Generate `SERVER_KEK_BASE64`** with
      `python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"`.
      **Back this up offline (1Password / Bitwarden / paper safe).
      Losing it = unrecoverable parent vaults.**
- [ ] **Generate `JWT_SECRET`** with
      `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- [ ] **Generate `CHILD_LINK_SECRET`** with the same command.
- [ ] **Provision a Gmail App Password** (Google Account → Security →
      2-Step Verification → App passwords). Note: for a real launch we
      strongly recommend migrating to **Postmark** ($15/mo for 10k
      emails) or **SendGrid** (free tier 100/day) — Gmail will rate-limit
      and silently bin OTP emails once you cross ~100/day. The wire
      protocol is identical (`SMTP_HOST`/`SMTP_PORT`/`SMTP_USERNAME`/
      `SMTP_PASSWORD`); only the credentials change.
- [ ] **Pick a platform** (Fly recommended) and follow the README at
      `deploy/<platform>/README.md`.
- [ ] **Configure DNS + TLS.** Fly issues a `<app>.fly.dev` cert; for a
      custom domain run `flyctl certs add app.example.com` (or the
      equivalent on Render / Cloud Run). Update the backend's
      `ALLOWED_ORIGINS` and the frontend's `API_BASE`/`WS_BASE` to the
      final hostname.
- [ ] **Run smoke tests:**
      ```bash
      curl -fsS https://<frontend>/                  # serves index.html
      curl -fsS https://<backend>/api/health         # {"status":"ok","env":"prod"}
      ```
- [ ] **Walk the parent flow in a real browser:** signup → passphrase →
      OTP → kid creation → 30-day grant.
- [ ] **Walk the kid flow:** open the kid URL on a brand-new device →
      pending-device approval email arrives at the parent's inbox →
      verify-OTP → kid chat works against real Gemini.
- [ ] **Capture the operator's parent UUID** from
      `flyctl postgres connect -a klc-pg` (or equivalent) →
      `SELECT id FROM parents LIMIT 1;` → set `ADMIN_PARENT_IDS` to
      that UUID and redeploy. Without this, every `/api/admin/*`
      endpoint returns 403 in prod.

---

## 4. What to harden BEFORE scaling beyond ~100 daily active families

These are the known-deferred items. Each is currently single-instance
safe; adding a second backend pod without these fixes will silently
break flows.

1. **Move `LATEST_PARENT_EMAILS` to Postgres.** Already noted in
   `HANDOFF.md` open issues #1 / #6 / #11. The cleanest fix is a
   `parents.alerts_email` column populated at signup. After this, the
   new-device OTP delivery no longer depends on whether the cache
   survived a backend restart, and horizontal scaling stops dropping
   emails.
2. **Move orchestrator session state + live-mirror pubsub to Redis.**
   `services/live_session_bus.py` is intentionally a small interface;
   swapping in Redis pub/sub is a one-day job. Once done, multiple
   backend pods can share parent-live-mirror traffic without sticky
   sessions, and `numInstances` can move past 1.
3. **Move `vault/` to S3/GCS with envelope encryption.** The current
   filesystem layout (`VAULT_DIR=/data/app/vault`) maps cleanly onto
   an `s3://klc-vault/<parent_id>/<child_id>/...` key prefix with
   `Object Lock + KMS` for at-rest. This unblocks Cloud Run /
   Fargate / any FaaS-style deploy.
4. **Ship structured logs to a sink.** `utils/logger.py` emits
   line-delimited JSON; pipe them to Loki / CloudWatch Logs /
   Stackdriver / Datadog. The current Fly + Render setups capture
   stdout to their dashboards, which is acceptable for a pilot but
   cannot be queried offline.
5. **Export Prometheus-format metrics.** `/api/admin/metrics` exists
   but emits a JSON envelope, not Prom format. Add a
   `/metrics` route mounted with `prometheus_fastapi_instrumentator`
   (one extra dep) so a CloudWatch / Grafana / Datadog scraper can
   chart latency + error rate without polling-and-parsing.
6. **Configure horizontal pod autoscaling.** Once #1, #2, #3 are
   shipped: bump `maxScale` (Cloud Run) / `numInstances` (Render) /
   set `min_machines_running > 1` (Fly) and wire CPU/RPS-based
   scaling. Until then, keep it pinned at 1.

---

## 5. Recommendation for "deploy this weekend"

> **Fly.io.** It's the only platform on the list that natively handles
> long-lived WebSockets without per-platform tuning, gives you a
> persistent volume for the encrypted `vault/`, and stays under $15/mo
> at the documented hobbyist scale.

Step-by-step: open `deploy/fly/README.md`, run the eight commands in
sequence, and you'll have a live kid-learning-coach.fly.dev URL inside
30 minutes.

---

## 6. Known hard-coded localhost references

The following call sites still hard-code `localhost` and will silently
do the wrong thing in prod unless `ALLOWED_ORIGINS` is set correctly.
They are NOT bugs that block deploy — they all read from
`settings.cors_origins[0]` first and fall back to `http://localhost:5173`
only when the env var is empty — but they're worth knowing about:

- `backend/utils/config.py` — `allowed_origins`, `database_url`,
  `alembic_database_url` defaults are all `localhost`. Override every
  one in prod via env vars.
- `backend/routes/dashboard_routes.py:60` — `_build_link_url` uses
  `settings.cors_origins[0]` to build the kid URL emailed to parents.
  If `ALLOWED_ORIGINS` is unset, kids would get
  `http://localhost:5173/kid/...` URLs in their parent's inbox. Always
  set `ALLOWED_ORIGINS` to the public frontend URL in prod.
- `backend/services/alert_service.py:125` — same pattern for the
  weekly-report URL embedded in alert emails. Same mitigation.

If we later support multiple frontend origins (e.g. a marketing site +
the app), this `cors_origins[0]` shortcut will pick the wrong one. The
right fix is a dedicated `PUBLIC_APP_URL` setting, but it's deferred
until we have a real second origin.
