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
11. [Health Check](#11-health-check)
12. [Deployment Checklist](#12-deployment-checklist)

---

## 1. Overview

PodWrangler ships three deployable layers:

| Layer | Entry point | Description |
|-------|-------------|-------------|
| **Core library** | `import podwrangler` | Async Python library; no server process |
| **REST API** | `uvicorn api.app:create_app --factory` | FastAPI service; requires a database |
| **CLI** | `podwrangler` script | Thin client; points at a running API |

All three layers are distributed from the same repository and `pyproject.toml`. The REST API is the only component that needs to be deployed as a long-running process.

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

This file is used by the Docker build stage to install dependencies without Poetry in the runtime image.

---

## 3. Environment Variables

All configuration is read from environment variables (or a `.env` file via `pydantic-settings`).

| Variable | Default | Description |
|----------|---------|-------------|
| `PODWRANGLER_DATABASE_URL` | `sqlite+aiosqlite:///./pods.db` | SQLAlchemy async database URL |
| `PODWRANGLER_API_HOST` | `127.0.0.1` | Bind host for uvicorn |
| `PODWRANGLER_API_PORT` | `8000` | Bind port for uvicorn |
| `PODWRANGLER_API_URL` | `http://127.0.0.1:8000` | Base URL used by the CLI |
| `PODWRANGLER_API_KEY` | _(none)_ | Bearer token sent by the CLI (optional) |

### Database URL formats

| Backend | URL format |
|---------|-----------|
| SQLite | `sqlite+aiosqlite:///./pods.db` (relative) |
| SQLite (absolute) | `sqlite+aiosqlite:////var/lib/podwrangler/pods.db` |
| PostgreSQL | `postgresql+asyncpg://user:pass@host:5432/dbname` |

---

## 4. Local Development

All packages live under `src/` (PEP 517 src layout). Set `PYTHONPATH=src` when running outside an installed environment, or use the provided `Makefile` targets which handle this automatically.

```bash
# 1. Install all dependencies
poetry install
# or: make install

# 2. Start the API with auto-reload (SQLite)
PYTHONPATH=src uvicorn api.app:create_app --factory --reload
# or: make serve

# 3. Or use the CLI's embedded server flag
podwrangler --local health
# or: make cli ARGS="--local health"

# 4. Interactive API docs
open http://127.0.0.1:8000/docs

# 5. Run tests
make test

# 6. All quality checks
make check
```

Run `make help` to see all available targets.

---

## 5. Docker — SQLite

The repository includes a two-stage `Dockerfile` that produces a minimal runtime image.

### Build

```bash
docker build -t podwrangler:latest .
```

### Run

```bash
docker run -d \
  --name podwrangler-api \
  -p 8000:8000 \
  -v podwrangler_data:/data \
  podwrangler:latest
```

The SQLite database is stored in the `/data` volume for persistence across container restarts.

### Docker Compose (SQLite)

```bash
docker compose up -d
```

Uses `docker-compose.yml` at the project root. The named volume `podwrangler_data` persists the database.

```
docker-compose.yml
├── service: api          ← podwrangler:latest
└── volume:  podwrangler_data → /data
```

---

## 6. Docker — PostgreSQL

```bash
# Copy and edit the env file
cp .env.example .env      # set POSTGRES_PASSWORD at minimum

docker compose -f docker-compose.postgres.yml up -d
```

The `api` service waits for the `db` service health-check before starting (`depends_on: condition: service_healthy`).

```
docker-compose.postgres.yml
├── service: db   ← postgres:16-alpine  (volume: pg_data)
└── service: api  ← podwrangler:latest  (depends_on: db)
```

### Environment overrides via `.env`

```dotenv
POSTGRES_USER=podwrangler
POSTGRES_PASSWORD=supersecret
POSTGRES_DB=podwrangler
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
cd /opt/podwrangler && sudo python -m venv .venv
sudo PYTHONPATH=/opt/podwrangler/src .venv/bin/pip install -r requirements.txt

# 3. (Optional) Create secrets file
sudo tee /etc/podwrangler/env > /dev/null <<EOF
PODWRANGLER_DATABASE_URL=sqlite+aiosqlite:////var/lib/podwrangler/pods.db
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

| Directive | Value | Purpose |
|-----------|-------|---------|
| `EnvironmentFile` | `/etc/podwrangler/env` | Load secrets without exposing them in the unit |
| `Restart` | `on-failure` | Auto-restart on crash |
| `NoNewPrivileges` | `true` | Prevent privilege escalation |
| `ProtectSystem` | `strict` | Read-only filesystem except `ReadWritePaths` |
| `ReadWritePaths` | `/var/lib/podwrangler` | Only the data directory is writable |

---

## 8. Kubernetes

All manifests live under `deploy/kubernetes/`. Apply them in order:

```bash
kubectl apply -f deploy/kubernetes/namespace.yaml
kubectl apply -f deploy/kubernetes/configmap.yaml
kubectl apply -f deploy/kubernetes/pvc.yaml
kubectl apply -f deploy/kubernetes/deployment.yaml
kubectl apply -f deploy/kubernetes/service.yaml
kubectl apply -f deploy/kubernetes/ingress.yaml
```

Or apply the whole directory at once:

```bash
kubectl apply -f deploy/kubernetes/
```

### Manifest overview

| File | Kind | Description |
|------|------|-------------|
| `namespace.yaml` | `Namespace` | Isolates all resources under `podwrangler` |
| `configmap.yaml` | `ConfigMap` | Non-secret env vars (host, port, SQLite URL) |
| `secret.yaml` | `Secret` | PostgreSQL `DATABASE_URL` (edit before applying) |
| `pvc.yaml` | `PersistentVolumeClaim` | 1 Gi volume for SQLite data |
| `deployment.yaml` | `Deployment` | 2 replicas, liveness + readiness probes |
| `service.yaml` | `Service` | `ClusterIP` on port 80 → container 8000 |
| `ingress.yaml` | `Ingress` | nginx ingress; TLS via cert-manager (optional) |

### Switch to PostgreSQL

1. Edit `deploy/kubernetes/secret.yaml` with your real connection string.
2. In `deploy/kubernetes/deployment.yaml`, uncomment the `secretRef` block under `envFrom`.
3. Re-apply:

```bash
kubectl apply -f deploy/kubernetes/secret.yaml
kubectl apply -f deploy/kubernetes/deployment.yaml
```

### Scaling

```bash
kubectl -n podwrangler scale deployment podwrangler-api --replicas=4
```

> **Note:** When using SQLite with multiple replicas, all pods share the same PVC (`ReadWriteOnce`). For true horizontal scaling use PostgreSQL.

---

## 9. Reverse Proxy (nginx)

Place the API behind nginx for TLS termination and path-based routing.

```nginx
server {
    listen 443 ssl http2;
    server_name podwrangler.example.com;

    ssl_certificate     /etc/letsencrypt/live/podwrangler.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/podwrangler.example.com/privkey.pem;

    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Real-IP         $remote_addr;
        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 60s;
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

# Set the URL
export PODWRANGLER_DATABASE_URL=postgresql+asyncpg://podwrangler:supersecret@localhost:5432/podwrangler
PYTHONPATH=src uvicorn api.app:create_app --factory
```

### Schema migrations

Tables are created automatically on startup via `init_db()` (SQLModel `create_all`). For production schema migrations use [Alembic](https://alembic.sqlalchemy.org/):

```bash
pip install alembic
alembic init migrations
# Configure alembic.ini to use PODWRANGLER_DATABASE_URL
alembic revision --autogenerate -m "initial"
alembic upgrade head
```

---

## 11. Health Check

All deployment methods rely on the `/health` endpoint:

```
GET /health
→ 200 OK  {"status": "ok"}
```

| Method | Health check command |
|--------|---------------------|
| Docker | `CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"` |
| Kubernetes | `httpGet: path: /health port: 8000` |
| CLI | `podwrangler health` |
| curl | `curl -sf http://localhost:8000/health` |

---

## 12. Deployment Checklist

### Before deploying to production

- [ ] Set a strong `POSTGRES_PASSWORD` (or use a secrets manager).
- [ ] Replace `changeme` in all example configs.
- [ ] Replace `podwrangler.example.com` in `ingress.yaml` with your real domain.
- [ ] Enable TLS (cert-manager annotation in `ingress.yaml` or nginx SSL config).
- [ ] Set `PODWRANGLER_API_KEY` if you want Bearer-token auth on the API.
- [ ] Mount `/data` (SQLite) or configure PostgreSQL before first start.
- [ ] Verify health endpoint responds after deployment.
- [ ] For Kubernetes multi-replica: switch to PostgreSQL and remove the PVC dependency.

### File layout after deployment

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
```
