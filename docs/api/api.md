# PodWrangler REST API — Complete Usage Documentation

> **Version:** 0.1.0 · **Python:** ≥ 3.13 · **Framework:** FastAPI · **DB:** SQLite / PostgreSQL

The PodWrangler REST API exposes full pod lifecycle management and remote command execution over HTTP. It is built on top of the `podwrangler` library and persists pod registrations and command history in a relational database (SQLite by default, PostgreSQL in production).

---

## Installation & Startup

### Dependencies

```
fastapi, sqlmodel, aiosqlite, asyncpg, uvicorn, pydantic-settings
```

Install via Poetry:

```bash
poetry install
```

### Running the server

```bash
# SQLite (default — file pods.db in the working directory)
uvicorn api.main:app --reload

# PostgreSQL
PODWRANGLER_DATABASE_URL=postgresql+asyncpg://user:pass@localhost/podwrangler \
    uvicorn api.main:app --reload
```

The interactive OpenAPI docs are available at `http://127.0.0.1:8000/docs`.

---

## Configuration

All settings are read from environment variables (or a `.env` file).

| Variable                   | Default                          | Description                                      |
|----------------------------|----------------------------------|--------------------------------------------------|
| `PODWRANGLER_DATABASE_URL` | `sqlite+aiosqlite:///./pods.db`  | SQLAlchemy async database URL                    |
| `PODWRANGLER_DEBUG`        | `false`                          | Enable SQLAlchemy query echo                     |

**SQLite** — use `sqlite+aiosqlite:///./pods.db` (relative path) or an absolute path.  
**PostgreSQL** — use `postgresql+asyncpg://user:pass@host/dbname`.

---

## Base URL

All API routes are prefixed with `/api/v1`.

```
http://<host>:<port>/api/v1/...
```

---

## Endpoints

### Health

#### `GET /health`

Returns the API health status.

**Response `200`:**

```json
{ "status": "ok" }
```

---

### Pods

#### `GET /api/v1/pods/`

List all registered pods.

**Response `200`:** array of `PodResponse`

```json
[
  {
    "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "alias": "prod-web",
    "provider_name": "plaintty",
    "url": "wss://k8s.provider.com/exec/12345/",
    "namespace": "production",
    "created_at": "2024-01-01T00:00:00",
    "updated_at": "2024-01-01T00:00:00"
  }
]
```

---

#### `POST /api/v1/pods/`

Register a new pod.

**Request body (`PodCreate`):**

| Field           | Type                          | Required | Description                              |
|-----------------|-------------------------------|----------|------------------------------------------|
| `alias`         | `string`                      | ✔        | Unique human-readable name               |
| `provider_name` | `"plaintty"` \| `"kubernetes"` | ✔        | Provider type                            |
| `url`           | `string`                      | ✔        | Provider-specific WebSocket URL          |
| `token`         | `string`                      | —        | Auth token (default: `""`)               |
| `namespace`     | `string \| null`              | —        | Namespace override                       |

**Response `201`:** `PodResponse`

**Error `409`:** alias already exists.

---

#### `GET /api/v1/pods/{alias}`

Get a pod by alias.

**Path params:** `alias` — pod alias string.

**Response `200`:** `PodResponse`

**Error `404`:** pod not found.

---

#### `PATCH /api/v1/pods/{alias}`

Update a pod's connection details. Only provided fields are updated.

**Request body (`PodUpdate`):**

| Field       | Type             | Description              |
|-------------|------------------|--------------------------|
| `url`       | `string \| null` | New WebSocket URL        |
| `token`     | `string \| null` | New auth token           |
| `namespace` | `string \| null` | New namespace override   |

**Response `200`:** `PodResponse`

**Error `404`:** pod not found.

---

#### `DELETE /api/v1/pods/{alias}`

Unregister a pod. Also removes all associated command history.

**Response `204`:** no content.

**Error `404`:** pod not found.

---

### Command Execution

#### `POST /api/v1/pods/{alias}/exec`

Execute a shell command on a single pod and persist the result.

**Request body (`CommandRequest`):**

| Field     | Type      | Default | Description                          |
|-----------|-----------|---------|--------------------------------------|
| `command` | `string`  | —       | Shell command to execute             |
| `timeout` | `float`   | `60.0`  | Timeout in seconds (must be > 0)     |
| `check`   | `boolean` | `false` | Raise on non-zero exit code          |

**Response `200`:** `CommandResultResponse`

```json
{
  "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "pod_alias": "prod-web",
  "command": "uptime",
  "output": " 12:00:00 up 5 days,  3:22,  0 users,  load average: 0.01, 0.01, 0.00",
  "exit_code": 0,
  "succeeded": true,
  "executed_at": "2024-01-01T12:00:00"
}
```

