# PodWrangler — LLM Context Document

> This file is machine-readable context for LLMs (Copilot, Claude, GPT, etc.).
> It describes the full public API, design rules, and code patterns of the
> `podwrangler` library so that an LLM can generate correct usage code without
> hallucinating non-existent methods or arguments.

---

## PACKAGE IDENTITY

- **Package name:** `podwrangler`
- **Import alias convention:** `import podwrangler as pw`
- **Runtime:** Python 3.11+, fully async (`asyncio`)
- **Key dependency:** `websockets`, `pydantic`
- **Purpose:** Execute shell commands inside Kubernetes pods over WebSocket connections. Provider-agnostic.

---

## PUBLIC API SURFACE (`podwrangler.__all__`)

```
PodSession          PodRegistry
PodEndpoint         PodConfig           CommandResult
PodIdentity         WssSchema           ProviderSpec
RunFlareProvider    KubernetesProvider
ConnectionState
PodClientError      PodNotFoundError    PodConnectionError
PodNotConnectedError PodCommandError    PodCommandTimeoutError
PodConfigValidationError PodURLParseError NamespaceDetectionError
```

Everything above is importable directly from `podwrangler`:

```python
import podwrangler as pw
pw.PodSession / pw.RunFlareProvider / pw.PodCommandError  # etc.
```

---

## OBJECT MODEL (dependency order)

```
PodIdentity          — frozen Pydantic model, provider-agnostic pod descriptor
WssSchema            — frozen Pydantic model, resolved WebSocket connection spec
ProviderSpec         — Protocol (structural); RunFlareProvider / KubernetesProvider implement it
PodEndpoint          — frozen Pydantic model: identity + provider + token (SecretStr)
PodConfig            — frozen Pydantic model: endpoint + confirmed namespace
CommandResult        — frozen Pydantic model: command output + exit_code + error
PodSession           — async class: WebSocket lifecycle + command execution
PodRegistry          — plain class: alias catalogue + session factory
```

---

## PROVIDERS

### RunFlareProvider

```python
provider = pw.RunFlareProvider(cols=220)   # cols: int, default 220
provider.name  # → "runflare"
```

- Plain-text PTY stream over `wss://stream.runflare.com/exec/{service_id}/`
- URL query params: `token`, `cols`, `pod`
- `identity.cluster` holds the numeric `service_id` (as a string)
- `init_shell`: drains banner, suppresses PS1, disables echo, sets stty cols — **fully implemented**
- `detect_namespace`: reads `/run/secrets/kubernetes.io/serviceaccount/namespace` — **fully implemented**
- `list_pods`: **NOT implemented** — raises `NotImplementedError`

### KubernetesProvider

```python
provider = pw.KubernetesProvider(
    host="k8s.example.com:6443",  # required
    use_tls=True,                  # default True → wss://
    shell_cmd=["/bin/sh"],         # default ["/bin/sh"]
)
provider.name  # → "kubernetes"
```

- Binary-framed (`v4.channel.k8s.io`) over `wss://{host}/api/v1/namespaces/{ns}/pods/{pod}/exec`
- Bearer token goes in `Authorization` header, NOT in the URL
- `build_wss_schema` and `parse_url` — **fully implemented**
- `init_shell` — **NOT implemented** — raises `NotImplementedError`
- `detect_namespace` — returns `identity.namespace` directly (always known for K8s)
- `list_pods` — **NOT implemented** — raises `NotImplementedError`

---

## DATA MODELS

### PodIdentity (frozen Pydantic)

```python
pw.PodIdentity(
    pod_name: str,                  # required
    namespace: str | None = None,
    service: str | None = None,     # logical service / deployment name
    deployment: str | None = None,  # ReplicaSet hash segment
    container: str | None = None,   # for multi-container pods
    cluster: str | None = None,     # cluster ID or API server host; RunFlare stores service_id here
    cols: int | None = None,        # terminal width hint
)
identity.label  # → "{namespace}/{service}/{deployment}/{pod_short}"
```

### WssSchema (frozen Pydantic)

```python
pw.WssSchema(
    url: str,
    is_binary_framed: bool = False,
    subprotocols: tuple[str, ...] = (),
    extra: dict[str, Any] = {},
)
```

- Tokens are **auto-redacted** in `repr()` and `model_serializer` output.
- `extra` for RunFlare: `{"service_id": "45582", "cols": 220}`
- `extra` for Kubernetes: `{"host": ..., "namespace": ..., "pod": ..., "container": ..., "shell_cmd": ..., "bearer_token": ...}`

### PodEndpoint (frozen Pydantic)

