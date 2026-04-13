# PodWrangler — Architecture Reference

> **Version:** 0.1.0 · **Python:** ≥ 3.13 · **Runtime deps:** `websockets ≥ 16`, `pydantic ≥ 2.10`

---

## Table of Contents

1. [Overview](#1-overview)
2. [Module Map](#2-module-map)
3. [Dependency Graph](#3-dependency-graph)
4. [Provider System](#4-provider-system)
5. [Data Models](#5-data-models)
6. [Exception Hierarchy](#6-exception-hierarchy)
7. [Connection State Machine](#7-connection-state-machine)
8. [Session Lifecycle](#8-session-lifecycle)
9. [Command Execution Flow](#9-command-execution-flow)
10. [Registry & Session Factory](#10-registry--session-factory)
11. [Shell Initialisation Protocol](#11-shell-initialisation-protocol)
12. [Sentinel Protocol](#12-sentinel-protocol)
13. [Reconnection Strategy](#13-reconnection-strategy)
14. [Public API Surface](#14-public-api-surface)
15. [Constants & Tunables](#15-constants--tunables)
16. [Design Decisions](#16-design-decisions)

---

## 1. Overview

PodWrangler is an **async Python library** for executing shell commands inside Kubernetes pods exposed via WebSocket-based terminal services.

The library is **provider-agnostic**: all knowledge about a specific access layer (URL schema, WebSocket framing, shell initialisation, namespace detection) is encapsulated in a `ProviderSpec` implementation. Built-in providers cover [PlainTTY](https://plaintty.com) (plain-text PTY over WebSocket) and the native Kubernetes exec API (binary-framed, `v4.channel.k8s.io`).

```
User code
   │
   ├─ PodRegistry          ← optional alias-based pod catalogue
   │      └─ PodSession    ← async WebSocket session per pod
   │
   └─ PodSession           ← can also be used directly
          │
          ├─ PodEndpoint   ← identity + provider + token
          │      ├─ PodIdentity    ← canonical K8s pod descriptor
          │      └─ ProviderSpec   ← URL schema + shell protocol
          │
          └─ websockets    ← RFC-6455 WebSocket transport (asyncio)
```

Key characteristics:

- **Fully async** — built on `asyncio` + `websockets` asyncio client.
- **Provider-agnostic** — `ProviderSpec` protocol decouples URL schema, framing, and shell lifecycle from core session logic.
- **Canonical K8s data model** — `PodIdentity` follows standard Kubernetes conventions (namespace, pod, container, cluster); providers map to/from it.
- **Immutable config** — `PodEndpoint` and `PodConfig` are frozen Pydantic models; validated at construction time.
- **Sentinel-based I/O** — cryptographically random tokens delimit command output and exit codes over the raw WebSocket stream (plain-text providers).
- **Optional auto-reconnect** — exponential back-off, capped at `MAX_RECONNECT_ATTEMPTS`.
- **Namespace auto-detection** — delegated to the provider (e.g. reads K8s downward-API file for PlainTTY).

---

## 2. Module Map

```
src/
└── podwrangler/
    ├── __init__.py           Public re-exports (all public symbols)
    ├── consts.py             Compile-time constants and compiled regexes
    ├── enums.py              ConnectionState StrEnum
    ├── exceptions.py         Exception hierarchy (9 classes)
    ├── models.py             Pydantic data models (CommandResult, PodEndpoint, PodConfig)
    ├── registry.py           PodRegistry — alias catalogue + session factory + discovery
    ├── session.py            PodSession  — async WebSocket session + command runner
    ├── utils.py              Internal helpers (ANSI stripping, sentinels, parsing, recv)
    └── providers/
        ├── __init__.py       Provider re-exports
        ├── base.py           PodIdentity, WssSchema, ProviderSpec (Protocol)
        ├── plaintty.py       PlainTTYProvider — plain-text PTY over PlainTTY WSS
        └── kubernetes.py     KubernetesProvider — binary-framed K8s exec API (stub)
```

---

## 3. Dependency Graph

```mermaid
graph TD
    subgraph External
        WS[websockets]
        PYD[pydantic]
    end

    subgraph podwrangler
        INIT[__init__.py]
        CONSTS[consts.py]
        ENUMS[enums.py]
        EXC[exceptions.py]
        MODELS[models.py]
        UTILS[utils.py]
        REG[registry.py]
        SES[session.py]

        subgraph providers
            PBASE[providers/base.py]
            PRF[providers/plaintty.py]
            PK8S[providers/kubernetes.py]
        end
    end

    INIT --> SES
    INIT --> REG
    INIT --> MODELS
    INIT --> EXC
    INIT --> PBASE
    INIT --> PRF
    INIT --> PK8S

    MODELS --> EXC
    MODELS --> PBASE
    MODELS --> PYD

    SES --> CONSTS
    SES --> ENUMS
    SES --> EXC
    SES --> MODELS
    SES --> PBASE
    SES --> UTILS
    SES --> WS

    REG --> CONSTS
    REG --> EXC
    REG --> MODELS
    REG --> PBASE
    REG --> SES

    PRF --> CONSTS
    PRF --> EXC
    PRF --> PBASE
    PRF --> UTILS
    PRF --> WS

    PK8S --> EXC
    PK8S --> PBASE
    PK8S --> WS

    UTILS --> CONSTS
    UTILS --> WS
```

---

## 4. Provider System

### 4.1 `PodIdentity` — canonical pod descriptor

```mermaid
classDiagram
    class PodIdentity {
        +str pod_name
        +str|None namespace
        +str|None service
        +str|None deployment
        +str|None container
        +str|None cluster
        +int|None cols
        +label: str  [property]
    }
```

`PodIdentity` is a **frozen Pydantic `BaseModel`** following standard Kubernetes
conventions:

| Field        | K8s concept             | PlainTTY mapping               | K8s direct mapping      |
|--------------|-------------------------|--------------------------------|-------------------------|
| `pod_name`   | Pod name                | `pod` query param              | path segment            |
| `namespace`  | Namespace               | detected at runtime            | path segment            |
| `service`    | Deployment name         | derived via `_derive_service`  | derived                 |
| `deployment` | ReplicaSet hash         | derived via `_derive_service`  | derived                 |
| `container`  | Container name          | N/A (single container)         | `container` query param |
| `cluster`    | API server / cluster ID | PlainTTY `{host}/{service_id}` | API server host         |
| `cols`       | Terminal width hint     | parsed from URL `cols=` param  | N/A                     |

### 4.2 `WssSchema` — resolved connection spec

```mermaid
classDiagram
    class WssSchema {
        +str url
        +bool is_binary_framed
        +tuple~str~ subprotocols
        +dict extra
    }
```

Produced by `ProviderSpec.build_wss_schema`. Consumed by `PodSession` to open the WebSocket and drive the shell protocol.

- `is_binary_framed=False` → plain-text PTY (PlainTTY); frames are UTF-8 strings.
- `is_binary_framed=True` → binary channel framing (K8s); each frame is prefixed with a channel-identifier byte.
- `subprotocols` → passed to `ws_connect` for sub-protocol negotiation (e.g. `["v4.channel.k8s.io"]`).
- `extra` → provider-specific metadata (e.g. `{"service_id": "42", "cols": 220}` for PlainTTY; `{"bearer_token": "..."}` for K8s).
- `WssSchema.__repr__` redacts `extra["bearer_token"]` as `***` to prevent credential leakage in logs.
- `WssSchema` overrides `model_serializer` to redact `bearer_token` in `model_dump()` / `model_dump_json()` output, preventing credential leakage during serialisation.

### 4.3 `ProviderSpec` — protocol

```python
@runtime_checkable
class ProviderSpec(Protocol):
    name: str                                                    # "plaintty", "kubernetes"
    def build_wss_schema(self, identity, token) -> WssSchema: ...
    def parse_url(self, url) -> tuple[PodIdentity, str]: ...    # → (identity, token)
    async def init_shell(self, ws, schema) -> None: ...
    async def detect_namespace(self, ws, identity, schema) -> str: ...
    async def list_pods(self, token, **kwargs) -> list[PodIdentity]: ...
```

No inheritance required — implement the protocol structurally to add a new provider.

> **Note:** `isinstance(x, ProviderSpec)` only verifies that *x* has the required attribute names — it does **not** check signatures or return types. This is a known limitation of `@runtime_checkable` protocols in Python.

### 4.4 Built-in providers

#### `PlainTTYProvider`

- Plain-text PTY stream over `wss://k8s.provider.com/exec/{service_id}/`.
- `service_id` stored in `PodIdentity.cluster`; `cols` parsed from the URL stored in `PodIdentity.cols` (falls back to `self.cols` when absent) and reflected in `WssSchema.extra`.
- Shell init: two-phase (drain banner → suppress PS1/echo/set cols/ready probe).
- Namespace detection: reads `/run/secrets/kubernetes.io/serviceaccount/namespace` inside the pod.
- `list_pods`: not yet implemented (raises `NotImplementedError`).

#### `KubernetesProvider`

- Binary-framed exec API: `wss://{host}/api/v1/namespaces/{ns}/pods/{pod}/exec`.
- Sub-protocol: `v4.channel.k8s.io`; `is_binary_framed=True`.
- Bearer token passed via `Authorization` header (not in URL); stored in `WssSchema.extra["bearer_token"]` (redacted in `repr`).
- `init_shell`: not yet implemented (raises `NotImplementedError`).
- `detect_namespace`: returns `identity.namespace` directly (always known at URL construction time).
- `list_pods`: not yet implemented (raises `NotImplementedError`).

#### Adding a new provider

Implement the `ProviderSpec` protocol (no inheritance):

```python
class MyProvider:
    name = "myprovider"

    def build_wss_schema(self, identity: PodIdentity, token: str) -> WssSchema: ...
    def parse_url(self, url: str) -> tuple[PodIdentity, str]: ...
    async def init_shell(self, ws, schema: WssSchema) -> None: ...
    async def detect_namespace(self, ws, identity, schema) -> str: ...
    async def list_pods(self, token: str, **kwargs) -> list[PodIdentity]: ...
```

---

## 5. Data Models

All models are **frozen Pydantic `BaseModel`** instances — immutable after construction, schema-validated, and serialisable.

```mermaid
classDiagram
    class PodEndpoint {
        +PodIdentity identity
        +ProviderSpec provider
        +SecretStr token
        +wss_schema: WssSchema  [property]
        +label: str             [property]
        +from_url(url, provider) PodEndpoint  [classmethod]
    }

    class PodConfig {
        +PodEndpoint endpoint
        +str namespace
        +label: str    [property]
        +project: str  [property]
    }

    class CommandResult {
        +str command
        +str output
        +int|None exit_code
        +str pod_label
        +BaseException|None error  [excluded from serialisation]
        +succeeded: bool  [property]
        +failed: bool     [property]
        +raise_on_error()
    }

    PodConfig "1" --> "1" PodEndpoint : contains
    PodEndpoint "1" --> "1" PodIdentity : owns
    PodEndpoint "1" --> "1" ProviderSpec : delegates to
```

### `PodEndpoint.from_url`

```python
endpoint = PodEndpoint.from_url(wss_url, provider)
# Calls provider.parse_url(wss_url) → (identity, token)
# Returns PodEndpoint(identity=identity, provider=provider, token=token)
```

### `PodEndpoint.token`

Stored as `pydantic.SecretStr` — prevents the token from appearing in logs, `repr`, or accidental serialisation. Use `.get_secret_value()` to retrieve the raw string (done internally by `wss_schema`).

`PodEndpoint.from_url` with `KubernetesProvider` returns an empty-string token (the Bearer token is not embedded in K8s exec URLs). The validator accepts an empty string in this case; callers must supply the token separately when constructing the `PodEndpoint` directly.

### `PodEndpoint.wss_schema`

Computed property — calls `provider.build_wss_schema(identity, token.get_secret_value())` on each access. Resolved once per `connect()` call inside `PodSession`.

---

## 6. Exception Hierarchy

```mermaid
classDiagram
    class PodClientError
    class PodNotFoundError {
        +str alias
        +list~str~ available
    }
    class PodConnectionError {
        +str pod_label
        +str reason
    }
    class PodNotConnectedError {
        +str pod_label
    }
    class PodCommandError {
        +str pod_label
        +str command
        +int|None exit_code
        +str output
    }
    class PodCommandTimeoutError {
        +str pod_label
        +str command
        +float timeout
    }
    class PodConfigValidationError {
        +str field
        +object value
        +str reason
    }
    class PodURLParseError {
        +str url
        +str reason
    }
    class NamespaceDetectionError {
        +str reason
    }

    PodClientError <|-- PodNotFoundError
    PodClientError <|-- PodConnectionError
    PodClientError <|-- PodNotConnectedError
    PodClientError <|-- PodCommandError
    PodClientError <|-- PodCommandTimeoutError
    PodClientError <|-- PodConfigValidationError
    PodClientError <|-- PodURLParseError
    PodClientError <|-- NamespaceDetectionError
```

---

## 7. Connection State Machine

```mermaid
stateDiagram-v2
    [*] --> DISCONNECTED : __init__

    DISCONNECTED --> CONNECTING : connect()
    CLOSED --> RECONNECTING: run() [auto_reconnect=True]
    RECONNECTING --> CONNECTING: _connect_locked()

    CONNECTING --> CONNECTED : WebSocket open\n+ provider.init_shell\n+ namespace resolved
    CONNECTING --> CLOSED : any error during connect

    CONNECTED --> CLOSING : close()
    CLOSING --> CLOSED : WebSocket closed

    CLOSED --> [*]
```

`ConnectionState` is a `StrEnum` with values: `disconnected`, `connecting`,
`reconnecting`, `connected`, `closing`, `closed`.

`is_connected` is `True` only when state is `CONNECTED` **and** `_ws is not None`.

Calling `connect()` manually from `CLOSED` state without `auto_reconnect=True` raises `PodNotConnectedError`. Use a fresh `PodSession` instance to reconnect after an explicit `close()`.

The `RECONNECTING` state is entered by `_ensure_connected_locked` when
`auto_reconnect=True` and the session is not connected. It transitions to `CONNECTING`
when the actual connection attempt begins.

---

## 8. Session Lifecycle

```mermaid
sequenceDiagram
    participant User
    participant PodSession
    participant Provider
    participant WebSocket
    participant Pod

    User->>PodSession: async with PodSession(endpoint) as s
    PodSession->>PodSession: connect()
    PodSession->>PodSession: schema = endpoint.wss_schema
    PodSession->>WebSocket: ws_connect(schema.url, subprotocols=..., headers=...)
    WebSocket->>Pod: TCP + TLS + WS handshake
    PodSession->>Provider: init_shell(ws, schema)
    Provider->>Pod: shell initialisation
    Pod-->>Provider: ready
    PodSession->>Provider: detect_namespace(ws, identity, schema)
    Provider->>Pod: namespace probe
    Pod-->>Provider: namespace string
    PodSession-->>User: session ready (state=CONNECTED)

    User->>PodSession: await s.run("ls -la")
    PodSession-->>User: CommandResult

    User->>PodSession: __aexit__
    PodSession->>WebSocket: close()
    WebSocket->>Pod: WS close frame
```

### `PodSession` construction options

| Parameter         | Type          | Default  | Description                                     |
|-------------------|---------------|----------|-------------------------------------------------|
| `endpoint`        | `PodEndpoint` | required | Connection target (identity + provider + token) |
| `namespace`       | `str \| None` | `None`   | Override provider namespace detection           |
| `connect_timeout` | `float`       | `15.0` s | Timeout for the entire connect phase            |
| `auto_reconnect`  | `bool`        | `False`  | Reconnect on next `run()` if disconnected       |
| `insecure`        | `bool`        | `False`  | Skip TLS certificate verification               |

### `PodSession.from_url`

```python
session = PodSession.from_url(wss_url, provider, namespace=None, ...)
# Equivalent to: PodSession(PodEndpoint.from_url(wss_url, provider), ...)
```

---

## 9. Command Execution Flow

```mermaid
flowchart TD
    A[run / run_many called] --> B[acquire _lock]
    B --> C[_ensure_connected_locked]
    C --> D{is_connected?}
    D -- Yes --> E[proceed]
    D -- No, auto_reconnect=False --> ERR1[PodNotConnectedError]
    D -- No, auto_reconnect=True --> F{reconnect attempts < MAX?}
    F -- No --> ERR2[PodConnectionError max attempts]
    F -- Yes --> G[exponential backoff sleep]
    G --> H[_connect_locked]
    H --> E

    E --> I{command empty?}
    I -- Yes --> RET0[CommandResult exit_code=0 output='']
    I -- No --> J[wrap command with sentinels]
    J --> K[ws.send wrapped command]
    K --> L[_recv_until exit_sentinel\nwith asyncio.timeout]
    L --> M{timeout?}
    M -- Yes --> ERR3[PodCommandTimeoutError]
    M -- No --> N[_parse_command_output]
    N --> O[CommandResult]
    O --> P{check=True?}
    P -- Yes, exit≠0 --> ERR4[PodCommandError]
    P -- No / exit=0 --> DONE[return CommandResult]
```

### `run_many` behaviour

- Acquires `_lock` **per command** — other coroutines can call `run()` or `close()` between iterations.
- **Non-atomic**: because the lock is released between commands, another coroutine may interleave its own `run()` call. The remote shell is stateful (working directory, environment variables), so callers must not rely on isolation between commands when concurrent access is possible.
- `stop_on_error=True` → re-raises the first `PodClientError`.
- `stop_on_error=False` (default) → captures errors into `CommandResult(error=exc, exit_code=None)` and continues.
- When `check=True` and `stop_on_error=False`: a non-zero exit code raises `PodCommandError` immediately (check takes priority).

---

## 10. Registry & Session Factory

```mermaid
classDiagram
    class PodRegistry {
        -dict~str,PodEndpoint~ _endpoints
        +register(alias, endpoint)
        +register_from_url(alias, url, provider)
        +unregister(alias)
        +get_endpoint(alias) PodEndpoint
        +get_by_service(service) dict
        +get_by_provider(provider_name) dict
        +session(alias, namespace, connect_timeout, auto_reconnect) PodSession
        +list_pods(provider, token, **kwargs) list~PodIdentity~
        +aliases: list~str~    [property]
        +services: list~str~   [property]
        +providers: list~str~  [property]
        +__len__() int
        +__contains__(alias) bool
    }
```

`PodRegistry.session()` is a **factory** — it calls `get_endpoint(alias)` then constructs a fresh `PodSession`. The registry does **not** own or track sessions.

`PodRegistry.list_pods(provider, token)` calls `provider.list_pods(token)`, then auto-registers each discovered pod under the alias `"{provider.name}/{pod_name}"`.

---

## 11. Shell Initialisation Protocol

Shell initialisation is **fully delegated to the provider** via `provider.init_shell(ws, schema)`.

### PlainTTY implementation (plain-text PTY)

```mermaid
sequenceDiagram
    participant PlainTTYProvider
    participant Pod Shell

    PlainTTYProvider->>Pod Shell: (WebSocket open — shell spawns)
    Pod Shell-->>PlainTTYProvider: banner / initial prompt (drained with 0.5 s idle timeout)

    PlainTTYProvider->>Pod Shell: PS1=''\nstty -echo cols {cols}\necho '__READY_{token}__'\n
    Pod Shell-->>PlainTTYProvider: (echo suppressed output + ready sentinel)
    PlainTTYProvider->>PlainTTYProvider: _recv_until(ready_sentinel) — discard all
    Note over PlainTTYProvider: Shell is now silent, prompt-free, correct width
```

**Phase 1** — `_drain_idle`: reads frames until a 0.5 s gap, discarding the login banner.
**Phase 2** — atomic init payload: suppresses PS1, disables echo, sets terminal width (`cols` from `WssSchema.extra`), then probes with a unique ready sentinel.

### Kubernetes implementation

Not yet implemented — `KubernetesProvider.init_shell` raises `NotImplementedError`. Binary channel framing (`v4.channel.k8s.io`) requires reading/writing prefixed binary frames.

> **Note:** Namespace detection runs inside the same `asyncio.timeout(connect_timeout)` block as the WebSocket handshake and shell init. The timeout is shared across all phases; there is no independent sub-timeout for namespace detection.

---

## 12. Sentinel Protocol

Every command uses **two** cryptographically random sentinels generated by `_make_sentinels()`:

```
__OUT_{token}__    ← marks end of stdout/stderr
__EXIT_{token}__   ← marks end of exit-code line
```

Wire format sent to the pod shell:

```sh
{user_command} 2>&1
echo '__OUT_{token}__'
echo $?
echo '__EXIT_{token}__'
```

Parsing (`_parse_command_output`):

```
raw_output
  ├─ [everything before __OUT__]   → output (rstrip "\n" only — leading/trailing whitespace preserved)
  ├─ __OUT_{token}__
  ├─ [first digit-only line]       → exit_code (int)
  └─ __EXIT_{token}__
```

ANSI escape sequences are stripped from all received text via `ANSI_ESCAPE_RE`.

`_recv_until` enforces a `_RECV_MAX_CHARS` (10 MiB) per-response **character** cap (Unicode code points, not UTF-8 bytes) — if the sentinel is not found before the limit is reached a `RuntimeError` is raised, preventing unbounded memory growth from a misbehaving pod. The parameter is named `max_chars` in the implementation.

> This protocol applies to plain-text PTY providers (PlainTTY). Binary-framed providers (Kubernetes) use a different framing mechanism and will require a separate command execution path.

---

## 13. Reconnection Strategy

```mermaid
flowchart LR
    A[run called, not connected] --> B{auto_reconnect?}
    B -- No --> FAIL[PodNotConnectedError]
    B -- Yes --> C{_reconnect_count >= MAX_RECONNECT_ATTEMPTS=3?}
    C -- Yes --> FAIL2[PodConnectionError]
    C -- No --> D{_reconnect_count > 0?}
    D -- Yes --> E["sleep(2.0 ** _reconnect_count)"]
    D -- No --> F[connect immediately]
    E --> F
    F --> G[_connect_locked]
    G --> H{success?}
    H -- Yes --> I[_reconnect_count = 0]
    H -- No --> J[_reconnect_count += 1] --> FAIL3[propagate exception]
```

Back-off schedule:

| Attempt | Sleep before                |
|---------|-----------------------------|
| 1st     | 0 s                         |
| 2nd     | 2.0 s                       |
| 3rd     | 4.0 s                       |
| 4th+    | `PodConnectionError` raised |

`_reconnect_count` is incremented **after** a failed attempt (not before), so the count always reflects the number of actual network calls made. On success `_connect_locked` resets it to `0`. On explicit `close()`, `_close_locked` also resets `_reconnect_count` to `0` so that a subsequent `connect()` (with `auto_reconnect=True`) always starts from a clean counter.

---

## 14. Public API Surface

Exported from `src/podwrangler/__init__.py`:

| Symbol                     | Kind           | Description                                                   |
|----------------------------|----------------|---------------------------------------------------------------|
| `PodSession`               | class          | Async WebSocket session; primary entry point                  |
| `PodRegistry`              | class          | Alias-based pod catalogue and session factory                 |
| `PodEndpoint`              | Pydantic model | Immutable connection parameters (identity + provider + token) |
| `PodConfig`                | Pydantic model | Endpoint + resolved namespace                                 |
| `CommandResult`            | Pydantic model | Result of a single command execution                          |
| `PodIdentity`              | Pydantic model | Canonical K8s-style pod descriptor                            |
| `WssSchema`                | Pydantic model | Resolved WebSocket connection specification                   |
| `ProviderSpec`             | Protocol       | Structural interface all providers must satisfy               |
| `PlainTTYProvider`         | class          | PlainTTY plain-text PTY provider                              |
| `KubernetesProvider`       | class          | Kubernetes exec API provider (stub)                           |
| `ConnectionState`          | StrEnum        | Session state values                                          |
| `PodClientError`           | exception      | Base for all library errors                                   |
| `PodNotFoundError`         | exception      | Unknown alias in registry                                     |
| `PodConnectionError`       | exception      | WebSocket / network failure                                   |
| `PodNotConnectedError`     | exception      | Operation on disconnected session                             |
| `PodCommandError`          | exception      | Non-zero exit code (when `check=True`)                        |
| `PodCommandTimeoutError`   | exception      | Command exceeded timeout                                      |
| `PodConfigValidationError` | exception      | Invalid model field value                                     |
| `PodURLParseError`         | exception      | Malformed provider WSS URL                                    |
| `NamespaceDetectionError`  | exception      | Could not resolve K8s namespace                               |

---

## 15. Constants & Tunables

Defined in `consts.py` — all `Final`, none mutable at runtime:

| Constant                  | Value                                                 | Purpose                                                                                                               |
|---------------------------|-------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------|
| `DEFAULT_TERMINAL_COLS`   | `220`                                                 | Default terminal width (PlainTTY provider default)                                                                    |
| `DEFAULT_CONNECT_TIMEOUT` | `15.0` s                                              | `asyncio.timeout` for full connect phase                                                                              |
| `DEFAULT_COMMAND_TIMEOUT` | `30.0` s                                              | `asyncio.timeout` per `run()` call                                                                                    |
| `MAX_RECONNECT_ATTEMPTS`  | `3`                                                   | Hard cap on auto-reconnect tries                                                                                      |
| `RECONNECT_BACKOFF_BASE`  | `2.0`                                                 | Base for exponential back-off (`base ** attempt`)                                                                     |
| `_BANNER_IDLE_TIMEOUT`    | `0.5` s                                               | Idle gap that ends banner drain (PlainTTY Phase 1)                                                                    |
| `_RECV_MAX_CHARS`         | `10 MiB`                                              | Per-response character cap in `_recv_until` (`max_chars`); raises `PodConnectionError` if exceeded                    |
| `_RECV_MAX_FRAME_CHARS`   | `2 MiB`                                               | Per-frame character cap in `_recv_frame`; raises `PodConnectionError` if exceeded                                     |
| `K8S_NAMESPACE_FILE`      | `/run/secrets/kubernetes.io/serviceaccount/namespace` | K8s downward-API namespace file                                                                                       |
| `ANSI_ESCAPE_RE`          | compiled regex                                        | Strips ANSI/VT100 escape sequences                                                                                    |
| `PLAINTTY_WSS_RE`         | compiled regex                                        | Validates and extracts `service_id` from PlainTTY WSS URL; end-anchored (`$`) to reject URLs with extra path segments |

---

## 16. Design Decisions

| Decision                                                | Rationale                                                                                                                                                                                                                                                                                 |
|---------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| **`ProviderSpec` as a structural Protocol**             | No inheritance required — third-party providers implement the interface without coupling to library internals. `@runtime_checkable` allows `isinstance` checks where needed.                                                                                                              |
| **`PodIdentity` follows K8s conventions**               | The canonical data model is K8s-native (namespace, pod, container, cluster). Each provider maps its own schema to/from this standard, keeping core logic provider-agnostic.                                                                                                               |
| **`cols` in `PodIdentity`**                             | Terminal width parsed from a PlainTTY URL is stored in `PodIdentity.cols` so that `build_wss_schema` can reproduce the exact same width without mutating provider state. The provider's `self.cols` remains the default for identities constructed without a URL.                         |
| **`WssSchema.extra` for provider metadata**             | Provider-specific connection data (PlainTTY `service_id`, K8s `bearer_token`) lives in `extra` rather than polluting the generic schema. Consumers that need it can access it by knowing the concrete provider type.                                                                      |
| **Bearer token in `Authorization` header**              | Kubernetes API servers expect Bearer tokens as HTTP headers, not URL query params. `PodSession._connect_locked` reads `schema.extra["bearer_token"]` and injects it via `additional_headers`.                                                                                             |
| **Frozen Pydantic models**                              | Immutability prevents accidental mutation of shared config; Pydantic provides schema validation, serialisation, and IDE-friendly type inference out of the box.                                                                                                                           |
| **Sentinel-based I/O**                                  | Plain-text PTY streams have no framing protocol. Unique random sentinels are the only reliable way to delimit command output and exit codes without modifying the remote shell.                                                                                                           |
| **Single asyncio lock per session**                     | All state-mutating operations (`connect`, `close`, `run`) acquire `_lock`, preventing concurrent state corruption without requiring external synchronisation.                                                                                                                             |
| **`run_many` acquires lock per command**                | The lock is re-acquired for each command rather than held for the entire batch. This allows concurrent `run()` or `close()` calls to interleave between commands, avoiding starvation on long batches. Callers that need atomicity across a sequence must manage their own external lock. |
| **`_reconnect_count` incremented after failure**        | Incrementing after a failed `_connect_locked` call (not before) ensures the count accurately reflects actual network attempts, preventing the "max attempts" error from firing one attempt early.                                                                                         |
| **Token redacted in logged URLs**                       | `_connect_locked` strips `?token=…` query parameters before passing the URL to the logger, preventing PlainTTY credentials from appearing in log files or proxy access logs.                                                                                                              |
| **`WssSchema.__repr__` redacts `bearer_token`**         | The K8s Bearer token stored in `WssSchema.extra` is replaced with `***` in `repr` output, preventing accidental credential exposure when schemas are logged or printed.                                                                                                                   |
| **`WssSchema.model_serializer` redacts `bearer_token`** | Pydantic's default `model_dump()` / `model_dump_json()` would expose the raw token. A `@model_serializer` override replaces `bearer_token` with `***` in all serialised output.                                                                                                           |
| **`PodCommandError.exit_code` typed `int \| None`**     | `_parse_command_output` returns `None` when the exit-code line is missing or malformed. Typing the exception field as `int \| None` prevents a runtime type violation when `raise_on_error()` constructs the error.                                                                       |
| **`_close_locked` resets `_reconnect_count`**           | Resetting the counter on explicit `close()` ensures that a subsequent `connect()` call (with `auto_reconnect=True`) always starts from zero, rather than inheriting a stale count from a previous reconnect sequence.                                                                     |
| **`ws.send()` covered by `asyncio.timeout`**            | The `asyncio.timeout(timeout)` block in `_run_locked` wraps both `ws.send()` and `_recv_until`, so a stalled server cannot block the send path indefinitely.                                                                                                                              |
| **`_namespace` reset on connect failure**               | On any exception in `_connect_locked`, `_namespace` is reset to `_namespace_override` (the caller-supplied value, or `None`). This prevents a stale detected namespace from being visible via `session.config` when the session is in `CLOSED` state.                                     |
| **Registry does not own sessions**                      | Keeps the registry lightweight and stateless with respect to connection lifecycle. Callers manage session lifetimes explicitly.                                                                                                                                                           |
| **`error` field excluded from serialisation**           | `BaseException` is not JSON-serialisable. Marking it `exclude=True` keeps `CommandResult.model_dump()` clean while still allowing callers to inspect the raw exception.                                                                                                                   |
| **`StrEnum` for `ConnectionState`**                     | Values are usable directly as strings in log messages and `__repr__` without `.value` boilerplate, while still being type-safe enum members.                                                                                                                                              |
