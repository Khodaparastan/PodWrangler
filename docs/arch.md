# podwrangler — Architecture

|                     |                                                                  |
|---------------------|------------------------------------------------------------------|
| **Document status** | Living — updated alongside code                                  |
| **Audience**        | Library contributors, integrators, operators, security reviewers |
| **Python target**   | CPython ≥ 3.13                                                   |
| **Conforms to**     | arc42 §1–12 (adapted), C4 levels 1–3, ADR conventions            |
| **Last updated**    | 2026-04-23                                                       |

---

## Table of contents

1. [Introduction & Goals](#1-introduction--goals)
2. [Architecture Constraints](#2-architecture-constraints)
3. [System Scope & Context](#3-system-scope--context)
4. [Solution Strategy](#4-solution-strategy)
5. [Building Block View](#5-building-block-view)
6. [Runtime View](#6-runtime-view)
7. [Deployment View](#7-deployment-view)
8. [Crosscutting Concepts](#8-crosscutting-concepts)
9. [Architecture Decisions (ADRs)](#9-architecture-decisions-adrs)
10. [Quality Requirements](#10-quality-requirements)
11. [Risks & Technical Debt](#11-risks--technical-debt)
12. [Glossary](#12-glossary)

---

## 1. Introduction & Goals

### 1.1 What podwrangler is

`podwrangler` is an **async, provider-agnostic Kubernetes pod management and execution
library over WebSocket**, with first-class support for:

* A stable REST-friendly exception → HTTP mapping (`integrations/http`).
* A **session pool** with refcount / idle-TTL / LRU eviction (`session/pool.py`).
* A **structured audit log** of every forwarded byte (`session.types.AuditEvent`).
* A transparent **WebSocket proxy** for browser terminals (`session/proxy.py`).
* A bidirectional **interactive stream** bound to a live pod session (
  `session/stream.py`).
* An alias-keyed **registry** of `(Provider, PodIdentity, Credentials)` triples (
  `registry/`).

It is **not** a kubectl replacement. It targets programmatic, long-running, multi-tenant
workloads where the same pod exec endpoint must be reached through multiple wire
shapes (native K8s, PlainTTY, custom reverse proxies, ...).

### 1.2 Primary goals

| #  | Goal                                        | How it's met                                                                                                         |
|----|---------------------------------------------|----------------------------------------------------------------------------------------------------------------------|
| G1 | **One exec abstraction, many wire shapes**  | Two orthogonal seams: `SchemaMapping` (URL) + `Transport` (framing + auth + shell-init).                             |
| G2 | **Zero subclass explosion for new vendors** | `Provider` is a frozen dataclass; new vendors are *instances*, not subclasses.                                       |
| G3 | **Strict typing, no runtime cost**          | py313 `type` aliases, `Protocol` + `@runtime_checkable`, `Final`, `ClassVar`.                                        |
| G4 | **Safe by default**                         | `insecure=False`, secrets via `SecretStr`, query tokens redacted in logs, `extra="forbid"` on value objects.         |
| G5 | **Async all the way down**                  | Every I/O touchpoint is `async`; no sync shims.                                                                      |
| G6 | **Deterministic error surface**             | All failures flow through `PodClientError` hierarchy and map cleanly to HTTP.                                        |
| G7 | **Testability**                             | Pure schema/codec layer; `ProxyClient` / `StreamClient` / `AuditLog` are `Protocol`s that accept queue-backed fakes. |

### 1.3 Non-goals

* Implementing a full Kubernetes client (no Deployment/Pod CRUD, no watch).
* Tokens discovery / rotation agent — we *consume* `TokenProvider`s, we don't run them.
* Replacing `kubectl port-forward` / `kubectl logs` (use the K8s API for those).
* Windows-native PTY (the CLI `StdioStreamClient` is POSIX-only by design).

### 1.4 Stakeholders

| Role                  | Cares about                                                                   |
|-----------------------|-------------------------------------------------------------------------------|
| **Library user**      | Clean imports, stable public surface, typed errors, ergonomic `async with`.   |
| **Platform operator** | Audit log, resource caps (`RECV_MAX_CHARS`, pool limits), TLS defaults.       |
| **Security reviewer** | Secret handling, URL redaction, default verify mode, mTLS material lifecycle. |
| **Contributor**       | Layer discipline, Protocols, no circular imports, one seam per concern.       |

---

## 2. Architecture Constraints

### 2.1 Technical constraints

| Constraint                     | Rationale                                                                                                              |
|--------------------------------|------------------------------------------------------------------------------------------------------------------------|
| **Python ≥ 3.13**              | Uses PEP 695 `type` aliases, `StrEnum`, structural `Protocol`, `Self` typing, `asyncio.timeout()` context manager.     |
| **Pydantic v2**                | `SecretStr` redaction semantics, `model_config = ConfigDict(frozen=True, extra="forbid")`, `Field`-in-`Annotated`.     |
| **`websockets` ≥ 12**          | `websockets.asyncio.client.connect`, `ClientConnection` at the package root, `recv()` returning `Data = str \| bytes`. |
| **`httpx` async client**       | Discovery layer, pluggable verify modes.                                                                               |
| **No YAML hard dep**           | PyYAML is optional; JSON kubeconfigs are accepted when PyYAML is absent.                                               |
| **One event loop per session** | We never assume a shared loop; per-loop locks are keyed by `WeakKeyDictionary`.                                        |

### 2.2 Organisational constraints

* **Public surface is covered by semver.** The `__all__` of every package listed in §5
  is the contract.
* **No import cycles** — enforced by the layering in §5.1. CI should run
  `pytest --import-mode=importlib` and `python -X importtime`.
* **Typing is strict.** The library ships `py.typed`; `mypy --strict` and `pyright` must
  both pass.
* **Secrets never appear in a stored URL**, never in `__repr__`, never in serialised
  JSON.

### 2.3 Conventions

* **Frozen value objects**: every dataclass whose identity is its data uses
  `@dataclass(frozen=True, slots=True)`.
* **`__slots__` on hot classes** to keep per-instance memory predictable (e.g.
  `PodSession`, `StreamSession`).
* **Private helpers prefixed with `_`**; module-private constants `UPPER_SNAKE`.
* **Exception attributes are `Final`**, populated in `__init__`, consumable by handlers
  without reparsing `str(exc)`.

---

## 3. System Scope & Context

### 3.1 Level-1 context diagram (C4 "System Context")

```mermaid
C4Context
    title podwrangler — System Context
    Person(dev, "Application / CLI")
    System(pw, "podwrangler", "Async K8s pod exec & proxy")
    System_Ext(k8s, "Kubernetes API server", "native /exec endpoint")
    System_Ext(proxy, "Reverse-proxy vendor", "PlainTTY /  custom")
    System_Ext(creds, "Credential plugin", "exec-plugin / kubeconfig / mTLS")
    System_Ext(browser, "Browser / xterm.js", "WebSocket client")
    Rel(dev, pw, "PodSession.run(cmd)\nStreamSession / ProxySession")
    Rel(pw, k8s, "wss://…/api/v1/namespaces/{ns}/pods/{pod}/exec", "v4.channel.k8s.io")
    Rel(pw, proxy, "wss://{host}/exec/{service_id}/", "raw PTY")
    Rel(pw, creds, "async TokenProvider()", "subprocess / file")
    Rel(browser, pw, "WebSocket (via ProxySession)", "raw frames")
```

**ASCII fallback**:

```
 ┌──────────────┐      ┌──────────────┐      ┌─────────────────────┐
 │  App / CLI   │─────►│  podwrangler │─────►│  K8s API / proxy    │
 └──────────────┘      │              │      └─────────────────────┘
                       │              │      ┌─────────────────────┐
 ┌──────────────┐      │              │◄─────│  TokenProvider      │
 │ Browser xterm│─────►│              │      │  exec-plugin / kube │
 └──────────────┘      └──────────────┘      └─────────────────────┘
```

### 3.2 External interfaces

| Interface              | Direction        | Transport                    | Contract                                                |
|------------------------|------------------|------------------------------|---------------------------------------------------------|
| **Pod exec**           | out              | `wss://`                     | v4.channel.k8s.io **or** raw PTY (text)                 |
| **Pod discovery**      | out              | `https://`                   | K8s pods list, chunk-paginated, **or** vendor JSON list |
| **Credential supply**  | in (callback)    | async Python call            | `TokenProvider() -> SecretStr`                          |
| **Audit sink**         | out (callback)   | sync `write` + async `flush` | `AuditLog` protocol                                     |
| **Browser client**     | in               | `ws://` frames               | Opaque bytes/str; optional JSON resize event            |
| **HTTP error mapping** | out (library fn) | `http.HTTPStatus` + dict     | `http_status_for(exc)` + `error_payload(exc)`           |

---

## 4. Solution Strategy

### 4.1 Five guiding strategy statements

> **S1. Two seams, not ten.**
> Every provider difference collapses onto `SchemaMapping` (URL) and `Transport` (
> framing + auth + shell). Discovery is an optional third seam, not a first-class axis.

> **S2. Providers are data.**
> A `Provider` is a frozen dataclass composing a schema + transport + discovery. Adding
> a provider is one function call, not a subclass.

> **S3. Secrets flow sideways.**
> `Credentials` is a value object produced by the caller, consumed only by the
`Authenticator` at dial time. It is never embedded in a URL that gets stored or logged.

> **S4. Layers are strictly one-way.**
> `core` depends on nothing; `wire` depends only on `core`; `auth` depends only on
`core`; `providers` depends on `core + wire + auth`; `session` depends on `providers`;
`registry`/`integrations` are leaves. Violations are import-time errors.

> **S5. All failure paths are typed.**
> Every I/O error raises a subclass of `PodClientError`. The HTTP integration layer is a
> pure function of that hierarchy.

### 4.2 Key patterns

| Pattern                                     | Where                                                                                                                                                 | Why                                                              |
|---------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------|------------------------------------------------------------------|
| **Strategy** (runtime-checkable `Protocol`) | `SchemaMapping`, `Transport`, `Authenticator`, `ShellInit`, `NamespaceDetector`, `Discovery`, `AuditLog`, `StreamClient`, `ProxyClient`, `FrameCodec` | Zero-cost abstraction; any object with the right shape is valid. |
| **Composition over inheritance**            | `Provider`, `BaseTransport`                                                                                                                           | No class explosion for vendor variants.                          |
| **Value object**                            | `PodIdentity`, `Credentials`, `CommandResult`, `DialRequest`, `PodEntry`, `AuditEvent`                                                                | Frozen, hashable, safe to share across tasks.                    |
| **Factory function**                        | `kubeconfig_provider`, `proxy_provider`, `plaintty`, `build_k8s_transport`, `build_raw_pty_transport`, `proxy_connect`                                | Ergonomic shortcuts; zero state.                                 |
| **Async context manager**                   | `PodSession`, `PodSessionManager.acquire()`                                                                                                           | Deterministic cleanup under cancellation.                        |
| **Refcounted pool + LRU eviction**          | `PodSessionManager`                                                                                                                                   | Shared sessions, idle reaper, bounded resources.                 |
| **Two-phase sentinel dance**                | `K8sShellInit`, `PTYShellInit`                                                                                                                        | Survive the PTY echo window before `stty -echo` lands.           |
| **Rolling-tail sentinel match**             | `PodSession._recv_until_text`, `wire.utils.recv_until`                                                                                                | O(n) cross-frame detection; no O(n²) scans.                      |
| **Protocol-based testability**              | Queue-backed `StreamClient` / `ProxyClient` fakes                                                                                                     | Integration tests without a real WebSocket.                      |

---

## 5. Building Block View

### 5.1 Package topology (Level-2 C4 "Container")

```
┌──────────────────────────────────────────────────────────────────────────┐
│                         podwrangler (library)                            │
│                                                                          │
│   ┌────────────────────────┐   ┌────────────────────────────────────┐    │
│   │  registry              │   │  integrations.http                 │    │
│   │  ─ PodRegistry         │   │  ─ http_status_for / error_payload │    │
│   │  ─ PodEntry            │   │  ─ constants                       │    │
│   └─────────┬──────────────┘   └──────────────┬─────────────────────┘    │
│             │                                 │                          │
│             ▼                                 ▼                          │
│   ┌──────────────────────────────────────────────────────────────────┐   │
│   │  session                                                         │   │
│   │  ─ PodSession (sentinel-wrapped exec, auto-reconnect)            │   │
│   │  ─ PodSessionManager (pool)                                      │   │
│   │  ─ StreamSession (bidirectional, codec-aware)                    │   │
│   │  ─ ProxySession  (transparent raw-frame passthrough)             │   │
│   │  ─ AuditEvent / AuditLog / Direction                             │   │
│   └──────────────────────────────┬───────────────────────────────────┘   │
│                                  │                                       │
│                                  ▼                                       │
│   ┌──────────────────────────────────────────────────────────────────┐   │
│   │  providers                                                       │   │
│   │  ─ Provider                                                      │   │
│   │  ─ SchemaMapping  (K8sExecSchema, TemplatedWssSchema)            │   │
│   │  ─ Transport      (BaseTransport, authenticators, shell-init)    │   │
│   │  ─ Discovery      (K8sApiDiscovery, RestDiscovery, NullDiscovery)│   │
│   └──────────┬─────────────────────────────────────┬─────────────────┘   │
│              │                                     │                     │
│              ▼                                     ▼                     │
│   ┌──────────────────────┐     ┌────────────────────────────────────┐    │
│   │  wire                │     │  auth                              │    │
│   │  ─ FrameCodec        │     │  ─ TokenProvider                   │    │
│   │  ─ Channel enum      │     │  ─ kubeconfig / exec-plugin        │    │
│   │  ─ recv_until / util │     │  ─ mTLS context builders           │    │
│   └──────────┬───────────┘     └────────────────────┬───────────────┘    │
│              │                                      │                    │
│              ▼                                      ▼                    │
│   ┌──────────────────────────────────────────────────────────────────┐   │
│   │  core  (foundation — no I/O, no sibling imports)                 │   │
│   │  ─ constants  ─ enums  ─ credentials  ─ exceptions               │   │
│   │  ─ identity   ─ models ─ types                                   │   │
│   └──────────────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────────────────┘
```

**Dependency rule**: arrows point downward only. A package never imports upward.

### 5.2 Package responsibilities (Level-3 C4 "Component")

#### 5.2.1 `core`

| Module           | Responsibility               | Key exports                                                               |
|------------------|------------------------------|---------------------------------------------------------------------------|
| `constants.py`   | Numerical & regex invariants | `ANSI_ESCAPE_RE`, `RECV_MAX_CHARS`, `DEFAULT_*_TIMEOUT`, reconnect policy |
| `enums.py`       | Lifecycle state machine      | `ConnectionState` + `is_active`/`is_terminal`/`can_connect`               |
| `credentials.py` | Auth material value object   | `Credentials` (with `fingerprint()`)                                      |
| `exceptions.py`  | Typed error hierarchy        | `PodClientError` + 9 subclasses                                           |
| `identity.py`    | Pod-descriptor value object  | `PodIdentity`, `derive_service`                                           |
| `models.py`      | Command result value object  | `CommandResult`                                                           |
| `types.py`       | Annotated scalar aliases     | `NonEmptyStr`, `Port`, `PositiveInt`, `Timeout`                           |

**Invariant**: this package imports nothing from its siblings.

#### 5.2.2 `wire`

| Module         | Responsibility                                                                                                    |
|----------------|-------------------------------------------------------------------------------------------------------------------|
| `codec.py`     | The `FrameCodec` protocol + 3 concrete codecs (K8s channel, raw PTY, stripped binary)                             |
| `utils.py`     | Shared helpers: `recv_until`, `drain_idle`, `clean_text`, `shell_quote`, `make_sentinels`, `parse_command_output` |
| `types.py`     | `Channel` enum (STDIN/STDOUT/STDERR/ERROR/RESIZE)                                                                 |
| `constants.py` | Wire-level caps derived from `core.constants`                                                                     |

#### 5.2.3 `auth`

| Module           | Responsibility                                                                                                                    |
|------------------|-----------------------------------------------------------------------------------------------------------------------------------|
| `types.py`       | `TokenProvider` async callable alias                                                                                              |
| `kubeconfig.py`  | Read `user.token` / `user.tokenFile` from kubeconfig; YAML-preferred, JSON-fallback                                               |
| `exec_plugin.py` | Run a `client.authentication.k8s.io/v1` exec plugin; cache per `expirationTimestamp - 30s`; per-loop lock via `WeakKeyDictionary` |
| `tls.py`         | Build hostname-verifying `ssl.SSLContext` from files or in-memory PEM; wipe temp key material                                     |
| `constants.py`   | `EXP_SKEW_SECONDS`, `DEFAULT_PLUGIN_TIMEOUT`                                                                                      |

#### 5.2.4 `providers`

| Module         | Responsibility                                                                                                                                            |
|----------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------|
| `types.py`     | All `Protocol`s + `VerifyMode` alias + `ProxyOptions` TypedDict                                                                                           |
| `schema.py`    | `K8sExecSchema`, `TemplatedWssSchema` — pure URL ↔ identity functions                                                                                     |
| `transport.py` | `BaseTransport` composing `FrameCodec` + `Authenticator` + `ShellInit` + `NamespaceDetector`; `build_k8s_transport` / `build_raw_pty_transport` factories |
| `discovery.py` | `K8sApiDiscovery` (paginated), `RestDiscovery` (vendor JSON), `NullDiscovery`                                                                             |
| `factory.py`   | `Provider` dataclass + `kubeconfig_provider` / `proxy_provider` / `plaintty`                                                                              |
| `constants.py` | `K8S_EXEC_SUBPROTOCOL`, sentinel caps, discovery defaults                                                                                                 |

**The two seams**:

```
                 ┌──────────────────────────────────────────┐
                 │              Provider                    │
                 │  ┌──────────────┐  ┌──────────────────┐  │
                 │  │ SchemaMapping │  │   Transport      │  │
                 │  │   (URL)      │  │ (framing + auth  │  │
                 │  │              │  │  + shell-init)   │  │
                 │  └──────┬───────┘  └────────┬─────────┘  │
                 │         │                   │            │
                 │         │          ┌────────┴─────────┐  │
                 │         │          │   FrameCodec     │  │
                 │         │          └──────────────────┘  │
                 │         │                                │
                 │  ┌──────┴────────┐     ┌──────────────┐  │
                 │  │   Discovery   │     │ Authenticator│  │
                 │  │   (optional)  │     └──────────────┘  │
                 │  └───────────────┘                       │
                 └──────────────────────────────────────────┘
```

#### 5.2.5 `session`

| Module         | Responsibility                                                                                                                  |
|----------------|---------------------------------------------------------------------------------------------------------------------------------|
| `session.py`   | `PodSession` — connection lifecycle, `run`, `run_many`, `attach`, `send_stdin`, `resize`, auto-reconnect, sentinel-wrapped exec |
| `pool.py`      | `PodSessionManager` — refcount pool, idle-TTL reaper, LRU eviction                                                              |
| `stream.py`    | `StreamSession` (3 pumps + heartbeat + backpressure queue), audit sinks, `stream_pod_output`                                    |
| `proxy.py`     | `ProxySession` — transparent raw-frame bridge, no codec, optional resize translation                                            |
| `types.py`     | All session-layer `Protocol`s + `AuditEvent` + `Direction` + callable aliases                                                   |
| `constants.py` | Tuning defaults (timeouts, queue sizes, frame caps)                                                                             |

#### 5.2.6 `registry` & `integrations.http`

| Module                           | Responsibility                                                                                                    |
|----------------------------------|-------------------------------------------------------------------------------------------------------------------|
| `registry/registry.py`           | Alias-keyed `(Provider, PodIdentity, Credentials)` catalogue + `PodSession` factory + discovery→register pipeline |
| `integrations/http/status.py`    | `PodClientError` → `HTTPStatus` map; JSON-safe `error_payload(exc)` with redaction + truncation                   |
| `integrations/http/constants.py` | Caps and URL-secret regex (single source of truth)                                                                |

### 5.3 Protocol catalogue

```
FrameCodec         : encode(channel, bytes) -> bytes|str
                     decode(frame)          -> (channel, bytes)
                     binary: ClassVar[bool]

SchemaMapping      : build(identity, creds) -> str
                     parse(url)             -> (identity, creds)
                     matches(url)           -> bool
                     name: ClassVar[str]

Authenticator      : apply(DialRequest, creds) -> None

ShellInit          : async init(ws, identity) -> None

NamespaceDetector  : async detect(ws, identity) -> str

Transport          : codec, subprotocols, authenticator, shell_init,
                     namespace_detector, prepare_dial(url, creds) -> DialRequest

Discovery          : async list_pods(creds, **kwargs) -> list[PodIdentity]

AuditLog           : write(AuditEvent) -> None
                     async flush() -> None

StreamClient       : async send(bytes), async recv() -> bytes|None,
                     async close()

ProxyClient        : async send_raw(bytes|str),
                     async recv_raw() -> bytes|str|None,
                     async close()

TokenProvider      : async () -> SecretStr
```

All are `@runtime_checkable`, allowing `isinstance(obj, Protocol)` for late-bound
plugin-style validation.

---

## 6. Runtime View

### 6.1 Connect + run — happy path

```mermaid
sequenceDiagram
    autonumber
    participant U as User code
    participant S as PodSession
    participant Sch as schema
    participant T as transport
    participant A as authenticator
    participant WS as websockets client
    participant K as Kubelet / proxy
    U ->> S: await connect()
    S ->> S: acquire self._lock
    S ->> Sch: build(identity, creds)
    Sch -->> S: url
    S ->> T: prepare_dial(url, creds)
    T ->> A: apply(req, creds)
    A -->> T: headers / subprotocols mutated
    T -->> S: DialRequest
    S ->> WS: ws_connect(url, ssl, headers, subprotocols)
    WS ->> K: WebSocket handshake
    K -->> WS: 101 Switching Protocols
    WS -->> S: ClientConnection
    S ->> T: shell_init.init(ws, identity)
    T ->> K: stty -echo, PS1='', echo stty_sentinel
    K -->> T: ...stty_sentinel...
    T ->> K: echo ready_sentinel
    K -->> T: ...ready_sentinel...
    T ->> T: namespace_detector.detect(...)
    T -->> S: namespace
    S -->> U: state=CONNECTED
    U ->> S: await run("ls -la")
    S ->> S: acquire lock
    S ->> S: make_sentinels() -> (out, exit)
    S ->> K: codec.encode(STDIN, "ls -la 2>&1, echo out, echo $?, echo exit")
    loop until exit_sentinel
        K -->> S: frame(s)
        S ->> S: codec.decode -> accumulate (rolling tail)
    end
    S ->> S: parse_command_output(raw, out, exit)
    S -->> U: CommandResult(command, output, exit_code, pod_label)
```

### 6.2 Auto-reconnect state machine

```
                ┌───────────────┐
                │ DISCONNECTED  │◄───────────────────────────┐
                └──────┬────────┘                            │
                   connect()                                 │
                       ▼                                     │
                ┌───────────────┐                            │
                │  CONNECTING   │──────fail──────► CLOSED ───┤
                └──────┬────────┘                            │
                   success                                   │
                       ▼                                     │
                ┌───────────────┐         run() fails        │
           ┌───►│   CONNECTED   │──(OSError/WsErr/Timeout)──►│
           │    └──────┬────────┘                            │
           │        close()                                  │
           │           ▼                                     │
           │    ┌───────────────┐                            │
           │    │    CLOSING    │                            │
           │    └──────┬────────┘                            │
           │           ▼                                     │
           │    ┌───────────────┐                            │
           │    │    CLOSED     │                            │
           │    └──────┬────────┘                            │
           │  auto_reconnect && attempts<max                 │
           │           ▼                                     │
           │    ┌───────────────┐                            │
           └────│ RECONNECTING  │                            │
                └───────────────┘                            │
                       │   (exceed max)                      │
                       └─────────────────────────────────────┘
```

**Backoff**: attempt \(n\) sleeps
\[
\text{delay}(n) = \min\!\big(\text{base}^{n},\, \text{cap}\big) + \mathcal{U}(0,
\text{jitter})
\]
with defaults `base = 2.0`, `cap = 30.0`, `jitter = 0.0`.

### 6.3 Pool — acquire / release / reap

```mermaid
sequenceDiagram
    participant C as Caller
    participant M as PodSessionManager
    participant E as Entry
    participant R as Reaper task
    C ->> M: async with acquire(provider, identity, creds)
    M ->> M: acquire self._lock
    alt key not present
        M ->> M: if len==max → pick LRU idle victim
        M ->> M: create Entry(session)& #59; refcount=1
    else key present
        M ->> M: entry.refcount += 1
    end
    M ->> M: release self._lock
    M ->> E: if not is_connected: await session.connect()
    M -->> C: yield session
    C ->> M: (exit)
    M ->> M: lock& #59; refcount-=1& #59; last_released_at=now
    alt idle_ttl <= 0 && refcount==0
        M ->> E: evict & close
    end

    R -->> M: every idle_ttl/2
    M ->> M: for each entry where now - last_released >= idle_ttl: evict
```

**Invariants**:

* `entry.refcount >= 0` always.
* A session is connected **before** yielding to the caller, or the acquire fails and the
  entry is removed.
* The reaper never evicts an entry with `refcount > 0`.

### 6.4 StreamSession — three pumps + heartbeat

```
 ┌─────────────┐    recv()     ┌─────────────┐   queue.put    ┌─────────────┐
 │  pod WS     │──────────────►│ pod_reader  │──────────────►│ asyncio.    │
 └─────────────┘   (via attach)│   task      │  (bounded)    │  Queue      │
                                └─────────────┘               └──────┬──────┘
                                                                     │
                                                                     ▼
                                                              ┌─────────────┐
                                                              │client_writer│
                                                              │   task      │
                                                              └──────┬──────┘
                                                                     │ client.send
                                                                     ▼
                                                              ┌─────────────┐
                                                              │   Client    │
                                                              │ (browser /  │
                                                              │  queue /    │
                                                              │   stdio)    │
                                                              └──────┬──────┘
                                                                     │ client.recv
                                                                     ▼
                                                              ┌─────────────┐
                                                              │client_reader│
                                                              │   task      │
                                                              └──────┬──────┘
                                                                     │ send_stdin
                                                                     ▼
 ┌─────────────┐    heartbeat    ┌─────────────┐      pod_session.send_stdin
 │ heartbeat   │────────────────►│  pod WS     │──────────────────────┘
 │   task      │  (b"\n" every N)└─────────────┘
 └─────────────┘
```

* `asyncio.wait(tasks, return_when=FIRST_COMPLETED)` — any task exiting cancels the
  rest.
* Backpressure: the pod reader awaits `queue.put`, which blocks when the queue is full →
  the pod socket naturally rate-limits.
* Exclusivity: one `StreamSession` per `PodSession`, enforced via
  `WeakValueDictionary[id(pod_session), asyncio.Lock]`.

### 6.5 ProxySession — transparent passthrough

```
  Client                 ProxySession            Pod WebSocket
    │                         │                         │
    ├─── send_raw(frame) ────►│                         │
    │                         │──────── ws.send ───────►│
    │                         │                         │
    │                         │◄───── ws.recv ──────────┤
    │◄─── send_raw(frame) ────│                         │
    │                         │                         │
```

No codec is applied; raw `bytes`/`str` opcode is preserved end-to-end. The only optional
intelligence is `intercept_resize`: if a client frame is a JSON `{"type":"resize",...}`,
it is translated into the provider's native resize format before forwarding.

### 6.6 Exception → HTTP mapping

```mermaid
flowchart LR
    E[raise PodClientError] --> H[http_status_for]
    H --> M{{isinstance walk}}
    M -->|NotFound| N1[404 NOT_FOUND]
    M -->|ConfigValidation| N2[400 BAD_REQUEST]
    M -->|URLParse| N3[400 BAD_REQUEST]
    M -->|NotConnected| N4[409 CONFLICT]
    M -->|NamespaceDetection| N5[409 CONFLICT]
    M -->|CommandTimeout| N6[504 GATEWAY_TIMEOUT]
    M -->|Authentication| N7[401 UNAUTHORIZED]
    M -->|Connection| N8[502 BAD_GATEWAY]
    M -->|Command| N9[500]
    M -->|PodClientError| NA[500]
    M -->|other| NB[500]
    H --> P[error_payload]
    P --> J[JSON body: error, message, redacted url, truncated output, ...]
```

Order matters: subclasses precede ancestors. `PodAuthenticationError` is deliberately
tried before `PodConnectionError` (its parent) so auth failures become 401, not 502.

---

## 7. Deployment View

### 7.1 Supported deployment shapes

| Shape                                      | Use                                             | Notes                                                                                    |
|--------------------------------------------|-------------------------------------------------|------------------------------------------------------------------------------------------|
| **In-process library**                     | FastAPI / aiohttp / Starlette service, CLI tool | Default — the library does not own a process.                                            |
| **Sidecar to a pod**                       | In-cluster automation                           | `K8S_NAMESPACE_FILE` auto-detected; prefer `kubeconfig_token_provider` with `tokenFile`. |
| **Gateway in front of PlainTTY Providers** | Multi-tenant browser terminal                   | `ProxySession` wraps each browser WS; `PodSessionManager` shares dial auth.              |
| **Batch runner**                           | Parallel `run_many` across many pods            | Use `PodRegistry.list_pods(...)` + `gather()` of `acquire()`ed sessions.                 |

### 7.2 Container deployment (illustrative FastAPI service)

```
┌─────────────────────────────────────────────────────────────────────┐
│  Pod: podwrangler-api                                               │
│                                                                     │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │  FastAPI app                                                  │  │
│  │   ├─ /exec/{alias}  → POST JSON (cmd) → PodSessionManager     │  │
│  │   ├─ /stream/{alias} → WebSocket → StreamSession              │  │
│  │   ├─ /proxy/{alias}  → WebSocket → ProxySession               │  │
│  │   └─ exception_handler(PodClientError) → http_status_for()    │  │
│  │                                                               │  │
│  │  PodRegistry (in-memory)                                      │  │
│  │  PodSessionManager(max=128, idle_ttl=30s)                     │  │
│  │  JsonLineAuditLog → stdout → Loki / ELK                       │  │
│  └───────────────────────────────────────────────────────────────┘  │
│                                                                     │
│  Env / secrets:                                                     │
│   ─ KUBECONFIG=/var/run/secrets/kubeconfig                          │
│   ─ PLAINTTY_API_TOKEN=<secret-ref>                                 │
└─────────────────────────────────────────────────────────────────────┘
          │                                          │
          │ wss (K8s)                                │ wss (PlainTTY)
          ▼                                          ▼
   ┌─────────────┐                          ┌─────────────────────┐
   │ kube-apiserv│                          │  vendor reverse     │
   └─────────────┘                          │  proxy              │
                                            └─────────────────────┘
```

### 7.3 Resource footprint per session (order-of-magnitude)

| Resource           | Idle `PodSession` |                             Active `StreamSession` | Active `ProxySession` |
|--------------------|------------------:|---------------------------------------------------:|----------------------:|
| Open sockets       |                 1 |                         1 (shared with PodSession) |       1 (independent) |
| OS FDs             |                 1 |                                                  1 |                     1 |
| Python tasks       |                 0 |                                   3–4 (+heartbeat) |      2–3 (+heartbeat) |
| Max buffered bytes |                 — | `queue_maxsize × max_frame_bytes` ≈ 16 MiB default | 0 (no internal queue) |
| Audit rate         |                 0 |                               ≤ 2 events per frame |  ≤ 2 events per frame |

---

## 8. Crosscutting Concepts

### 8.1 Concurrency model

* **One `asyncio.Lock` per `PodSession`** serialises `connect`/`close`/`run`/`run_many`
  against state mutation.
* **Low-level streaming (`attach`/`send_stdin`/`resize`) is NOT serialised against `run`
  ** — mixing them on the same session requires the caller to own it exclusively (or use
  `StreamSession`, which enforces exclusivity via a global `WeakValueDictionary`-keyed
  lock).
* **Per-event-loop locks** for `exec_plugin_token_provider` cache via
  `WeakKeyDictionary[loop, asyncio.Lock]` — safe across test-suite loop restarts.
* **Pool lock** (`PodSessionManager._lock`) guards the entry map; network I/O (
  connect/close) happens outside it.
* **Cancellation**: every `async with` and every task group honours `CancelledError`;
  resources are released in `finally` blocks using `contextlib.suppress`.

### 8.2 Error handling

```
BaseException
└── PodClientError                       # catch-all root
    ├── PodNotFoundError                 # registry miss
    ├── PodConnectionError               # dial / TLS / WS error
    │   └── PodAuthenticationError       # 401/403 distinction
    ├── PodNotConnectedError             # use-before-connect
    ├── PodCommandError                  # exit_code != 0 (output retained)
    ├── PodCommandTimeoutError           # run() exceeded deadline
    ├── PodConfigValidationError         # bad provider/auth config
    ├── PodURLParseError                 # schema.parse mismatch
    └── NamespaceDetectionError          # downward-API / identity failed
```

* **Structured attributes** on every subclass (`pod_label`, `alias`, `command`,
  `exit_code`, `timeout`, `reason`, ...) — handlers never re-parse the message.
* **`Final`-typed attributes** so mypy treats them as immutable.
* **`error_payload()`** redacts URLs and truncates `output` to keep 4xx/5xx bodies sane.

### 8.3 Security

#### 8.3.1 TLS

| Mode         | Trigger                                                     | Behaviour                                                                                                |
|--------------|-------------------------------------------------------------|----------------------------------------------------------------------------------------------------------|
| System trust | default (`insecure=False`, `verify=True`)                   | `websockets` uses system CA bundle.                                                                      |
| Custom CA    | `build_*_transport(verify=ssl.SSLContext)`                  | Context passed through `DialRequest.verify`.                                                             |
| Unverified   | `insecure=True` **or** `verify=False`                       | Explicit opt-in; for dev or vendors without trusted certs.                                               |
| mTLS         | `mtls_ssl_context(...)` or `mtls_ssl_context_from_pem(...)` | Hostname-verifying + `CERT_REQUIRED` + `load_cert_chain`; temp key material is zero-wiped before unlink. |

#### 8.3.2 Secret handling

* `Credentials` wraps all secrets in `SecretStr` → redacted in `repr()`/`str()`/JSON
  dumps.
* `_URL_SECRET_RE` redacts `token=`, `access_token=`, `apikey=`, `api_key=` in log
  lines (session, proxy, and HTTP payloads).
* `Credentials.fingerprint()` — SHA-256 over secret material, suitable as a pool key
  without exposing the secrets.
* mTLS PEM temp files are created in a `0o700` dir, written `0o600`, zero-wiped before
  `rmtree`.
* `exec_plugin_token_provider` propagates `KUBERNETES_EXEC_INFO` but never logs plugin
  stdout.

#### 8.3.3 Injection surfaces

* Sentinels use `secrets.token_urlsafe(16)` — base64url chars are a strict subset of
  shell-safe.
* `shell_quote()` uses the portable `'\''` escape idiom for POSIX `sh`.
* URL path templates in `TemplatedWssSchema` regex-escape static segments so
  metacharacters can't break the parser.
* `K8sExecSchema.build` rejects missing `namespace` / `host` with a clear `ValueError`
  rather than producing a malformed URL.

### 8.4 Logging & observability

| Logger                | Purpose                                       | Suggested level |
|-----------------------|-----------------------------------------------|-----------------|
| `podwrangler`         | Library root                                  | WARNING in prod |
| `podwrangler.<label>` | Per-session (auto-child via `LoggerAdapter`)  | INFO            |
| `podwrangler.audit`   | Structured JSON audit from `JsonLineAuditLog` | INFO            |
| `websockets`          | Underlying client                             | WARNING         |

**Audit event shape** (`AuditEvent`):

```json
{
  "session_id": "...",
  "pod_label": "plainttyProvider/<ns>/<pod>",
  "direction": "pod_to_client",
  "channel": "STDOUT",
  "size_bytes": 512,
  "wall_ts": "2026-04-23T14:23:01.123+00:00"
}
```

### 8.5 Configuration surface

* **Constants** live in `core.constants`, `wire.constants`, `auth.constants`,
  `providers.constants`, `session.constants`. Each layer's `__init__` re-exports them.
* **Timeouts** are passed as `float` seconds; a `Timeout` alias (
  `Annotated[float, Field(gt=0)]`) enforces positivity at validation boundaries.
* **TLS verify mode** is a `VerifyMode = bool | str | ssl.SSLContext` alias.
* **Feature flags** are dataclass fields on `ProxyConfig` / `StreamConfig` — no global
  state.

### 8.6 Testing strategy

| Layer                       | Strategy                                                                                                          |
|-----------------------------|-------------------------------------------------------------------------------------------------------------------|
| `core`                      | Pure unit tests; property-based for `derive_service`, `parse_command_output`, `recv_until` sliding-window.        |
| `wire`                      | Protocol-conformance tests via `isinstance(codec, FrameCodec)`; codec round-trip tests.                           |
| `auth`                      | Subprocess fakes for `exec_plugin`; filesystem fixtures for kubeconfig; in-memory PEMs for mTLS.                  |
| `providers`                 | Schema build/parse round-trip; `DialRequest` authenticator composition.                                           |
| `session`                   | Queue-backed `StreamClient` / `ProxyClient` fakes against a stub WebSocket server; fault injection for reconnect. |
| `registry` / `integrations` | Table-driven status-code tests; JSON payload golden files.                                                        |

---

## 9. Architecture Decisions (ADRs)

Each ADR uses the Nygard template. Accepted unless marked otherwise.

---

### ADR-001 — Two orthogonal seams for provider variance

* **Context**: Every vendor changes either the URL shape or the wire framing (usually
  both). Subclassing `Provider` per vendor creates combinatorial explosion.
* **Decision**: Factor provider differences into two `Protocol`s: `SchemaMapping` (URL ↔
  identity) and `Transport` (framing + auth + shell-init). A `Provider` is a frozen
  dataclass composing them.
* **Consequences**: Adding a new vendor is a function call (
  `proxy_provider(name=..., host=..., path_template=...)`) and does not require
  inheritance. Shared tests apply to all providers.
* **Alternatives considered**: ABCs with template methods (rejected — rigid); plugin
  entry points (rejected — overkill for this scope).

---

### ADR-002 — `Credentials` is not part of the URL

* **Context**: Query-token URLs (`?token=...`) are convenient but appear in logs,
  proxies, and stored registry rows.
* **Decision**: `Credentials` is a separate value object; URLs are produced at dial time
  from `(identity, credentials)` and discarded. Logs redact `token=`-style parameters
  before emission.
* **Consequences**: A registered pod's stored representation is token-free; rotating a
  token is a `Credentials` swap, not a re-registration.
* **Alternatives**: Carrying tokens in `PodIdentity` (rejected — conflates identity with
  secrets).

---

### ADR-003 — `Channel` is an `IntEnum` aligned with K8s wire bytes

* **Context**: Kubernetes' `v4.channel.k8s.io` prefixes each binary frame with a single
  channel byte (0=stdin, 1=stdout, 2=stderr, 3=error, 4=resize).
* **Decision**: `wire.types.Channel` is an `IntEnum` whose values equal those wire
  bytes. `K8sChannelCodec` writes `bytes([int(channel)]) + payload`.
* **Consequences**: Zero-cost translation between enum and wire byte; codec round-trips
  are obvious.
* **Alternatives**: Opaque enum with a lookup map (rejected — unnecessary indirection).

---

### ADR-004 — All secrets carried in `SecretStr`

* **Context**: Accidental `print(creds)` or `logger.info(creds)` must never leak tokens.
* **Decision**: Every secret field on `Credentials` is `SecretStr | None`. Public PEM
  material (`client_cert`, `ca_cert`) stays plain `str`. Pydantic's redacting `repr`
  handles the rest.
* **Consequences**: Helpers must call `.get_secret_value()` at the single point of use (
  authenticator, plugin subprocess). `Credentials.fingerprint()` provides a hashable
  identity without exposure.

---

### ADR-005 — Two-phase sentinel dance for PTY readiness

* **Context**: Raw PTY shells echo input until `stty -echo` lands. A single sentinel
  `echo __READY__` appears twice (echoed input + actual output), causing false
  positives.
* **Decision**: Issue sentinel **A** after `stty -echo; PS1=''`; wait for A to confirm
  echo-off; then issue sentinel **B** and wait. Only B's arrival proves the shell is
  quiet and ready.
* **Consequences**: Adds one extra round-trip at connect time (~tens of ms) in exchange
  for determinism. Implemented in both `PTYShellInit` (text) and `K8sShellInit` (
  binary).

---

### ADR-006 — Rolling-tail sentinel match, not full-buffer `in`

* **Context**: Naïve "while `sentinel not in accumulated`" scans the whole growing
  buffer every frame — O(n²).
* **Decision**: Maintain a tail of `sentinel_len × 2` chars/bytes and run `in` only on
  the tail. Full buffer is still accumulated (we need it for `parse_command_output`) but
  only the tail is scanned.
* **Consequences**: Total time drops to O(n) in the response size. Hard cap (
  `RECV_MAX_CHARS × 4` bytes) prevents unbounded memory on misbehaving pods.

---

### ADR-007 — Per-event-loop locks in `exec_plugin_token_provider`

* **Context**: Test suites recreate the event loop; locks bound to a dead loop break.
  CPython 3.10+ removed the internal `Lock._loop` attribute.
* **Decision**: Key locks in a
  `WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]`. The loop object is
  weak-referenceable; entries are GC'd with the loop.
* **Consequences**: Works across loop restarts without explicit cleanup hooks. Costs one
  weakref per active loop — negligible.
* **Alternatives**: Key by `id(loop)` in a plain dict (rejected — ID reuse hazard +
  manual cleanup).

---

### ADR-008 — `StreamSession` uses 3 pumps + bounded queue

* **Context**: Browser terminals must read pod output as fast as possible without
  starving pod-stdin writes.
* **Decision**: Three concurrent tasks — pod_reader → bounded queue → client_writer;
  client_reader → pod. Backpressure comes for free from the bounded queue.
* **Consequences**: A slow client naturally rate-limits the pod reader; memory is
  bounded by `queue_maxsize × max_frame_bytes`. Heartbeat is a fourth optional task.

---

### ADR-009 — `ProxySession` is bytes-exact; resize interception is opt-in

* **Context**: Some users want pure passthrough for replay/debugging; others want "
  browser xterm.js just works" with JSON resize events.
* **Decision**: `ProxyConfig.intercept_resize` defaults to `True` (browser-friendly) but
  can be disabled for byte-exact proxies.
* **Consequences**: Pure-passthrough mode requires one explicit config flag; default
  preserves the ergonomic "terminal works out of the box" experience.

---

### ADR-010 — `insecure` defaults to `False` everywhere

* **Context**: Prior revisions defaulted `ProxyConfig.insecure=True` for developer
  convenience — a silent security regression in production.
* **Decision**: Every TLS-touching dataclass defaults to secure verification. Opting out
  requires an explicit keyword argument, which shows up in code review.
* **Consequences**: First-time users may see cert-verification failures against
  self-signed dev clusters; the fix (`insecure=True`) is documented and visible.

---

### ADR-011 — Exception → HTTP status is a pure function of the exception hierarchy

* **Context**: Every route otherwise re-implements the same mapping slightly
  differently.
* **Decision**: `integrations.http.status` exports `http_status_for(exc) -> HTTPStatus`
  and `error_payload(exc) -> dict`. No FastAPI import. Hierarchy walk in a tuple —
  subclass entries precede ancestors.
* **Consequences**: One exception handler per framework, wired once. Adding a new
  exception = one entry in the tuple.

---

### ADR-012 — Pool uses refcount + idle-TTL + LRU eviction

* **Context**: Reopening a WebSocket per command is expensive (TLS handshake + shell
  init). A long-running service wants to share sessions but bound the total.
* **Decision**: `PodSessionManager` keyed by `(provider.name, identity.label)` by
  default. Refcount increments on acquire, decrements on release. When `refcount==0` and
  `idle_ttl > 0` the session lingers until the reaper evicts it. When full, the LRU idle
  session is evicted.
* **Consequences**: Bounded resources (`max_sessions`), predictable latency under bursty
  load, no surprise disconnects mid-use.

---

### ADR-013 — `AuditEvent` lives in `session.types`, not `session.stream`

* **Context**: An earlier revision placed `AuditEvent` in `stream.py`, causing
  `types.py` to import `stream.py` **and** `stream.py` to import `types.py` — a circular
  import that only worked by accident of module load order.
* **Decision**: Move `AuditEvent` into `session.types` alongside `AuditLog`. `stream.py`
  and `proxy.py` both import from `types.py`.
* **Consequences**: Circular import eliminated; `AuditEvent` is now correctly a
  type-layer concept.

---

## 10. Quality Requirements

### 10.1 Quality tree (ISO/IEC 25010)

```
Quality
├── Functional suitability
│   └── Every provider supports: connect, run, run_many, attach, send_stdin, resize, close
├── Reliability
│   ├── Auto-reconnect with bounded attempts + exponential backoff + jitter
│   ├── Teardown-on-error — no leaked sockets / tasks
│   └── Idempotent close() and connect()
├── Performance efficiency
│   ├── O(n) sentinel detection (§ADR-006)
│   ├── Backpressure via bounded queue (§ADR-008)
│   └── Session sharing via pool (§ADR-012)
├── Security
│   ├── SecretStr for every secret field
│   ├── insecure=False everywhere by default (§ADR-010)
│   ├── URL redaction in logs and HTTP error bodies
│   └── mTLS key material zero-wiped before unlink
├── Maintainability
│   ├── Strict layer topology (§5.1)
│   ├── No circular imports (§ADR-013)
│   ├── Protocols for every seam — structural typing, testable
│   └── One ADR per non-obvious decision
├── Portability
│   ├── Pure Python, py313+, no C extensions
│   └── POSIX assumed for StdioStreamClient (documented)
└── Testability
    ├── Pure core, no I/O
    └── Queue-backed fakes for every Client/AuditLog protocol
```

### 10.2 Quality scenarios

| ID | Scenario                                         | Response / measure                                                                                                 |
|----|--------------------------------------------------|--------------------------------------------------------------------------------------------------------------------|
| Q1 | A pod restarts mid-`run()`.                      | `PodConnectionError` raised; socket torn down; with `auto_reconnect=True`, next `run()` re-dials and succeeds.     |
| Q2 | Rotated service-account token (kubelet refresh). | `kubeconfig_token_provider` re-reads `tokenFile` on every dial; no restart.                                        |
| Q3 | 10 MiB command output.                           | Allowed (cap = `RECV_MAX_CHARS = 10 MiB`). 11 MiB raises `PodConnectionError` with a clear cap message.            |
| Q4 | 129 concurrent sessions on a 128-slot pool.      | Oldest idle session is LRU-evicted; if none idle, `RuntimeError("PodSessionManager full")`.                        |
| Q5 | Browser closes mid-stream.                       | `StreamSession._pump_client_to_pod` observes `recv() == None`, cancels siblings, closes socket; audit log flushed. |
| Q6 | Exec-plugin hangs.                               | `timeout` guards `wait_for(proc.communicate())`; terminate → kill → `PodConfigValidationError`.                    |
| Q7 | Auth token stolen from logs.                     | Mitigated: `_URL_SECRET_RE` redacts before logging; `SecretStr` handles `repr`.                                    |
| Q8 | HTTP handler wants per-error status codes.       | `http_status_for(exc)` returns the right `HTTPStatus`; `error_payload(exc)` returns JSON-ready dict.               |

---

## 11. Risks & Technical Debt

| #  | Item                                                                       | Risk                                          | Mitigation / TODO                                                       |
|----|----------------------------------------------------------------------------|-----------------------------------------------|-------------------------------------------------------------------------|
| R1 | `PodCommandError → 500` is debatable for API semantics                     | Misleading server-error signal                | Document; offer `map_command_error_to_422=True` opt-in (future ADR).    |
| R2 | `derive_service` cannot distinguish `postgres-0-abc` from a Deployment pod | Occasional wrong `service` attribute          | Acceptable; user can override `PodIdentity.service` explicitly.         |
| R3 | `RestDiscovery` drops pods without `service_id`                            | Silent data loss                              | Logged at WARNING; caller can override by supplying identity directly.  |
| R4 | `send_stdin`/`attach` not serialised against `run()`                       | Interleaving on the same session              | Documented loudly; `StreamSession` enforces exclusivity for its usage.  |
| R5 | `ANSI_ESCAPE_RE` is permissive                                             | May strip non-ANSI bytes that happen to match | In practice benign; `clean_text` is only applied to PTY output.         |
| R6 | `K8sShellInit` assumes POSIX shell on the remote container                 | Fails on Windows containers / non-sh images   | Documented; `shell_cmd` tuple is user-configurable on `K8sExecSchema`.  |
| R7 | Pool key collision when `identity.namespace is None`                       | Two unresolved pods share a session           | Resolve namespace at registration time; document.                       |
| R8 | Event-hook exceptions are swallowed with a warning                         | Silent user-code bugs                         | By design — prevent hook errors from tearing down sessions. Documented. |

**Known debt**

* Demo file `p8.py` has a duplicated `dataclass` import and a monkeypatched `send_raw`;
  flagged for cleanup.
* `StreamConfig` repeats values also present in `session.constants` — now resolved by
  importing the constants, but any future additions must follow suit.

---

## 12. Glossary

| Term                   | Definition                                                                                               |
|------------------------|----------------------------------------------------------------------------------------------------------|
| **Alias**              | String key in `PodRegistry` pointing at a `PodEntry`.                                                    |
| **Audit event**        | One forwarded frame's metadata (direction, channel, size, wall timestamp).                               |
| **Authenticator**      | Strategy that mutates a `DialRequest` with credentials at dial time.                                     |
| **Banner drain**       | Post-connect phase where initial shell greeting is read and discarded until the socket goes idle.        |
| **Channel**            | K8s wire byte identifying which logical stream a payload belongs to (stdin/stdout/stderr/error/resize).  |
| **CommandResult**      | Immutable result of `PodSession.run`: command, output, exit_code, pod_label, optional error.             |
| **Credentials**        | Provider-agnostic auth material value object (`bearer_token`, `query_token`, mTLS PEM, custom headers).  |
| **Dial**               | The act of opening a WebSocket connection, including handshake, subprotocols, and auth header injection. |
| **DialRequest**        | Mutable carrier passed to `Authenticator.apply`; holds URL, headers, subprotocols, verify mode.          |
| **Discovery**          | Optional seam that enumerates pods reachable through a provider.                                         |
| **Entry**              | Pool's internal book-keeping record: session + refcount + timestamps.                                    |
| **Exec plugin**        | External credential helper invoked per the `client.authentication.k8s.io/v1` contract.                   |
| **Framework protocol** | `Protocol` in the structural-typing (PEP 544) sense.                                                     |
| **Idle TTL**           | Seconds an unreferenced pool entry survives before the reaper evicts it.                                 |
| **K8s exec**           | `POST /api/v1/namespaces/{ns}/pods/{pod}/exec` upgraded to WebSocket with `v4.channel.k8s.io`.           |
| **LRU victim**         | Idle pool entry with the oldest `last_released_at`, selected when the pool is full.                      |
| **mTLS**               | Mutual TLS — both client and server present certificates.                                                |
| **PodIdentity**        | Provider-agnostic value object: pod_name, namespace, service, deployment, container, cluster.            |
| **Provider**           | Frozen composition of `SchemaMapping` + `Transport` + `Discovery`.                                       |
| **ProxySession**       | Transparent WebSocket passthrough — preserves raw opcodes; no codec.                                     |
| **Raw PTY**            | Plain-text WebSocket stream (no channel prefix); used by PlainTTY vendors.                               |
| **Reaper**             | Background task that evicts pool entries idle longer than `idle_ttl`.                                    |
| **SchemaMapping**      | Pure function pair `build(identity, creds) → url` / `parse(url) → (identity, creds)`.                    |
| **Seam**               | A stable boundary where provider variation is expressed.                                                 |
| **Sentinel**           | Unique base64url-safe marker token embedded in a shell command to delimit output and exit code.          |
| **ShellInit**          | Strategy that brings the remote shell to a known-ready state after socket open.                          |
| **StreamSession**      | Bidirectional bridge between a client and a live `PodSession`; uses codec + audit.                       |
| **TokenProvider**      | Async callable returning a fresh `SecretStr` bearer token on every call.                                 |
| **Transport**          | Composition of `FrameCodec` + `Authenticator` + `ShellInit` + `NamespaceDetector`.                       |
| **v4.channel.k8s.io**  | The K8s WebSocket sub-protocol that prefixes every binary frame with a channel byte.                     |

---

## Appendix A — Public surface inventory

| Package                         | Public names                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
|---------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `podwrangler.core`              | `ANSI_ESCAPE_RE`, `BANNER_IDLE_TIMEOUT`, `DEFAULT_COMMAND_TIMEOUT`, `DEFAULT_CONNECT_TIMEOUT`, `DEFAULT_TERMINAL_COLS`, `DEFAULT_TERMINAL_ROWS`, `K8S_NAMESPACE_FILE`, `MAX_RECONNECT_ATTEMPTS`, `RECONNECT_BACKOFF_BASE`, `RECONNECT_BACKOFF_CAP`, `RECV_MAX_CHARS`, `RECV_MAX_FRAME_CHARS`, `CommandResult`, `Credentials`, `PodIdentity`, `derive_service`, `ConnectionState`, `NamespaceDetectionError`, `PodAuthenticationError`, `PodClientError`, `PodCommandError`, `PodCommandTimeoutError`, `PodConfigValidationError`, `PodConnectionError`, `PodNotConnectedError`, `PodNotFoundError`, `PodURLParseError`, `NonEmptyStr`, `Port`, `PositiveInt`, `Timeout`                                                  |
| `podwrangler.wire`              | `SENTINEL_TAIL_MULTIPLIER`, `WIRE_MAX_ACCUMULATION_BYTES`, `Channel`, `FrameCodec`, `K8sChannelCodec`, `RawPTYCodec`, `StrippedBinaryCodec`, `clean_text`, `drain_idle`, `make_sentinels`, `parse_command_output`, `recv_frame`, `recv_until`, `shell_quote`, `strip_ansi`                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `podwrangler.auth`              | `DEFAULT_PLUGIN_TIMEOUT`, `EXP_SKEW_SECONDS`, `TokenProvider`, `exec_plugin_token_provider`, `kubeconfig_token_provider`, `mtls_ssl_context`, `mtls_ssl_context_from_pem`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `podwrangler.providers`         | `Credentials`, `PodIdentity`, `derive_service`, `Channel`, `FrameCodec`, `K8sChannelCodec`, `RawPTYCodec`, `StrippedBinaryCodec`, `K8sExecSchema`, `SchemaMapping`, `TemplatedWssSchema`, `Authenticator`, `NamespaceDetector`, `ShellInit`, `Transport`, `BaseTransport`, `BearerHeaderAuth`, `CustomHeadersAuth`, `DialRequest`, `DownwardAPIFileNamespaceDetector`, `IdentityNamespaceDetector`, `K8S_EXEC_SUBPROTOCOL`, `K8sShellInit`, `NoAuth`, `NoShellInit`, `PTYShellInit`, `QueryTokenAuth`, `VerifyMode`, `build_k8s_transport`, `build_raw_pty_transport`, `Discovery`, `K8sApiDiscovery`, `NullDiscovery`, `RestDiscovery`, `Provider`, `ProxyOptions`, `kubeconfig_provider`, `plaintty`, `proxy_provider` |
| `podwrangler.session`           | `PodSession`, `PodSessionManager`, `default_key_for`, `JsonLineAuditLog`, `NullAuditLog`, `QueueStreamClient`, `StdioStreamClient`, `StreamConfig`, `StreamSession`, `StreamStats`, `stream_pod_output`, `ProxyConfig`, `ProxySession`, `ProxyStats`, `QueueProxyClient`, `proxy_connect`, `AuditEvent`, `AuditLog`, `Direction`, `HookCommand`, `HookConnect`, `HookInt`, `KeyFn`, `ProxyClient`, `SessionFactory`, `SessionKey`, `StreamClient`                                                                                                                                                                                                                                                                        |
| `podwrangler.registry`          | `PodEntry`, `PodRegistry`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `podwrangler.integrations.http` | `MAX_ATTR_LEN`, `MAX_LIST_LEN`, `PAYLOAD_ATTRS`, `URL_SECRET_RE`, `error_payload`, `http_status_for`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |

---

## Appendix B — Reading guide for new contributors

1. **Start with `core/`** — every symbol here is used everywhere.
2. **Read `wire/codec.py`** — the `FrameCodec` protocol is the smallest seam.
3. **Read `providers/schema.py` + `providers/transport.py`** — composes everything
   above.
4. **Read `providers/factory.py`** — see how `Provider` crystallises the seams into a
   named vendor.
5. **Read `session/session.py`** — everything interesting about the exec lifecycle.
6. **Read `session/stream.py` + `session/proxy.py`** — two distinct models of "
   forwarding".
7. **Read `integrations/http/status.py`** — understand how the exception hierarchy
   surfaces to the web.

Everything else is plumbing.