```python
# From URL (most common)
endpoint = pw.PodEndpoint.from_url(wss_url: str, provider: ProviderSpec) -> PodEndpoint

# Direct construction
endpoint = pw.PodEndpoint(
    identity: PodIdentity,
    provider: ProviderSpec,
    token: str,             # stored as SecretStr internally
)

endpoint.wss_schema  # → WssSchema (computed on demand)
endpoint.label       # → "{provider}/{namespace}/{service}/{deployment}/{pod_short}"
```

- `from_url` raises `PodURLParseError` if URL doesn't match provider schema.
- Token is stored as `pydantic.SecretStr`; access raw value via `endpoint.token.get_secret_value()`.

### PodConfig (frozen Pydantic)

```python
config = pw.PodConfig(endpoint: PodEndpoint, namespace: str)
config.label    # → "{provider}/{namespace}/{service}/{deployment}/{pod_short}"
config.project  # → alias for namespace (RunFlare terminology)
```

Built lazily by `PodSession` after namespace detection. Accessible via `session.config`.

### CommandResult (frozen Pydantic)

```python
result.command    # str  — the command that was run
result.output     # str  — combined stdout + stderr
result.exit_code  # int | None
result.pod_label  # str
result.error      # BaseException | None  (excluded from serialisation)

result.succeeded  # bool — exit_code == 0
result.failed     # bool — not succeeded
result.raise_on_error()  # raises PodCommandError if failed or error is set
str(result)       # → result.output
```

---

## PodSession

### Construction

```python
# From endpoint object
session = pw.PodSession(
    endpoint: PodEndpoint,
    *,
    namespace: str | None = None,       # override; auto-detected if None
    connect_timeout: float = 15.0,
    auto_reconnect: bool = False,
)

# From URL (shortcut)
session = pw.PodSession.from_url(
    url: str,
    provider: ProviderSpec,
    *,
    namespace: str | None = None,
    connect_timeout: float = 15.0,
    auto_reconnect: bool = False,
)
```

### Lifecycle

```python
# Recommended — async context manager
async with pw.PodSession(endpoint) as session:
    ...

# Manual
await session.connect()   # opens WS, inits shell, detects namespace
await session.close()     # graceful close
```

### Properties

```python
session.endpoint        # PodEndpoint
session.namespace       # str | None  (None before connect)
session.config          # PodConfig | None  (None before connect)
session.is_connected    # bool
session.connect_timeout # float
session.auto_reconnect  # bool
```

### `run` — single command

```python
result: CommandResult = await session.run(
    command: str,
    *,
    timeout: float = 30.0,
    check: bool = False,    # if True, raises PodCommandError on non-zero exit
)
```

Raises: `PodNotConnectedError`, `PodCommandTimeoutError`, `PodConnectionError`, `PodCommandError` (when `check=True`).

### `run_many` — batch commands

```python
results: list[CommandResult] = await session.run_many(
    commands: Sequence[str],
    *,
    timeout_each: float = 30.0,
    check: bool = False,
    stop_on_error: bool = False,  # if False, errors captured into result.error
)
```

**IMPORTANT:** Non-atomic. Lock is acquired per command. Concurrent `run()` calls from other coroutines may interleave between commands in the batch. Do not rely on isolation between commands when concurrent access is possible.

### Auto-reconnect behaviour

- Only active when `auto_reconnect=True`.
- Max attempts: `3` (`MAX_RECONNECT_ATTEMPTS`).
- Backoff: `2.0 ** attempt` seconds (`RECONNECT_BACKOFF_BASE`).
- A `CLOSED` session with `auto_reconnect=False` raises `PodNotConnectedError` on `run()`.

---

## PodRegistry

```python
registry = pw.PodRegistry()
```

### Registration

```python
registry.register(alias: str, endpoint: PodEndpoint) -> None
registry.register_from_url(alias: str, url: str, provider: ProviderSpec) -> None
registry.unregister(alias: str) -> None   # raises PodNotFoundError if missing
```

### Lookup

```python
registry.get_endpoint(alias: str) -> PodEndpoint          # raises PodNotFoundError
registry.get_by_service(service: str) -> dict[str, PodEndpoint]
registry.get_by_provider(provider_name: str) -> dict[str, PodEndpoint]
```

### Session factory

```python
session: PodSession = registry.session(
    alias: str,
    *,
    namespace: str | None = None,
    connect_timeout: float = 15.0,
    auto_reconnect: bool = False,
)
# Registry does NOT retain a reference to the returned session.
```

### Pod discovery

