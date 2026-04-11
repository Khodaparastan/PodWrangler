# PodWrangler CLI — Architecture Reference

> **Version:** 0.1.0 · **Python:** ≥ 3.13 · **Stack:** Typer + Rich + httpx

---

## Table of Contents

1. [Overview](#1-overview)
2. [Module Map](#2-module-map)
3. [Dependency Graph](#3-dependency-graph)
4. [Component Responsibilities](#4-component-responsibilities)
5. [URL Resolution Chain](#5-url-resolution-chain)
6. [Command Tree](#6-command-tree)
7. [HTTP Client Layer](#7-http-client-layer)
8. [Output Layer](#8-output-layer)
9. [Local Server Embedding](#9-local-server-embedding)
10. [Command Lifecycle](#10-command-lifecycle)
11. [Fan-out Execution Flow](#11-fan-out-execution-flow)
12. [Design Decisions](#12-design-decisions)

---

## 1. Overview

The PodWrangler CLI is a **synchronous Typer application** that communicates with the PodWrangler REST API over HTTP using `httpx`. It is intentionally stateless: all persistent state lives in the API's database. The CLI's only local state is the resolved API URL.

```
User (terminal)
    │
    ▼
src/cli/main.py          ← Typer root app, --local flag, serve/health commands
    │
    ├─ src/cli/commands/pods.py   ← pod sub-commands (list/show/add/update/remove)
    ├─ src/cli/commands/exec.py   ← exec sub-commands (run/run-many/history)
    │
    ├─ src/cli/client.py          ← synchronous httpx wrapper for all API endpoints
    ├─ src/cli/output.py          ← Rich tables, panels, status helpers
    └─ src/cli/config.py          ← URL resolution (env → toml → default)
                                        │
                                        ▼
                              PodWrangler REST API
                              (local or remote)
```

Key characteristics:

- **Fully synchronous** — Typer commands are regular Python functions; `httpx` is used in sync mode.
- **Stateless** — no local database; all data is fetched from the API on every command.
- **Embeddable server** — `--local` starts uvicorn in a daemon thread so the CLI works without a separately running server.
- **Rich output** — all tables, panels, and status messages use the Rich library for consistent terminal formatting.
- **Per-command URL override** — every command accepts `--api-url` / `-u` to target a specific API instance.

---

## 2. Module Map

```
src/
└── cli/
    ├── __init__.py           Package marker
    ├── main.py               Root Typer app, --local flag, serve/health commands
    ├── config.py             API URL resolution (env → toml → default)
    ├── client.py             Synchronous httpx API client
    ├── output.py             Rich output helpers (tables, panels, messages)
    └── commands/
        ├── __init__.py       Sub-command package marker
        ├── pods.py           pod sub-commands (list, show, add, update, remove)
        └── exec.py           exec sub-commands (run, run-many, history)
```

---

## 3. Dependency Graph

```mermaid
graph TD
    subgraph External
        TYP[typer]
        RICH[rich]
        HTTPX[httpx]
        UV[uvicorn]
        TOML[tomllib / tomli]
    end

    subgraph cli
        MAIN[main.py]
        CFG[config.py]
        CLT[client.py]
        OUT[output.py]
        CPODS[commands/pods.py]
        CEXEC[commands/exec.py]
    end

    subgraph api
        APIAPP[api.app]
    end

    MAIN --> TYP
    MAIN --> RICH
    MAIN --> CFG
    MAIN --> CLT
    MAIN --> OUT
    MAIN --> CPODS
    MAIN --> CEXEC
    MAIN --> UV
    MAIN --> APIAPP

    CPODS --> CLT
    CPODS --> OUT
    CPODS --> TYP

    CEXEC --> CLT
    CEXEC --> OUT
    CEXEC --> TYP

    CLT --> HTTPX
    CLT --> CFG

    CFG --> TOML
    OUT --> RICH
```

---

## 4. Component Responsibilities

| Module              | Responsibility                                                                 |
|---------------------|--------------------------------------------------------------------------------|
| `main.py`           | Root Typer app; `--local` flag; `serve` and `health` top-level commands        |
| `config.py`         | Resolves API base URL from env → TOML config → default                         |
| `client.py`         | Thin synchronous `httpx` wrapper; one function per API endpoint                |
| `output.py`         | All Rich rendering: tables, panels, success/error/warn/info helpers            |
| `commands/pods.py`  | `pod list/show/add/update/remove` Typer sub-commands                           |
| `commands/exec.py`  | `exec run/run-many/history` Typer sub-commands                                 |

---

## 5. URL Resolution Chain

`config.py` resolves the API base URL at call time using the following priority:

```
1. Explicit --api-url option passed to the command
        │  (if None, fall through)
        ▼
2. PODWRANGLER_API_URL environment variable
        │  (if unset, fall through)
        ▼
3. api_url key in ~/.podwrangler.toml
        │  (if file absent or key missing, fall through)
        ▼
4. Default: http://127.0.0.1:8000
```

When `--local` is used, `main.py` sets `os.environ["PODWRANGLER_API_URL"]` before any sub-command runs, so step 2 always wins for the duration of that process.

---

## 6. Command Tree

```
podwrangler
├── --local / -L          (global flag — auto-start embedded server)
├── --local-host          (hidden — embedded server bind host)
├── --local-port          (hidden — embedded server bind port)
│
├── health                Check API reachability
├── serve                 Start API server in foreground
│
├── pod
│   ├── list              List all registered pods
│   ├── show ALIAS        Show details for one pod
│   ├── add               Register a new pod
│   ├── update ALIAS      Update pod connection details
│   └── remove ALIAS      Unregister a pod
│
└── exec
    ├── run ALIAS CMD     Execute command on one pod
    ├── run-many CMD      Execute command on multiple pods (parallel)
    └── history [ALIAS]   Show command execution history
```

---

## 7. HTTP Client Layer

`client.py` provides one synchronous function per API endpoint. All functions accept an optional `base_url` parameter; if `None`, `config.resolve_base_url()` is called.

| Function          | Method | Endpoint                          | Returns                        |
|-------------------|--------|-----------------------------------|--------------------------------|
| `health`          | GET    | `/health`                         | `dict`                         |
| `list_pods`       | GET    | `/api/v1/pods/`                   | `list[dict]`                   |
| `get_pod`         | GET    | `/api/v1/pods/{alias}`            | `dict`                         |
| `create_pod`      | POST   | `/api/v1/pods/`                   | `dict`                         |
| `update_pod`      | PATCH  | `/api/v1/pods/{alias}`            | `dict`                         |
| `delete_pod`      | DELETE | `/api/v1/pods/{alias}`            | `None`                         |
| `exec_pod`        | POST   | `/api/v1/pods/{alias}/exec`       | `dict`                         |
| `exec_multi`      | POST   | `/api/v1/exec`                    | `dict`                         |
| `list_commands`   | GET    | `/api/v1/commands`                | `list[dict]`                   |

All functions raise `RuntimeError` on non-2xx responses, with the API `detail` message as the error text. Commands catch `RuntimeError`, print it via `output.error()`, and call `raise typer.Exit(1)`.

If `PODWRANGLER_API_KEY` is set, every request includes `Authorization: Bearer <key>`.

---

## 8. Output Layer

`output.py` centralises all terminal rendering using **Rich**. No command module prints directly to stdout.

| Function                 | Output                                                      |
|--------------------------|-------------------------------------------------------------|
| `pods_table(pods)`       | Rich `Table` with columns: Alias, Provider, Namespace, URL  |
| `pod_detail(pod)`        | Rich `Panel` with all pod fields                            |
| `command_result(result)` | Rich `Panel` with pod, command, exit code, output           |
| `multi_command_results(data)` | One panel per result + error summary table            |
| `commands_table(records)`| Rich `Table` with columns: Time, Pod, Command, Exit, OK     |
| `success(msg)`           | `[bold green]✔[/] msg`                                      |
| `error(msg)`             | `[bold red]✖[/] msg` (to stderr)                           |
| `warn(msg)`              | `[bold yellow]⚠[/] msg`                                    |
| `info(msg)`              | `[bold cyan]ℹ[/] msg`                                      |

A single `Console` instance is shared across the module and exposed as `output.console` for use in spinner contexts (`console.status(...)`).

---

## 9. Local Server Embedding

The `--local` flag in `main.py` enables zero-configuration local usage:

```mermaid
sequenceDiagram
    participant U as User
    participant CLI as cli/main.py
    participant T as daemon thread
    participant UV as uvicorn
    participant API as FastAPI app

    U->>CLI: podwrangler --local pod list
    CLI->>CLI: _port_open(127.0.0.1, 8000)?
    alt port already open
        CLI->>CLI: info("already running")
    else port closed
        CLI->>T: threading.Thread(target=server.run, daemon=True).start()
        T->>UV: uvicorn.Server(config).run()
        UV->>API: create_app() + init_db()
        CLI->>CLI: poll _port_open() every 100 ms (max 10 s)
        CLI->>CLI: success("server ready")
    end
    CLI->>CLI: os.environ["PODWRANGLER_API_URL"] = url
    CLI->>CLI: invoke sub-command (pod list)
```

The daemon thread is automatically killed when the CLI process exits — no cleanup needed.

---

## 10. Command Lifecycle

```mermaid
sequenceDiagram
    participant U as User
    participant TYP as Typer
    participant CMD as Command function
    participant CLT as client.py
    participant OUT as output.py
    participant API as REST API

    U->>TYP: podwrangler exec run prod-web "uptime"
    TYP->>CMD: run_command(alias="prod-web", command="uptime", …)
    CMD->>OUT: console.status("Running on prod-web…")
    CMD->>CLT: exec_pod("prod-web", "uptime", timeout=60)
    CLT->>API: POST /api/v1/pods/prod-web/exec
    API-->>CLT: 200 CommandResultResponse JSON
    CLT-->>CMD: dict
    CMD->>OUT: command_result(result)
    OUT-->>U: Rich panel with output
```

---

## 11. Fan-out Execution Flow

`exec run-many` delegates fan-out entirely to the API's `POST /api/v1/exec` endpoint. The CLI itself is single-threaded:

```
User: podwrangler exec run-many --aliases A,B,C "uptime"
    │
    ▼
client.exec_multi(["A","B","C"], "uptime")
    │
    ▼
POST /api/v1/exec  →  API runs asyncio.gather on A, B, C
    │
    ▼
MultiCommandResultResponse { results: […], errors: […] }
    │
    ▼
output.multi_command_results(data)
    ├─ Panel per successful result
    └─ Error summary table (if any errors)

Exit code: 0 if errors=[], 1 otherwise
```

---

## 12. Design Decisions

| Decision | Rationale |
|----------|-----------|
| **Typer** over Click/argparse | Automatic `--help` generation, type annotations, Rich integration |
| **Synchronous httpx** | Typer commands are sync functions; async httpx would require `asyncio.run()` wrappers everywhere |
| **Stateless CLI** | All state in the API DB; CLI is a pure view/controller layer — easier to test and reason about |
| **`--local` daemon thread** | Lets users run the full stack with a single command without a separate terminal; daemon thread ensures clean exit |
| **`output.py` centralisation** | Keeps command modules free of formatting logic; easy to swap Rich for another renderer |
| **`RuntimeError` from client** | Simple, uniform error contract; commands only need one `except RuntimeError` block |
| **Per-command `--api-url`** | Allows targeting different API instances in the same shell session without changing env vars |
