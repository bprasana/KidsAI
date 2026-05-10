# Google Cloud Run deploy guide

Cloud Run is **viable but more complex** than Fly.io or Render for this
workload. The tradeoffs:

- **Pros:** scale-to-zero saves money when nobody's online; managed TLS;
  GCP-native logging + tracing; Cloud SQL is rock-solid.
- **Cons:** WebSockets need explicit `sessionAffinity` and have a hard
  60-min connection cap; Cloud SQL Postgres's "smallest" `db-f1-micro`
  costs ~$10/mo (more than Fly's PG); two-step deploy (build push +
  service replace) means a CI/CD pipeline is borderline mandatory; the
  in-process `LATEST_PARENT_EMAILS` / live-mirror caches mean we MUST
  pin `minScale=maxScale=1` until those are migrated to Redis (Memorystore
  is another $50+/mo).

Pick this only if you already live in GCP. For most users, Fly.io is the
simpler choice.

## Prerequisites

```bash
gcloud auth login
gcloud config set project PROJECT_ID
gcloud services enable \
    run.googleapis.com \
    artifactregistry.googleapis.com \
    sqladmin.googleapis.com \
    secretmanager.googleapis.com
```

## 1. Generate secrets locally + push to Secret Manager

```bash
KEK=$(python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())")
JWT=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
LINK=$(python -c "import secrets; print(secrets.token_urlsafe(48))")

# Save KEK offline FIRST.
echo -n "${KEK}" | gcloud secrets create klc-server-kek --data-file=-
echo -n "${JWT}" | gcloud secrets create klc-jwt-secret --data-file=-
echo -n "${LINK}" | gcloud secrets create klc-child-link-secret --data-file=-

read -rs -p 'GEMINI_API_KEY: ' GEMINI; echo
echo -n "${GEMINI}" | gcloud secrets create klc-gemini-api-key --data-file=-

read -rs -p 'SMTP_USERNAME: ' SMTPU; echo
echo -n "${SMTPU}" | gcloud secrets create klc-smtp-username --data-file=-
read -rs -p 'SMTP_PASSWORD: ' SMTPP; echo
echo -n "${SMTPP}" | gcloud secrets create klc-smtp-password --data-file=-
echo -n 'Kid Learning Coach <you@gmail.com>' | gcloud secrets create klc-smtp-from --data-file=-

# Empty placeholder; populate after the first parent signup.
echo -n '' | gcloud secrets create klc-admin-parent-ids --data-file=-
```

## 2. Provision Cloud SQL Postgres

```bash
gcloud sql instances create klc-pg \
    --database-version=POSTGRES_16 \
    --tier=db-f1-micro \
    --region=us-central1 \
    --root-password='change-this'
gcloud sql databases create klc --instance=klc-pg
gcloud sql users create klc --instance=klc-pg --password='change-this-too'
```

The Cloud SQL Auth Proxy is wired into Cloud Run via the
`run.googleapis.com/cloudsql-instances` annotation in
`backend.service.yaml`. Edit that annotation + the `DATABASE_URL`
defaults to use your real `PROJECT_ID:REGION:INSTANCE` triple.

## 3. Create a service account + grant permissions

```bash
gcloud iam service-accounts create klc-backend \
    --display-name='Kid Learning Coach backend'

SA="klc-backend@PROJECT_ID.iam.gserviceaccount.com"

gcloud projects add-iam-policy-binding PROJECT_ID \
    --member="serviceAccount:${SA}" --role=roles/cloudsql.client
gcloud projects add-iam-policy-binding PROJECT_ID \
    --member="serviceAccount:${SA}" --role=roles/secretmanager.secretAccessor
gcloud projects add-iam-policy-binding PROJECT_ID \
    --member="serviceAccount:${SA}" --role=roles/logging.logWriter
```

## 4. Build + push images via Cloud Build