```python
identities: list[PodIdentity] = await registry.list_pods(
    provider: ProviderSpec,
    token: str,
    **kwargs,
)
# Auto-registers each pod under alias "{provider.name}/{pod_name}".
# Raises NotImplementedError for both built-in providers currently.
```

### Introspection

```python
registry.aliases    # list[str] — sorted
registry.services   # list[str] — sorted distinct service names
registry.providers  # list[str] — sorted distinct provider names
len(registry)       # int
"alias" in registry # bool
```

---

## ConnectionState (StrEnum)

```python
pw.ConnectionState.DISCONNECTED  # "disconnected" — initial
pw.ConnectionState.CONNECTING    # "connecting"
pw.ConnectionState.CONNECTED     # "connected"
pw.ConnectionState.CLOSING       # "closing"
pw.ConnectionState.CLOSED        # "closed"
```

Values are lowercase strings.

---

## EXCEPTIONS (all inherit PodClientError)

| Class | Raised when | Attributes |
|---|---|---|
| `PodClientError` | Base | — |
| `PodNotFoundError` | Alias not in registry | `.alias: str`, `.available: list[str]` |
| `PodConnectionError` | WS connect/network failure | `.pod_label: str`, `.reason: str` |
| `PodNotConnectedError` | Op on disconnected session | `.pod_label: str` |
| `PodCommandError` | Non-zero exit with `check=True` | `.pod_label`, `.command`, `.exit_code: int\|None`, `.output: str` |
| `PodCommandTimeoutError` | Command exceeds timeout | `.pod_label`, `.command`, `.timeout: float` |
| `PodConfigValidationError` | Invalid config field | `.field: str`, `.value`, `.reason: str` |
| `PodURLParseError` | URL doesn't match provider | `.url: str`, `.reason: str` |
| `NamespaceDetectionError` | Namespace auto-detect fails | `.reason: str` |

---

## DEFAULTS (from `podwrangler.consts`)

| Name | Value | Used in |
|---|---|---|
| `DEFAULT_TERMINAL_COLS` | `220` | `RunFlareProvider` default cols |
| `DEFAULT_CONNECT_TIMEOUT` | `15.0` | `PodSession`, `PodRegistry.session` |
| `DEFAULT_COMMAND_TIMEOUT` | `30.0` | `PodSession.run`, `run_many` |
| `MAX_RECONNECT_ATTEMPTS` | `3` | Auto-reconnect loop |
| `RECONNECT_BACKOFF_BASE` | `2.0` | Exponential backoff: `2.0 ** attempt` seconds |

---

## RUNFLARE-SPECIFIC NOTES

- WSS URL format: `wss://stream.runflare.com/exec/{service_id}/?token={JWT}&cols={cols}&pod={pod_name}`
- `service_id` is a numeric string stored in `PodIdentity.cluster`.
- Pod name follows K8s convention: `{service}-{rs_hash}-{pod_hash}` (e.g. `my-app-deploy-6f9db84d4-7d4qx`).
- `RunFlareProvider.parse_url` auto-derives `service` and `deployment` from the pod name.
- Shell init sequence: drain banner → suppress PS1 → disable echo → set stty cols → probe ready sentinel.
- Namespace is read from `/run/secrets/kubernetes.io/serviceaccount/namespace` inside the pod.

---

## KUBERNETES-SPECIFIC NOTES

- WSS URL format: `wss://{host}/api/v1/namespaces/{namespace}/pods/{pod}/exec?command=...&stdin=true&stdout=true&stderr=true&tty=true[&container=...]`
- Bearer token is passed as `Authorization: Bearer <token>` header — **never in the URL**.
- `parse_url` always returns `token=""` (empty string); callers must supply the token separately.
- `identity.cluster` holds the API server host (e.g. `"k8s.example.com:6443"`).
- `is_binary_framed=True`; sub-protocol `"v4.channel.k8s.io"` is negotiated.
- `init_shell` is **not implemented** — do not attempt to use `KubernetesProvider` for live sessions yet.

---

## CUSTOM PROVIDER PATTERN

Implement the `ProviderSpec` protocol — no inheritance required:

```python
class MyProvider:
    name: str = "myprovider"

    def build_wss_schema(self, identity: pw.PodIdentity, token: str) -> pw.WssSchema: ...
    def parse_url(self, url: str) -> tuple[pw.PodIdentity, str]: ...
    async def init_shell(self, ws, schema: pw.WssSchema) -> None: ...
    async def detect_namespace(self, ws, identity: pw.PodIdentity, schema: pw.WssSchema) -> str: ...
    async def list_pods(self, token: str, **kwargs) -> list[pw.PodIdentity]: ...
```

`isinstance(obj, pw.ProviderSpec)` performs a structural check (attribute names only, not signatures).