**Error `404`:** pod not found.  
**Error `502`:** WebSocket / provider error.

---

#### `POST /api/v1/exec`

Fan-out a shell command to multiple pods concurrently. Results and errors are returned together; the call always returns `200`.

**Request body (`MultiCommandRequest`):**

| Field     | Type           | Default | Description                              |
|-----------|----------------|---------|------------------------------------------|
| `aliases` | `list[string]` | —       | Pod aliases to target (min 1)            |
| `command` | `string`       | —       | Shell command to execute on all pods     |
| `timeout` | `float`        | `60.0`  | Per-pod timeout in seconds               |
| `check`   | `boolean`      | `false` | Raise on non-zero exit code per pod      |

**Response `200`:** `MultiCommandResultResponse`

```json
{
  "results": [ ],
  "errors":  [ { "pod_alias": "bad-pod", "error": "connection refused" } ]
}
```

---

### Command History

#### `GET /api/v1/commands`

Retrieve global command execution history.

**Query params:**

| Param       | Type     | Default | Description                        |
|-------------|----------|---------|------------------------------------|
| `pod_alias` | `string` | —       | Filter by pod alias                |
| `limit`     | `int`    | `100`   | Maximum number of records returned |

**Response `200`:** array of `CommandResultResponse`

---

#### `GET /api/v1/pods/{alias}/commands`

Retrieve command execution history for a specific pod.

**Path params:** `alias` — pod alias.

**Query params:**

| Param   | Type  | Default | Description                        |
|---------|-------|---------|------------------------------------|
| `limit` | `int` | `100`   | Maximum number of records returned |

**Response `200`:** array of `CommandResultResponse`

**Error `404`:** pod not found.

---

## Data Schemas

### `PodResponse`

| Field           | Type       | Description                    |
|-----------------|------------|--------------------------------|
| `id`            | `UUID`     | Auto-generated primary key     |
| `alias`         | `string`   | Unique human-readable name     |
| `provider_name` | `string`   | Provider type                  |
| `url`           | `string`   | WebSocket URL                  |
| `namespace`     | `string?`  | Namespace override             |
| `created_at`    | `datetime` | Registration timestamp (UTC)   |
| `updated_at`    | `datetime` | Last update timestamp (UTC)    |

### `CommandResultResponse`

| Field         | Type       | Description                          |
|---------------|------------|--------------------------------------|
| `id`          | `UUID`     | Auto-generated primary key           |
| `pod_alias`   | `string`   | Alias of the pod that ran the command|
| `command`     | `string`   | The command that was executed        |
| `output`      | `string`   | Combined stdout/stderr output        |
| `exit_code`   | `int?`     | Exit code (`null` if unavailable)    |
| `succeeded`   | `boolean`  | `true` if `exit_code == 0`           |
| `executed_at` | `datetime` | Execution timestamp (UTC)            |

### `PodErrorResponse`

| Field       | Type     | Description                  |
|-------------|----------|------------------------------|
| `pod_alias` | `string` | Alias of the pod that failed |
| `error`     | `string` | Error message                |

---

## Error Responses

All errors follow the standard FastAPI format:

```json
{ "detail": "Pod 'my-pod' not found" }
```

| HTTP Status | Meaning                                      |
|-------------|----------------------------------------------|
| `404`       | Pod alias not found                          |
| `409`       | Pod alias already exists (on `POST /pods/`)  |
| `422`       | Request validation error                     |
| `502`       | WebSocket / provider connection error        |

---

## Quick Examples

### Register a PlainTTY pod

```bash
curl -X POST http://localhost:8000/api/v1/pods/ \
  -H "Content-Type: application/json" \
  -d '{
    "alias": "prod-web",
    "provider_name": "plaintty",
    "url": "wss://k8s.provider.com/exec/12345/",
    "token": "my-token",
    "namespace": "production"
  }'
```

### Execute a command

```bash
curl -X POST http://localhost:8000/api/v1/pods/prod-web/exec \
  -H "Content-Type: application/json" \
  -d '{"command": "uptime", "timeout": 30}'
```

### Fan-out to multiple pods

```bash
curl -X POST http://localhost:8000/api/v1/exec \
  -H "Content-Type: application/json" \
  -d '{
    "aliases": ["prod-web", "prod-worker"],
    "command": "df -h /",
    "timeout": 30
  }'
```

### View command history

```bash
curl "http://localhost:8000/api/v1/commands?pod_alias=prod-web&limit=20"
```
