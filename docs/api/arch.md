# PodWrangler REST API — Architecture Reference

> **Version:** 0.1.0 · **Python:** ≥ 3.13 · **Framework:** FastAPI + SQLModel · **DB:** SQLite / PostgreSQL

---

## Table of Contents

1. [Overview](#1-overview)
2. [Module Map](#2-module-map)
3. [Dependency Graph](#3-dependency-graph)
4. [Layer Architecture](#4-layer-architecture)
5. [Database Models](#5-database-models)
6. [Request / Response Schemas](#6-request--response-schemas)
7. [Service Layer](#7-service-layer)
8. [Router Layer](#8-router-layer)
9. [Configuration & Settings](#9-configuration--settings)
10. [Database Initialisation](#10-database-initialisation)
11. [Application Factory](#11-application-factory)
12. [Request Lifecycle](#12-request-lifecycle)
13. [Fan-out Execution Flow](#13-fan-out-execution-flow)
14. [Persistence Strategy](#14-persistence-strategy)
15. [Design Decisions](#15-design-decisions)

---

## 1. Overview

The PodWrangler REST API is an **async HTTP service** built with [FastAPI](https://fastapi.tiangolo.com/) that wraps the `podwrangler` library and adds:

- **Persistent pod registry** — pods are stored in a relational database and survive restarts.
- **Command history** — every execution result is persisted and queryable.
- **Fan-out execution** — a single request can target many pods concurrently via `asyncio.gather`.
- **Dual-database support** — SQLite for development/single-node, PostgreSQL for production.

```
HTTP Client
    │
    ▼
FastAPI Routers  (/api/v1/pods, /api/v1/exec, /api/v1/commands)
    │
    ▼
Service Layer    (create_pod, run_command_on_pod, run_command_on_many, …)
    │         │
    │         └─► podwrangler library  (PodSession, PodRegistry, providers)
    │                   │
    │                   └─► WebSocket  (PlainTTY / Kubernetes)
    ▼
SQLModel / SQLAlchemy async
    │
    ├─► SQLite   (aiosqlite driver)
    └─► PostgreSQL (asyncpg driver)
```

---

## 2. Module Map

```
src/
└── api/
    ├── __init__.py        Package marker
    ├── app.py             Application factory (create_app, lifespan)
    ├── main.py            Uvicorn entrypoint
    ├── config.py          Settings (pydantic-settings, env vars)
    ├── database.py        Async engine, init_db(), get_session() dependency
    ├── db_models.py       SQLModel table models (PodRecord, CommandRecord)
    ├── schemas.py         Pydantic request/response schemas
    ├── services.py        Business logic (CRUD, exec, fan-out, history)
    └── routers/
        ├── __init__.py    Router re-exports
        ├── pods.py        /api/v1/pods  endpoints
        └── commands.py    /api/v1/exec + /api/v1/commands endpoints
```

---

## 3. Dependency Graph

```mermaid
graph TD
    subgraph External
        FAPI[fastapi]
        SM[sqlmodel]
        PYD[pydantic-settings]
        UV[uvicorn]
        ASQLITE[aiosqlite]
        APGRES[asyncpg]
        PW[podwrangler]
    end

    subgraph api
        APP[app.py]
        MAIN[main.py]
        CFG[config.py]
        DB[database.py]
        DBM[db_models.py]
        SCH[schemas.py]
        SVC[services.py]
        RPODS[routers/pods.py]
        RCMDS[routers/commands.py]
    end

    MAIN --> APP
    APP --> RPODS
    APP --> RCMDS
    APP --> DB

    RPODS --> SVC
    RPODS --> SCH
    RCMDS --> SVC
    RCMDS --> SCH

    SVC --> DBM
    SVC --> SCH
    SVC --> PW

    DB --> CFG
    DB --> SM
    DBM --> SM

    CFG --> PYD
    DB --> ASQLITE
    DB --> APGRES
```

---

## 4. Layer Architecture

The API follows a strict three-layer architecture:

| Layer       | Module(s)                    | Responsibility                                                  |
|-------------|------------------------------|-----------------------------------------------------------------|
| **Router**  | `routers/pods.py`, `routers/commands.py` | HTTP routing, request validation, HTTP error mapping |
| **Service** | `services.py`                | Business logic, podwrangler integration, DB writes              |
| **Data**    | `db_models.py`, `database.py`| ORM models, async engine, session lifecycle                     |

Schemas (`schemas.py`) are shared across all layers as data-transfer objects.

---

## 5. Database Models

Defined in `db_models.py` using **SQLModel** (Pydantic + SQLAlchemy hybrid).

### `PodRecord`

Stores a registered pod's connection details.

| Column          | Type           | Constraints          | Description                        |
|-----------------|----------------|----------------------|------------------------------------|
| `id`            | `UUID`         | PK, default uuid4    | Surrogate primary key              |
| `alias`         | `str`          | unique, index        | Human-readable identifier          |
| `provider_name` | `str`          | not null             | `"plaintty"` or `"kubernetes"`     |
| `url`           | `str`          | not null             | WebSocket URL                      |
| `token`         | `str`          | default `""`         | Auth token                         |
| `namespace`     | `str \| None`  | nullable             | Namespace override                 |
| `created_at`    | `datetime`     | default utcnow       | Registration timestamp             |
| `updated_at`    | `datetime`     | default utcnow       | Last modification timestamp        |

### `CommandRecord`

Stores the result of every command execution.

| Column        | Type          | Constraints       | Description                        |
|---------------|---------------|-------------------|------------------------------------|
| `id`          | `UUID`        | PK, default uuid4 | Surrogate primary key              |
| `pod_alias`   | `str`         | index             | Denormalised alias (for fast query)|
| `command`     | `str`         | not null          | The command that was run           |
| `output`      | `str`         | not null          | Combined stdout/stderr             |
| `exit_code`   | `int \| None` | nullable          | Exit code from the shell           |
| `succeeded`   | `bool`        | not null          | `True` if `exit_code == 0`         |
| `executed_at` | `datetime`    | default utcnow    | Execution timestamp                |

---

## 6. Request / Response Schemas

Defined in `schemas.py` as plain **Pydantic `BaseModel`** classes (not SQLModel tables).

```
PodCreate          → POST /pods/
PodUpdate          → PATCH /pods/{alias}
PodResponse        ← GET/POST/PATCH /pods/…

CommandRequest     → POST /pods/{alias}/exec
MultiCommandRequest → POST /exec

CommandResultResponse  ← exec endpoints + history
MultiCommandResultResponse ← POST /exec
PodErrorResponse       ← embedded in MultiCommandResultResponse
```

---

## 7. Service Layer

`services.py` contains all business logic. Every function accepts an `AsyncSession` injected by FastAPI's dependency system.

| Function                | Signature                                                    | Description                                              |
|-------------------------|--------------------------------------------------------------|----------------------------------------------------------|
| `list_pods`             | `(session) → list[PodRecord]`                                | SELECT all pods                                          |
| `get_pod`               | `(alias, session) → PodRecord \| None`                       | SELECT by alias                                          |
| `get_pod_by_id`         | `(id, session) → PodRecord \| None`                          | SELECT by UUID                                           |
| `create_pod`            | `(data: PodCreate, session) → PodRecord`                     | INSERT new pod                                           |
| `update_pod`            | `(record, data: PodUpdate, session) → PodRecord`             | UPDATE mutable fields                                    |
| `delete_pod`            | `(record, session) → None`                                   | DELETE pod row                                           |
| `run_command_on_pod`    | `(record, req: CommandRequest, session) → CommandResultResponse` | Open PodSession, run command, persist result         |
| `run_command_on_many`   | `(req: MultiCommandRequest, session) → MultiCommandResultResponse` | `asyncio.gather` fan-out across aliases          |
| `list_commands`         | `(session, pod_alias?, limit) → list[CommandRecord]`         | SELECT history, optional alias filter                    |

### `run_command_on_pod` internals

```
1. Reconstruct PodEndpoint from PodRecord
       (provider resolved via podwrangler registry)
2. Open async PodSession context manager
3. Call session.run(command, timeout=…, check=…)
4. Build CommandRecord from CommandResult
5. session.add(record); session.commit()
6. Return CommandResultResponse
```

---

## 8. Router Layer

### `routers/pods.py` — prefix `/api/v1/pods`

| Method   | Path        | Handler                  | Status codes      |
|----------|-------------|--------------------------|-------------------|
| `GET`    | `/`         | `list_pods_endpoint`     | 200               |
| `POST`   | `/`         | `create_pod_endpoint`    | 201, 409          |
| `GET`    | `/{alias}`  | `get_pod_endpoint`       | 200, 404          |
| `PATCH`  | `/{alias}`  | `update_pod_endpoint`    | 200, 404          |
| `DELETE` | `/{alias}`  | `delete_pod_endpoint`    | 204, 404          |

### `routers/commands.py` — prefix `/api/v1`

| Method | Path                    | Handler                   | Status codes  |
|--------|-------------------------|---------------------------|---------------|
| `POST` | `/pods/{alias}/exec`    | `exec_on_pod`             | 200, 404, 502 |
| `POST` | `/exec`                 | `exec_on_many`            | 200           |
| `GET`  | `/commands`             | `get_command_history`     | 200           |
| `GET`  | `/pods/{alias}/commands`| `get_pod_command_history` | 200, 404      |

Both routers are mounted under the `/api/v1` prefix in `app.py`.

---

## 9. Configuration & Settings

`config.py` uses **pydantic-settings** (`BaseSettings`). Values are read from environment variables with the prefix `PODWRANGLER_`.

```python
class Settings(BaseSettings):
    database_url: str = "sqlite+aiosqlite:///./pods.db"
    debug: bool = False

    model_config = SettingsConfigDict(env_prefix="PODWRANGLER_")
```

The singleton `settings` instance is imported by `database.py` at module load time.

---

## 10. Database Initialisation

`database.py` creates a single **async SQLAlchemy engine** shared across the process lifetime.

```python
engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,
    connect_args={"check_same_thread": False}   # SQLite only
    if settings.database_url.startswith("sqlite") else {},
)
```

`init_db()` is called once during the FastAPI **lifespan** startup event:

```python
async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
```

`get_session()` is a FastAPI dependency that yields a fresh `AsyncSession` per request and closes it on teardown.

---

## 11. Application Factory

`app.py` exposes `create_app()` which:

1. Creates the `FastAPI` instance with a `lifespan` context manager (calls `init_db` on startup).
2. Includes `pods_router` at `/api/v1`.
3. Includes `commands_router` at `/api/v1`.
4. Registers a `GET /health` route.

`main.py` imports `app = create_app()` for use as the uvicorn target (`api.main:app`).

---

## 12. Request Lifecycle

```mermaid
sequenceDiagram
    participant C as HTTP Client
    participant R as FastAPI Router
    participant S as Service Layer
    participant PW as podwrangler
    participant DB as Database

    C->>R: POST /api/v1/pods/{alias}/exec
    R->>DB: get_session() dependency
    R->>S: run_command_on_pod(record, req, session)
    S->>PW: PodSession(endpoint).__aenter__()
    PW-->>S: session ready
    S->>PW: session.run(command, timeout)
    PW-->>S: CommandResult
    S->>DB: INSERT CommandRecord
    S-->>R: CommandResultResponse
    R-->>C: 200 JSON
```

---

## 13. Fan-out Execution Flow

`run_command_on_many` uses `asyncio.gather` with `return_exceptions=True` to execute commands on all target pods concurrently:

```
MultiCommandRequest(aliases=[A, B, C], command="uptime")
    │
    ├─ asyncio.gather(
    │      run_command_on_pod(A, …),
    │      run_command_on_pod(B, …),
    │      run_command_on_pod(C, …),
    │  )
    │
    ├─ Successful results → results[]
    └─ Exceptions         → errors[]  (PodErrorResponse)
```

The HTTP response always returns `200`; partial failures are reported in the `errors` array.

---

## 14. Persistence Strategy

| Concern              | Approach                                                                 |
|----------------------|--------------------------------------------------------------------------|
| Schema creation      | `SQLModel.metadata.create_all` on startup (idempotent)                   |
| Migrations           | Not included — use Alembic for production schema migrations              |
| SQLite concurrency   | `check_same_thread=False` connect arg; single async event loop is safe   |
| PostgreSQL           | `asyncpg` driver; no special connect args needed                         |
| Session scope        | One `AsyncSession` per HTTP request (FastAPI dependency injection)       |
| History retention    | No automatic pruning; `limit` query param caps read results              |

---

## 15. Design Decisions

| Decision | Rationale |
|----------|-----------|
| **FastAPI** over Flask/Django | Native async, automatic OpenAPI docs, Pydantic validation out of the box |
| **SQLModel** over raw SQLAlchemy | Single model definition serves both ORM table and Pydantic schema; reduces boilerplate |
| **Alias as primary lookup key** | Human-readable; avoids UUID exposure in CLI/API URLs |
| **Denormalised `pod_alias` in `CommandRecord`** | Enables fast history queries without a JOIN; acceptable for append-only history |
| **`asyncio.gather` for fan-out** | Maximises concurrency; `return_exceptions=True` ensures partial failures don't abort the batch |
| **`create_app()` factory** | Enables clean testing (each test gets a fresh app instance with an in-memory DB) |
| **No auth layer** | Out of scope for v0.1; add OAuth2/API-key middleware in front of the router prefix |