---

## COMMON PATTERNS

### Pattern 1 — Simplest possible usage

```python
import asyncio, podwrangler as pw

async def main():
    provider = pw.RunFlareProvider()
    async with pw.PodSession.from_url(WSS_URL, provider) as s:
        print(await s.run("hostname"))

asyncio.run(main())
```

### Pattern 2 — Registry + multiple pods

```python
registry = pw.PodRegistry()
registry.register_from_url("pod-1", WSS1, provider)
registry.register_from_url("pod-2", WSS2, provider)

async with registry.session("pod-1") as s:
    r = await s.run("uptime")
```

### Pattern 3 — Parallel across pods

```python
async def run_on(alias, registry, cmd):
    async with registry.session(alias) as s:
        return await s.run(cmd)

results = await asyncio.gather(
    run_on("pod-1", registry, "hostname"),
    run_on("pod-2", registry, "hostname"),
)
```

### Pattern 4 — Batch commands

```python
async with pw.PodSession.from_url(WSS_URL, provider) as s:
    results = await s.run_many(
        ["cd /app", "git pull", "pytest"],
        timeout_each=120.0,
        stop_on_error=True,
    )
    for r in results:
        print("OK" if r.succeeded else "FAIL", r.command)
```

### Pattern 5 — Error handling

```python
try:
    result = await session.run("make build", timeout=120.0, check=True)
except pw.PodCommandTimeoutError as e:
    print(f"Timed out after {e.timeout}s")
except pw.PodCommandError as e:
    print(f"Exit {e.exit_code}:\n{e.output}")
except pw.PodConnectionError as e:
    print(f"Network error: {e.reason}")
```

### Pattern 6 — Manual endpoint construction (RunFlare, no URL)

```python
provider = pw.RunFlareProvider(cols=329)
identity = pw.PodIdentity(
    pod_name="my-svc-deploy-abc12-xyz99",
    service="my-svc-deploy",
    deployment="abc12",
    cluster="45582",   # RunFlare service_id
    cols=329,
)
endpoint = pw.PodEndpoint(identity=identity, provider=provider, token=JWT)
async with pw.PodSession(endpoint, namespace="production") as s:
    await s.run("echo hello")
```

### Pattern 7 — Auto-reconnect

```python
session = pw.PodSession(endpoint, auto_reconnect=True, connect_timeout=20.0)
await session.connect()
result = await session.run("echo hello")  # reconnects automatically if dropped
await session.close()
```

---

## THINGS LLMs MUST NOT DO

- ❌ Do NOT call `session.execute()` — the method is `session.run()`.
- ❌ Do NOT call `session.send()` or `session.recv()` — these are internal WebSocket primitives.
- ❌ Do NOT pass `token` as a positional argument to `PodSession` — it belongs on `PodEndpoint`.
- ❌ Do NOT use `KubernetesProvider` for live command execution — `init_shell` is not implemented.
- ❌ Do NOT call `registry.list_pods()` expecting results — both built-in providers raise `NotImplementedError`.
- ❌ Do NOT access `endpoint.token` as a plain string — it is a `pydantic.SecretStr`; use `.get_secret_value()`.
- ❌ Do NOT mutate `PodEndpoint`, `PodConfig`, `PodIdentity`, `WssSchema`, or `CommandResult` — all are frozen Pydantic models.
- ❌ Do NOT run `run_many` and assume commands are isolated from concurrent `run()` calls — the lock is per-command, not per-batch.
- ❌ Do NOT embed the Bearer token in a Kubernetes WSS URL — pass it separately as the `token` argument to `PodEndpoint`.
- ❌ Do NOT call `await session.run(...)` before `await session.connect()` (or outside an `async with` block) unless `auto_reconnect=True`.

---

## FILE MAP

```
podwrangler/
  __init__.py          — public API re-exports and __all__
  enums.py             — ConnectionState (StrEnum)
  exceptions.py        — all exception classes
  consts.py            — DEFAULT_* and internal constants
  models.py            — CommandResult, PodEndpoint, PodConfig
  session.py           — PodSession (core async session)
  registry.py          — PodRegistry (alias catalogue)
  utils.py             — internal helpers: strip_ansi, _recv_until, _drain_idle, _make_sentinels, _parse_command_output
  providers/
    __init__.py        — re-exports PodIdentity, WssSchema, ProviderSpec, RunFlareProvider, KubernetesProvider
    base.py            — PodIdentity, WssSchema, ProviderSpec (Protocol)
    runflare.py        — RunFlareProvider
    kubernetes.py      — KubernetesProvider
```