```bash
gcloud artifacts repositories create klc \
    --repository-format=docker \
    --location=us-central1

gcloud builds submit ./backend \
    --tag=us-central1-docker.pkg.dev/PROJECT_ID/klc/klc-backend:prod \
    --config=- <<EOF
steps:
  - name: gcr.io/cloud-builders/docker
    args: [build, -f, Dockerfile.prod, -t, us-central1-docker.pkg.dev/PROJECT_ID/klc/klc-backend:prod, .]
images:
  - us-central1-docker.pkg.dev/PROJECT_ID/klc/klc-backend:prod
EOF

gcloud builds submit ./frontend \
    --tag=us-central1-docker.pkg.dev/PROJECT_ID/klc/klc-frontend:prod \
    --config=- <<EOF
steps:
  - name: gcr.io/cloud-builders/docker
    args: [build, -f, Dockerfile.prod, -t, us-central1-docker.pkg.dev/PROJECT_ID/klc/klc-frontend:prod, .]
images:
  - us-central1-docker.pkg.dev/PROJECT_ID/klc/klc-frontend:prod
EOF
```

(Or `docker buildx build --push ...` from your laptop after `gcloud auth
configure-docker us-central1-docker.pkg.dev`.)

## 5. Edit the service YAMLs

Open `backend.service.yaml` and `frontend.service.yaml` in this folder
and replace every `PROJECT_ID`, `REGION`, and `klc-backend-XXXX-uc.a.run.app`
placeholder. Then:

```bash
# Backend first — frontend's env vars depend on the backend's resolved URL.
gcloud run services replace deploy/cloudrun/backend.service.yaml \
    --region=us-central1

# Run migrations once via a one-shot job (Cloud Run startup container
# already does this on every revision boot, but the first deploy needs
# the schema present so the readiness probe doesn't flap):
gcloud run jobs create klc-migrate \
    --image=us-central1-docker.pkg.dev/PROJECT_ID/klc/klc-backend:prod \
    --command=alembic --args=upgrade,head \
    --region=us-central1 \
    --service-account=klc-backend@PROJECT_ID.iam.gserviceaccount.com \
    --set-cloudsql-instances=PROJECT_ID:us-central1:klc-pg \
    --set-secrets=ALEMBIC_DATABASE_URL=klc-db-url:latest,...
gcloud run jobs execute klc-migrate --region=us-central1 --wait

# Then frontend
gcloud run services replace deploy/cloudrun/frontend.service.yaml \
    --region=us-central1
```

## 6. Allow public traffic + smoke test

```bash
gcloud run services add-iam-policy-binding klc-backend \
    --region=us-central1 --member='allUsers' --role='roles/run.invoker'
gcloud run services add-iam-policy-binding klc-frontend \
    --region=us-central1 --member='allUsers' --role='roles/run.invoker'

curl -fsS https://klc-backend-XXXX-uc.a.run.app/api/health
curl -fsS https://klc-frontend-XXXX-uc.a.run.app/
```

## Caveats specific to Cloud Run

- **60-minute hard cap on a single connection.** A WebSocket older than
  60 minutes will be cut. This is fine for the MVP because
  `MAX_TOTAL_SESSION_MINUTES` is shorter, but the parent live-mirror
  socket reconnect logic should keep working through the cut.
- **CPU throttling outside requests.** The backend's APScheduler-driven
  `session_janitor` runs every 60s. With CPU throttling enabled
  (default), the janitor pauses between requests. We disable throttling
  in the manifest (`run.googleapis.com/cpu-throttling: "false"`).
- **Filesystem is `tmpfs` only.** `data/`, `vault/`, and `logs/audit/`
  must move to GCS with envelope encryption before going to production.
  Until then, every Cloud Run revision restart wipes the encrypted
  vaults — kid sessions still work because grants live in Postgres, but
  weekly wikis and audit logs vanish on each redeploy. **This is a
  blocker for prod-grade Cloud Run; see DEPLOYMENT.md.**
- **Session affinity is best-effort.** Even with `sessionAffinity: true`,
  a revision rollout will route subsequent requests to the new
  revision. Pin `minScale=maxScale=1` and accept brief outages during
  deploys until the in-process state is migrated to Redis.

## Cost ballpark

- Cloud Run backend (1 instance, always on): ~$15/mo
- Cloud Run frontend (scale-to-zero, sporadic traffic): ~$0–2/mo
- Cloud SQL `db-f1-micro` + 10 GB SSD: ~$10/mo
- Egress + Secret Manager: <$1/mo at this scale.

**Total: ~$26–30/mo** at the documented hobbyist target. **More
expensive than Fly.io for this workload.**
