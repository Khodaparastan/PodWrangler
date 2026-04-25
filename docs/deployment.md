# PodWrangler — Deployment & Packaging Reference

> **Version:** 0.1.0 · **Python:** ≥ 3.13 · **Runtime deps:** see `pyproject.toml`

---

## Table of Contents

1. [Overview](#1-overview)
2. [Packaging](#2-packaging)
3. [Environment Variables](#3-environment-variables)
4. [Local Development](#4-local-development)
5. [Docker — SQLite](#5-docker--sqlite)
6. [Docker — PostgreSQL](#6-docker--postgresql)
7. [Systemd Service](#7-systemd-service)
8. [Kubernetes](#8-kubernetes)
9. [Reverse Proxy (nginx)](#9-reverse-proxy-nginx)
10. [Database Backends](#10-database-backends)
11. [Health Checks](#11-health-checks)
12. [Deployment Checklist](#12-deployment-checklist)

---

## 1. Overview

PodWrangler ships three deployable layers:

| Layer            | Entry point            | Description                               |
|------------------|------------------------|-------------------------------------------|
| **Core library** | `import podwrangler`   | Async Python library; no server process   |
| **REST API**     | `uvicorn api.main:app` | FastAPI service; requires a database      |
| **CLI**          | `podwrangler` script   | Thin HTTP client; points at a running API |

All three layers are distributed from the same repository and `pyproject.toml`. The REST
API is the only component that needs to be deployed as a long-running process.

> **Note:** The module-level `app` object in `api.main` calls `create_app()` on import.
> Use `api.main:app` (not `--factory`) with uvicorn/gunicorn.

```
┌─────────────────────────────────────────────────────┐
│  Clients                                            │
│  ┌──────────┐   ┌──────────────┐                   │
│  │  CLI     │   │  HTTP client │                   │
│  └────┬─────┘   └──────┬───────┘                   │
│       │  HTTP           │  HTTP                     │
│  ┌────▼─────────────────▼───────┐                  │
│  │        REST API (FastAPI)    │                  │
│  │        uvicorn / gunicorn    │                  │
│  └────────────────┬─────────────┘                  │
│                   │ SQLAlchemy async                │
│       ┌───────────┴───────────┐                    │
│       │  SQLite  │ PostgreSQL │                    │
│       └───────────────────────┘                    │
└─────────────────────────────────────────────────────┘
```

---

## 2. Packaging

### Build a wheel

```bash
pip install build
python -m build          # produces dist/podwrangler-0.1.0-py3-none-any.whl
```

### Install from wheel

```bash
pip install dist/podwrangler-0.1.0-py3-none-any.whl
```

### Install from source (development)

```bash
# Using Poetry
poetry install

# Using pip (editable)
pip install -e ".[dev]"
```

### Export a plain requirements file

```bash
poetry export --without dev --without-hashes -f requirements.txt -o requirements.txt
```

This file is used by the Docker build stage to install dependencies without Poetry in
the runtime image.

---

## 3. Environment Variables

All configuration is read from environment variables with the `PODWRANGLER_` prefix (or
a `.env` file via `pydantic-settings`). The `Settings` class in `api.config` is the
single source of truth.

### Server

| Variable            | Default   | Description           |
|---------------------|-----------|-----------------------|
| `PODWRANGLER_HOST`  | `0.0.0.0` | Bind host for uvicorn |
| `PODWRANGLER_PORT`  | `8080`    | Bind port for uvicorn |
| `PODWRANGLER_DEBUG` | `false`   | Enable debug mode     |

### Database

| Variable                     | Default                                | Description                                        |
|------------------------------|----------------------------------------|----------------------------------------------------|
| `PODWRANGLER_DATABASE_URL`   | `sqlite+aiosqlite:///./podwrangler.db` | SQLAlchemy async database URL                      |
| `PODWRANGLER_DATABASE_ECHO`  | `false`                                | Echo SQL statements to logs                        |
| `PODWRANGLER_ENCRYPTION_KEY` | _(empty)_                              | Fernet key for encrypting sensitive fields at rest |

### Authentication

| Variable                      | Default   | Description                                             |
|-------------------------------|-----------|---------------------------------------------------------|
| `PODWRANGLER_AUTH_ENABLED`    | `true`    | Enable API key authentication                           |
| `PODWRANGLER_API_KEYS`        | _(empty)_ | Comma-separated list of valid API keys (bootstrap keys) |
| `PODWRANGLER_KEY_CACHE_TTL_S` | `60.0`    | Seconds to cache API key lookups                        |

### Session Pool

| Variable                                  | Default | Description                                    |
|-------------------------------------------|---------|------------------------------------------------|
| `PODWRANGLER_SESSION_IDLE_TIMEOUT_S`      | `300.0` | Idle timeout before session eviction (seconds) |
| `PODWRANGLER_SESSION_CONNECT_TIMEOUT_S`   | `15.0`  | WebSocket connect timeout (seconds)            |
| `PODWRANGLER_SESSION_AUTO_RECONNECT`      | `true`  | Auto-reconnect on connection loss              |
| `PODWRANGLER_SESSION_INSECURE_TLS`        | `false` | Skip TLS certificate verification              |
| `PODWRANGLER_SESSION_EVICTION_INTERVAL_S` | `60.0`  | How often the evictor runs (seconds)           |

### Execution

| Variable                                | Default | Description                                |
|-----------------------------------------|---------|--------------------------------------------|
| `PODWRANGLER_DEFAULT_COMMAND_TIMEOUT_S` | `30.0`  | Default command execution timeout          |
| `PODWRANGLER_MAX_COMMAND_TIMEOUT_S`     | `300.0` | Maximum allowed command timeout            |
| `PODWRANGLER_MAX_BATCH_SIZE`            | `50`    | Maximum commands per batch request (1–500) |

### PlainTTY Provider

| Variable                                | Default | Description                                       |
|-----------------------------------------|---------|---------------------------------------------------|
| `PODWRANGLER_PLAINTTY_DEFAULT_COLS`     | `220`   | Default terminal columns for PlainTTY connections |
| `PODWRANGLER_PLAINTTY_BANNER_TIMEOUT_S` | `0.5`   | Seconds to wait for banner text after connect     |

### Audit

| Variable                                 | Default | Description                           |
|------------------------------------------|---------|---------------------------------------|
| `PODWRANGLER_AUDIT_LOG_ENABLED`          | `true`  | Enable audit logging to database      |
| `PODWRANGLER_AUDIT_LOG_STORE_OUTPUT`     | `true`  | Store command output in audit records |
| `PODWRANGLER_AUDIT_LOG_MAX_OUTPUT_CHARS` | `4096`  | Truncate stored output at this length |

### Logging

| Variable                | Default | Description                                                 |
|-------------------------|---------|-------------------------------------------------------------|
| `PODWRANGLER_LOG_LEVEL` | `INFO`  | Log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |
| `PODWRANGLER_LOG_JSON`  | `false` | Emit structured JSON logs                                   |

### CORS

| Variable                             | Default | Description                        |
|--------------------------------------|---------|------------------------------------|
| `PODWRANGLER_CORS_ORIGINS`           | `*`     | Comma-separated allowed origins    |
| `PODWRANGLER_CORS_ALLOW_CREDENTIALS` | `false` | Allow credentials in CORS requests |

### CLI-only

| Variable              | Default                 | Description                              |
|-----------------------|-------------------------|------------------------------------------|
| `PODWRANGLER_API_URL` | `http://127.0.0.1:8080` | Base URL of the API (used by CLI client) |
| `PODWRANGLER_API_KEY` | _(none)_                | Bearer token sent by the CLI             |

### Database URL formats

| Backend           | URL format                                                |
|-------------------|-----------------------------------------------------------|
| SQLite (relative) | `sqlite+aiosqlite:///./podwrangler.db`                    |
| SQLite (absolute) | `sqlite+aiosqlite:////var/lib/podwrangler/podwrangler.db` |
| PostgreSQL        | `postgresql+asyncpg://user:pass@host:5432/dbname`         |

> **Common mistake:** Setting `DATABASE_URL` instead of `PODWRANGLER_DATABASE_URL`. The
`Settings` validator detects unprefixed known variables and prints a warning on startup.

---

## 4. Local Development

All packages live under `src/` (PEP 517 src layout). Set `PYTHONPATH=src` when running
outside an installed environment, or use the provided `Makefile` targets which handle
this automatically.

```bash
# 1. Install all dependencies
poetry install
# or: make install

# 2. Start the API with auto-reload (SQLite)
PYTHONPATH=src uvicorn api.main:app --reload --port 8080
# or: make serve

# 3. Use the CLI against a running API
podwrangler health
# or: make cli ARGS="health"

# 4. Interactive API docs
open http://127.0.0.1:8080/docs

# 5. Run tests
make test

# 6. All quality checks (lint + format + typecheck)
make check
```

Run `make help` to see all available targets.

---

## 5. Docker — SQLite

The repository includes a two-stage `Dockerfile` that produces a minimal runtime image.

### Build

```bash
docker build -t podwrangler:latest .
# or: make docker-build
```

### Run

```bash
docker run -d \
  --name podwrangler-api \
  -p 8080:8080 \
  -v podwrangler_data:/data \
  podwrangler:latest
```

The SQLite database is stored at `/data/podwrangler.db` inside the container. Mount a
volume at `/data` for persistence across container restarts.

### Docker Compose (SQLite)

```bash
docker compose up -d
# or: make docker-run
```

Uses `docker-compose.yml` at the project root. The named volume `podwrangler_data`
persists the database.

```
docker-compose.yml
├── service: api          ← podwrangler:latest (port 8080)
└── volume:  podwrangler_data → /data
```

---

## 6. Docker — PostgreSQL

```bash
# Create or edit the .env file with your credentials
cat > .env <<EOF
POSTGRES_USER=podwrangler
POSTGRES_PASSWORD=supersecret
POSTGRES_DB=podwrangler
PODWRANGLER_API_KEYS=your-bootstrap-key
EOF

docker compose -f docker-compose.postgres.yml up -d
# or: make docker-run-pg
```

The `api` service waits for the `db` service health-check before starting (
`depends_on: condition: service_healthy`).

```
docker-compose.postgres.yml
├── service: db   ← postgres:16-alpine  (volume: pg_data)
└── service: api  ← podwrangler:latest  (depends_on: db, port 8080)
```

### Environment overrides via `.env`

```dotenv
POSTGRES_USER=podwrangler
POSTGRES_PASSWORD=supersecret
POSTGRES_DB=podwrangler
PODWRANGLER_API_KEYS=key1,key2
PODWRANGLER_ENCRYPTION_KEY=your-fernet-key
```

---

## 7. Systemd Service

Use this method to run the API as a managed system service on a Linux host.

### Setup

```bash
# 1. Create system user and directories
sudo useradd --system --no-create-home --shell /usr/sbin/nologin podwrangler
sudo mkdir -p /opt/podwrangler /var/lib/podwrangler /etc/podwrangler
sudo chown podwrangler:podwrangler /var/lib/podwrangler

# 2. Deploy application
sudo cp -r . /opt/podwrangler
cd /opt/podwrangler && sudo python3 -m venv .venv
sudo .venv/bin/pip install -r requirements.txt

# 3. Create secrets file
sudo tee /etc/podwrangler/env > /dev/null <<EOF
PODWRANGLER_DATABASE_URL=sqlite+aiosqlite:////var/lib/podwrangler/podwrangler.db
PODWRANGLER_API_KEYS=your-bootstrap-key
PODWRANGLER_ENCRYPTION_KEY=your-fernet-key
EOF
sudo chmod 600 /etc/podwrangler/env

# 4. Install and enable the service
sudo cp deploy/systemd/podwrangler.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now podwrangler
```

### Management

```bash
sudo systemctl status  podwrangler
sudo systemctl restart podwrangler
sudo journalctl -u podwrangler -f      # follow logs
```

### Systemd unit highlights

| Directive                | Value                  | Purpose                                        |
|--------------------------|------------------------|------------------------------------------------|
| `EnvironmentFile`        | `/etc/podwrangler/env` | Load secrets without exposing them in the unit |
| `Environment=PYTHONPATH` | `/opt/podwrangler/src` | Ensures `api.main` is importable               |
| `Restart`                | `on-failure`           | Auto-restart on crash                          |
| `NoNewPrivileges`        | `true`                 | Prevent privilege escalation                   |
| `ProtectSystem`          | `strict`               | Read-only filesystem except `ReadWritePaths`   |
| `ReadWritePaths`         | `/var/lib/podwrangler` | Only the data directory is writable            |

---

## 8. Kubernetes

All manifests live under `deploy/kubernetes/`. Apply them in order:

```bash
kubectl apply -f deploy/kubernetes/namespace.yaml
kubectl apply -f deploy/kubernetes/configmap.yaml
kubectl apply -f deploy/kubernetes/secret.yaml       # edit credentials first!
kubectl apply -f deploy/kubernetes/pvc.yaml
kubectl apply -f deploy/kubernetes/deployment.yaml
kubectl apply -f deploy/kubernetes/service.yaml
kubectl apply -f deploy/kubernetes/ingress.yaml      # edit domain first!
```

Or apply the whole directory at once:

```bash
kubectl apply -f deploy/kubernetes/
```

### Manifest overview

| File              | Kind                    | Description                                                                                             |
|-------------------|-------------------------|---------------------------------------------------------------------------------------------------------|
| `namespace.yaml`  | `Namespace`             | Isolates all resources under `podwrangler`                                                              |
| `configmap.yaml`  | `ConfigMap`             | Non-secret env vars (`HOST`, `PORT`, `LOG_LEVEL`, SQLite URL)                                           |
| `secret.yaml`     | `Secret`                | PostgreSQL `DATABASE_URL` (edit before applying)                                                        |
| `pvc.yaml`        | `PersistentVolumeClaim` | 1 Gi volume for SQLite data                                                                             |
| `deployment.yaml` | `Deployment`            | 1 replica (SQLite default), liveness (`/health/live`) + readiness (`/health/ready`) probes on port 8080 |
| `service.yaml`    | `Service`               | `ClusterIP` on port 80 → container 8080                                                                 |
| `ingress.yaml`    | `Ingress`               | nginx ingress; TLS via cert-manager (optional)                                                          |

### Switch to PostgreSQL

1. Edit `deploy/kubernetes/secret.yaml` with your real connection string.
2. In `deploy/kubernetes/deployment.yaml`, uncomment the `secretRef` block under
   `envFrom`.
3. Increase replicas as needed (PostgreSQL supports concurrent connections).
4. Re-apply:

```bash
kubectl apply -f deploy/kubernetes/secret.yaml
kubectl apply -f deploy/kubernetes/deployment.yaml
```

### Scaling

```bash
kubectl -n podwrangler scale deployment podwrangler-api --replicas=4
```

> **⚠ SQLite limitation:** The default deployment uses SQLite with a `ReadWriteOnce`
> PVC. Multiple replicas will cause file-locking conflicts. Switch to PostgreSQL before
> scaling beyond 1 replica.

---

## 9. Reverse Proxy (nginx)

Place the API behind nginx for TLS termination and path-based routing.

```nginx
upstream podwrangler {
    server 127.0.0.1:8080;
}

server {
    listen 443 ssl http2;
    server_name podwrangler.example.com;

    ssl_certificate     /etc/letsencrypt/live/podwrangler.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/podwrangler.example.com/privkey.pem;

    location / {
        proxy_pass         http://podwrangler;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Real-IP         $remote_addr;
        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 60s;

        # WebSocket support (for /v1/exec/*/stream and /v1/exec/*/proxy)
        proxy_http_version 1.1;
        proxy_set_header   Upgrade    $http_upgrade;
        proxy_set_header   Connection "upgrade";
    }
}

server {
    listen 80;
    server_name podwrangler.example.com;
    return 301 https://$host$request_uri;
}
```

---

## 10. Database Backends

### SQLite (default)

- Zero configuration; suitable for single-instance deployments and development.
- Database file path is controlled by `PODWRANGLER_DATABASE_URL`.
- **Not suitable** for multi-replica deployments (file locking conflicts).

### PostgreSQL

- Recommended for production and multi-replica deployments.
- Requires `asyncpg` driver (included in default dependencies).
- Connection pool is managed by SQLAlchemy async engine.

```bash
# Create database and user (example)
psql -U postgres <<SQL
CREATE USER podwrangler WITH PASSWORD 'supersecret';
CREATE DATABASE podwrangler OWNER podwrangler;
SQL

# Set the URL and start
export PODWRANGLER_DATABASE_URL=postgresql+asyncpg://podwrangler:supersecret@localhost:5432/podwrangler
PYTHONPATH=src uvicorn api.main:app --port 8080
```

### Schema initialisation

Tables are created automatically on startup via
`SQLAlchemy Base.metadata.create_all()` (called in the FastAPI lifespan handler). For
production schema migrations use [Alembic](https://alembic.sqlalchemy.org/):

```bash
pip install alembic
alembic init migrations
# Configure alembic.ini to use PODWRANGLER_DATABASE_URL
alembic revision --autogenerate -m "initial"
alembic upgrade head
```

---

## 11. Health Checks

The API exposes three health endpoints under the `/health` prefix:

| Endpoint            | Purpose                                  | Response                             |
|---------------------|------------------------------------------|--------------------------------------|
| `GET /health/live`  | Liveness probe — is the process running? | `200 {"status": "ok"}`               |
| `GET /health/ready` | Readiness probe — is the DB reachable?   | `200 {"status": "ok"}` or `503`      |
| `GET /health/stats` | Detailed service statistics              | `200 {providers, pods, sessions, …}` |

### Health check by deployment method

| Method     | Probe     | Command / Config                                                                                     |
|------------|-----------|------------------------------------------------------------------------------------------------------|
| Docker     | Liveness  | `CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health/live')"` |
| Kubernetes | Liveness  | `httpGet: path: /health/live port: 8080`                                                             |
| Kubernetes | Readiness | `httpGet: path: /health/ready port: 8080`                                                            |
| CLI        | —         | `podwrangler health` / `podwrangler ready` / `podwrangler stats`                                     |
| curl       | —         | `curl -sf http://localhost:8080/health/live`                                                         |

---

## 12. Deployment Checklist

### Before deploying to production

- [ ] Set a strong `POSTGRES_PASSWORD` (or use a secrets manager).
- [ ] Replace `changeme` in all example configs.
- [ ] Set `PODWRANGLER_ENCRYPTION_KEY` to a valid Fernet key for at-rest encryption of
  sensitive fields.
- [ ] Set `PODWRANGLER_API_KEYS` with at least one bootstrap API key.
- [ ] Replace `podwrangler.example.com` in `ingress.yaml` with your real domain.
- [ ] Enable TLS (cert-manager annotation in `ingress.yaml` or nginx SSL config).
- [ ] Mount `/data` (SQLite) or configure PostgreSQL before first start.
- [ ] Verify health endpoint responds: `curl -sf http://HOST:8080/health/live`.
- [ ] For Kubernetes multi-replica: switch to PostgreSQL and remove the PVC dependency.
- [ ] Review `PODWRANGLER_LOG_LEVEL` and `PODWRANGLER_LOG_JSON` for your logging
  infrastructure.

### File layout

```
deploy/
├── kubernetes/
│   ├── namespace.yaml
│   ├── configmap.yaml
│   ├── secret.yaml          ← edit credentials before applying
│   ├── pvc.yaml
│   ├── deployment.yaml
│   ├── service.yaml
│   └── ingress.yaml         ← edit domain before applying
└── systemd/
    └── podwrangler.service

Dockerfile
docker-compose.yml           ← SQLite, single container
docker-compose.postgres.yml  ← PostgreSQL, two containers
Makefile                     ← dev/build/deploy shortcuts
```
