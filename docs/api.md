# PodWrangler — Complete API Usage Documentation

PodWrangler is an async Python library for executing shell commands inside Kubernetes pods over WebSocket connections. It is provider-agnostic: the same session/registry API works with PlainTTY, native Kubernetes, or any custom provider.

---

## Installation

```python
import podwrangler as pw
```

---

## Architecture Overview

```
PodRegistry          ← alias catalogue & session factory
    └── PodSession   ← async WebSocket session (run commands)
          └── PodEndpoint  ← identity + provider + token
                └── ProviderSpec  ← URL build/parse, shell init, namespace detect
                      ├── PlainTTYProvider
                      └── KubernetesProvider
```

---

## Core Concepts

| Concept         | Class           | Purpose                                                      |
|-----------------|-----------------|--------------------------------------------------------------|
| Pod identity    | `PodIdentity`   | Provider-agnostic pod descriptor (name, namespace, service…) |
| Connection spec | `WssSchema`     | Fully-resolved WebSocket URL + framing metadata              |
| Endpoint        | `PodEndpoint`   | Identity + provider + auth token                             |
| Config          | `PodConfig`     | Endpoint + confirmed namespace                               |
| Session         | `PodSession`    | Async WebSocket session; runs commands                       |
| Registry        | `PodRegistry`   | Alias catalogue; creates sessions                            |
| Result          | `CommandResult` | Output, exit code, and error from a command                  |

---

## Providers

### `PlainTTYProvider`

Connects to PlainTTY's plain-text PTY WebSocket streaming service at
`wss://k8s.provider.com/exec/{service_id}/`.

```python
provider = pw.PlainTTYProvider(cols=220, banner_timeout=0.5)
```

**Constructor args:**

| Arg              | Type    | Default | Description                                                              |
|------------------|---------|---------|--------------------------------------------------------------------------|
| `cols`           | `int`   | `220`   | Terminal width sent in the WSS URL and to `stty`                         |
| `banner_timeout` | `float` | `0.5`   | Seconds to wait for the login banner to stop before shell initialisation |

**`provider.name`** → `"plaintty"`

---

### `KubernetesProvider`

Connects directly to the Kubernetes API server exec endpoint using binary-framed WebSocket (`v4.channel.k8s.io`).

> ⚠️ `init_shell` and `list_pods` are **not yet implemented**. URL building and parsing work fully.

```python
provider = pw.KubernetesProvider(
    host="k8s.example.com:6443",
    use_tls=True,           # default: True (wss://)
    tty=True,  # default: True (merge stdout/stderr)
    shell_cmd=["/bin/sh"],  # default: ["/bin/sh"]
)
```

**Constructor args:**

| Arg         | Type        | Default       | Description                                                            |
|-------------|-------------|---------------|------------------------------------------------------------------------|
| `host`      | `str`       | required      | API server hostname (and optional port)                                |
| `use_tls`   | `bool`      | `True`        | Use `wss://` (True) or `ws://` (False)                                 |
| `tty`       | `bool`      | `True`        | Request a PTY; when `True` stdout and stderr are merged into channel 1 |
| `shell_cmd` | `list[str]` | `["/bin/sh"]` | Shell command invoked via exec                                         |

**`provider.name`** → `"kubernetes"`

---

## Data Models

### `PodIdentity`

Provider-agnostic, K8s-convention pod descriptor. Frozen Pydantic model.

```python
identity = pw.PodIdentity(
    pod_name="my-app-deploy-abc12-xyz99",
    namespace="production",       # optional
    service="my-app-deploy",      # optional — logical service name
    deployment="abc12",           # optional — ReplicaSet hash
    container="main",             # optional — for multi-container pods
    cluster="45582",              # optional — cluster ID or API server host
    cols=220,                     # optional — terminal width hint
)
```

**Properties:**

| Property         | Returns | Description                                        |
|------------------|---------|----------------------------------------------------|
| `identity.label` | `str`   | `"{namespace}/{service}/{deployment}/{pod_short}"` |

---

### `WssSchema`

Fully-resolved WebSocket connection specification. Produced by `provider.build_wss_schema()`. Frozen Pydantic model.

| Field              | Type              | Description                                                    |
|--------------------|-------------------|----------------------------------------------------------------|
| `url`              | `str`             | Fully-qualified `wss://` URL                                   |
| `is_binary_framed` | `bool`            | `True` for K8s binary framing; `False` for PlainTTY plain-text |
| `subprotocols`     | `tuple[str, ...]` | WebSocket sub-protocols (e.g. `("v4.channel.k8s.io",)`)        |
| `extra`            | `dict[str, Any]`  | Provider-specific metadata (service_id, cols, bearer_token…)   |

> Tokens are **automatically redacted** in `repr()` and `model_serializer` output.

---

### `PodEndpoint`

Pairs a `PodIdentity` with a `ProviderSpec` and an auth token. Frozen Pydantic model.

```python
# Construct directly
endpoint = pw.PodEndpoint(
    identity=identity,
    provider=provider,
    token="your-jwt-token",
)

# Or parse from a provider-specific WSS URL
endpoint = pw.PodEndpoint.from_url(wss_url, provider)
```

**Class methods:**

| Method     | Signature                                          | Description                                                   |
|------------|----------------------------------------------------|---------------------------------------------------------------|
| `from_url` | `(url: str, provider: ProviderSpec) → PodEndpoint` | Parse URL with provider; raises `PodURLParseError` on failure |

**Properties:**

| Property              | Returns     | Description                                                   |
|-----------------------|-------------|---------------------------------------------------------------|
| `endpoint.wss_schema` | `WssSchema` | Computed on demand via `provider.build_wss_schema()`          |
| `endpoint.label`      | `str`       | `"{provider}/{namespace}/{service}/{deployment}/{pod_short}"` |

---

### `PodConfig`

Endpoint + confirmed namespace. Built lazily by `PodSession` after namespace detection. Frozen Pydantic model.

```python
config = pw.PodConfig(endpoint=endpoint, namespace="production")
```

**Properties:**

| Property         | Returns | Description                                                   |
|------------------|---------|---------------------------------------------------------------|
| `config.label`   | `str`   | `"{provider}/{namespace}/{service}/{deployment}/{pod_short}"` |
| `config.project` | `str`   | Alias for `namespace` (PlainTTY terminology)                  |

---

### `CommandResult`

Immutable result of a single command execution. Frozen Pydantic model.

| Field       | Type                    | Description                                      |
|-------------|-------------------------|--------------------------------------------------|
| `command`   | `str`                   | The command that was run                         |
| `output`    | `str`                   | Combined stdout + stderr                         |
| `exit_code` | `int \| None`           | Shell exit code (`None` if not captured)         |
| `pod_label` | `str`                   | Label of the pod that ran the command            |
| `error`     | `BaseException \| None` | Captured exception (excluded from serialisation) |

**Properties & methods:**

| Name                      | Returns | Description                                          |
|---------------------------|---------|------------------------------------------------------|
| `result.succeeded`        | `bool`  | `True` if `exit_code == 0`                           |
| `result.failed`           | `bool`  | `True` if not succeeded                              |
| `result.raise_on_error()` | `None`  | Raises `PodCommandError` if failed or `error` is set |
| `str(result)`             | `str`   | Returns `result.output`                              |

---

## `PodSession`

Async WebSocket session for executing commands inside a pod. Provider-agnostic.

### Construction

```python
# Option 1 — from a PodEndpoint
session = pw.PodSession(
    endpoint,
    namespace="production",      # optional override; auto-detected if omitted
    connect_timeout=15.0,        # default: 15.0 seconds
    auto_reconnect=False,        # default: False
    insecure=False,  # default: False — skip TLS cert verification
)

# Option 2 — parse URL directly
session = pw.PodSession.from_url(
    wss_url,
    provider,
    namespace=None,
    connect_timeout=15.0,
    auto_reconnect=False,
    insecure=False,
)
```

### Async context manager (recommended)

```python
async with pw.PodSession(endpoint) as session:
    result = await session.run("ls -la")
    print(result.output)
```

### Manual lifecycle

```python
session = pw.PodSession(endpoint)
await session.connect()
try:
    result = await session.run("whoami")
finally:
    await session.close()
```

### Properties

| Property                  | Type                | Description                                              |
|---------------------------|---------------------|----------------------------------------------------------|
| `session.endpoint`        | `PodEndpoint`       | The endpoint this session connects to                    |
| `session.state`           | `ConnectionState`   | Current lifecycle state of this session                  |
| `session.namespace`       | `str \| None`       | Detected or overridden namespace (`None` before connect) |
| `session.config`          | `PodConfig \| None` | Full config once namespace is known                      |
| `session.is_connected`    | `bool`              | `True` when state is `CONNECTED` and socket is open      |
| `session.connect_timeout` | `float`             | Timeout for the connect phase                            |
| `session.auto_reconnect`  | `bool`              | Whether to auto-reconnect on disconnection               |
| `session.insecure`        | `bool`              | Whether TLS certificate verification is skipped          |

### Methods

#### `await session.connect()`

Open the WebSocket, run provider shell initialisation, and detect the namespace.

```python
await session.connect()
```

Raises:
- `PodConnectionError` — network error or timeout
- `NamespaceDetectionError` — namespace could not be auto-detected

---

#### `await session.close()`

Gracefully close the WebSocket connection.

```python
await session.close()
```

---

#### `await session.run(command, *, timeout=30.0, check=False) → CommandResult`

Execute a single shell command and return its result.

```python
result = await session.run("cat /etc/hostname")
result = await session.run("make build", timeout=120.0)
result = await session.run("ls /must-exist", check=True)  # raises on non-zero exit
```

| Arg       | Type    | Default  | Description                                         |
|-----------|---------|----------|-----------------------------------------------------|
| `command` | `str`   | required | Shell command to execute                            |
| `timeout` | `float` | `30.0`   | Per-command timeout in seconds                      |
| `check`   | `bool`  | `False`  | If `True`, raise `PodCommandError` on non-zero exit |

Raises:
- `PodNotConnectedError` — session not connected and `auto_reconnect=False`
- `PodCommandTimeoutError` — command exceeded `timeout`
- `PodConnectionError` — WebSocket error during execution
- `PodCommandError` — non-zero exit code when `check=True`

---

#### `await session.run_many(commands, *, timeout_each=30.0, check=False, stop_on_error=False) → list[CommandResult]`

Execute a sequence of commands, returning one `CommandResult` per command.

```python
results = await session.run_many(
    ["cd /app", "git pull", "make test"],
    timeout_each=60.0,
    check=False,
    stop_on_error=True,
)
```

| Arg             | Type            | Default  | Description                                                                                           |
|-----------------|-----------------|----------|-------------------------------------------------------------------------------------------------------|
| `commands`      | `Sequence[str]` | required | Ordered list of shell commands                                                                        |
| `timeout_each`  | `float`         | `30.0`   | Per-command timeout                                                                                   |
| `check`         | `bool`          | `False`  | Raise `PodCommandError` on first non-zero exit                                                        |
| `stop_on_error` | `bool`          | `False`  | Re-raise first `PodClientError` and abort; if `False`, errors are captured into `CommandResult.error` |

> ⚠️ **Non-atomic**: the lock is acquired per command. Concurrent `run()` calls from other coroutines may interleave between commands in the batch.

---

## `PodRegistry`

Alias-based pod catalogue and session factory. Provider-agnostic; endpoints from any provider can coexist.

> The registry does **not** own or track sessions — callers manage session lifetimes.

```python
registry = pw.PodRegistry()
```

### Registration

#### `registry.register(alias, endpoint)`

```python
registry.register("web-1", endpoint)
```

Overwrites an existing alias with a warning.

Raises: `ValueError` if `alias` is not a non-empty string.

---

#### `registry.register_from_url(alias, url, provider)`

Parse `url` with `provider` and register the resulting endpoint.

```python
registry.register_from_url("web-1", wss_url, provider)
```

---

#### `registry.unregister(alias)`

Remove a registered endpoint.

```python
registry.unregister("web-1")
```

Raises: `PodNotFoundError` if alias is not registered.

---

### Lookup

#### `registry.get_endpoint(alias) → PodEndpoint`

```python
ep = registry.get_endpoint("web-1")
```

Raises: `PodNotFoundError`

---

#### `registry.get_by_service(service) → dict[str, PodEndpoint]`

Return all endpoints whose `identity.service` matches.

```python
pods = registry.get_by_service("my-app-deploy")
```

---

#### `registry.get_by_provider(provider_name) → dict[str, PodEndpoint]`

Return all endpoints belonging to a named provider.

```python
pods = registry.get_by_provider("plaintty")
```

---

### Session Factory

####
`registry.session(alias, *, namespace=None, connect_timeout=15.0, auto_reconnect=False, insecure=False) → PodSession`

Create a fresh `PodSession` for the registered alias.

```python
async with registry.session("web-1") as s:
    result = await s.run("uptime")
```

---

### Pod Discovery

#### `await registry.list_pods(provider, token, **kwargs) → list[PodIdentity]`

Enumerate pods via `provider.list_pods()` and auto-register them under `"{provider.name}/{pod_name}"` aliases.

```python
identities = await registry.list_pods(provider, token)
```

Raises: `NotImplementedError` if the provider does not support discovery (currently both built-in providers).

---

### Introspection Properties

| Property              | Type        | Description                            |
|-----------------------|-------------|----------------------------------------|
| `registry.aliases`    | `list[str]` | Sorted list of all registered aliases  |
| `registry.services`   | `list[str]` | Sorted list of distinct service names  |
| `registry.providers`  | `list[str]` | Sorted list of distinct provider names |
| `len(registry)`       | `int`       | Number of registered endpoints         |
| `"alias" in registry` | `bool`      | Membership test                        |

---

## `ConnectionState` Enum

```python
from podwrangler import ConnectionState

ConnectionState.DISCONNECTED  # initial state
ConnectionState.CONNECTING    # connect() in progress
ConnectionState.RECONNECTING  # auto-reconnect in progress
ConnectionState.CONNECTED     # ready to run commands
ConnectionState.CLOSING       # close() in progress
ConnectionState.CLOSED        # connection closed
```

Values are lowercase strings (inherits `StrEnum`).

---

## Exceptions

All exceptions inherit from `PodClientError`.

| Exception                  | When raised                                | Key attributes                                    |
|----------------------------|--------------------------------------------|---------------------------------------------------|
| `PodClientError`           | Base class                                 | —                                                 |
| `PodNotFoundError`         | Alias not in registry                      | `.alias`, `.available`                            |
| `PodConnectionError`       | WebSocket connect/network failure          | `.pod_label`, `.reason`                           |
| `PodNotConnectedError`     | Operation on disconnected session          | `.pod_label`                                      |
| `PodCommandError`          | Command exits non-zero (with `check=True`) | `.pod_label`, `.command`, `.exit_code`, `.output` |
| `PodCommandTimeoutError`   | Command exceeds timeout                    | `.pod_label`, `.command`, `.timeout`              |
| `PodConfigValidationError` | Invalid config field value                 | `.field`, `.value`, `.reason`                     |
| `PodURLParseError`         | URL doesn't match provider schema          | `.url`, `.reason`                                 |
| `NamespaceDetectionError`  | Namespace auto-detection fails             | `.reason`                                         |

---

## Default Constants

| Constant                  | Value    | Description                        |
|---------------------------|----------|------------------------------------|
| `DEFAULT_TERMINAL_COLS`   | `220`    | Default terminal width             |
| `DEFAULT_CONNECT_TIMEOUT` | `15.0 s` | WebSocket connect timeout          |
| `DEFAULT_COMMAND_TIMEOUT` | `30.0 s` | Per-command execution timeout      |
| `MAX_RECONNECT_ATTEMPTS`  | `3`      | Max auto-reconnect attempts        |
| `RECONNECT_BACKOFF_BASE`  | `2.0`    | Exponential backoff base (seconds) |

---

## Complete Usage Examples

### Example 1 — Single pod, PlainTTY

```python
import asyncio
import podwrangler as pw

async def main():
    provider = pw.PlainTTYProvider(cols=220)
    wss_url = "wss://k8s.provider.com/exec/45582/?token=<JWT>&cols=220&pod=my-app-abc-xyz"

    async with pw.PodSession.from_url(wss_url, provider) as session:
        print("Namespace:", session.namespace)

        result = await session.run("hostname")
        print(result.output)

        result = await session.run("ls /app", timeout=10.0, check=True)
        print(result.output)

asyncio.run(main())
```

---

### Example 2 — Registry with multiple pods

```python
import asyncio
import podwrangler as pw

async def main():
    provider = pw.PlainTTYProvider()
    registry = pw.PodRegistry()

    registry.register_from_url("pod-1", WSS1, provider)
    registry.register_from_url("pod-2", WSS2, provider)

    print(registry)           # PodRegistry(pods=2, ...)
    print(registry.aliases)   # ['pod-1', 'pod-2']

    async with registry.session("pod-1") as s1:
        r = await s1.run("uptime")
        print(r.output)

asyncio.run(main())
```

---

### Example 3 — Parallel execution across pods

```python
import asyncio
import podwrangler as pw

async def run_on(alias: str, registry: pw.PodRegistry, cmd: str):
    async with registry.session(alias) as s:
        return await s.run(cmd)

async def main():
    provider = pw.PlainTTYProvider()
    registry = pw.PodRegistry()
    registry.register_from_url("pod-1", WSS1, provider)
    registry.register_from_url("pod-2", WSS2, provider)

    results = await asyncio.gather(
        run_on("pod-1", registry, "hostname"),
        run_on("pod-2", registry, "hostname"),
    )
    for r in results:
        print(r.pod_label, "→", r.output.strip())

asyncio.run(main())
```

---

### Example 4 — run_many with error capture

```python
async with pw.PodSession.from_url(wss_url, provider) as session:
    results = await session.run_many(
        ["cd /app", "git pull", "pip install -r requirements.txt", "pytest"],
        timeout_each=120.0,
        stop_on_error=True,
    )
    for r in results:
        status = "✓" if r.succeeded else "✗"
        print(f"{status} [{r.exit_code}] {r.command}")
        if r.failed:
            print(r.output)
```

---

### Example 5 — Auto-reconnect session

```python
session = pw.PodSession(
    endpoint,
    auto_reconnect=True,
    connect_timeout=20.0,
)
await session.connect()

# If the connection drops, run() will automatically reconnect
# (up to MAX_RECONNECT_ATTEMPTS=3 times with exponential backoff)
result = await session.run("echo hello")
await session.close()
```

---

### Example 6 — Manual PodEndpoint construction (no URL parsing)

```python
provider = pw.PlainTTYProvider(cols=329)

identity = pw.PodIdentity(
    pod_name="transport-grm-deploy-6f9db84d4-7d4qx",
    service="transport-grm-deploy",
    deployment="6f9db84d4",
    cluster="45582",   # PlainTTY service_id goes here
    cols=329,
)

endpoint = pw.PodEndpoint(
    identity=identity,
    provider=provider,
    token="<JWT>",
)

async with pw.PodSession(endpoint, namespace="my-namespace") as s:
    r = await s.run("env | grep K8S")
    print(r.output)
```

---

### Example 7 — KubernetesProvider (URL building only)

```python
provider = pw.KubernetesProvider(
    host="k8s.example.com:6443",
    use_tls=True,
    shell_cmd=["/bin/bash"],
)

# Parse a K8s exec URL (token is NOT in the URL; pass separately)
endpoint = pw.PodEndpoint.from_url(
    "wss://k8s.example.com:6443/api/v1/namespaces/prod/pods/my-pod-abc/exec"
    "?command=%2Fbin%2Fbash&stdin=true&stdout=true&stderr=true&tty=true",
    provider,
)
# Supply the Bearer token explicitly
endpoint = pw.PodEndpoint(
    identity=endpoint.identity,
    provider=provider,
    token="<Bearer-token>",
)
# Note: init_shell is not yet implemented for KubernetesProvider
```

---

### Example 8 — Error handling

```python
import podwrangler as pw

async def safe_run(session: pw.PodSession, cmd: str):
    try:
        result = await session.run(cmd, check=True)
        return result
    except pw.PodCommandTimeoutError as e:
        print(f"Timed out after {e.timeout}s: {e.command}")
    except pw.PodCommandError as e:
        print(f"Exit {e.exit_code}: {e.output}")
    except pw.PodConnectionError as e:
        print(f"Connection lost: {e.reason}")
    except pw.PodNotConnectedError:
        print("Session is not connected")
```

---

## Implementing a Custom Provider

Any class that satisfies the `ProviderSpec` protocol (no inheritance required) can be used as a provider:

```python
class MyProvider:
    name = "myprovider"

    def build_wss_schema(self, identity: pw.PodIdentity, token: str) -> pw.WssSchema:
        url = f"wss://my.service.com/exec/{identity.pod_name}?token={token}"
        return pw.WssSchema(url=url, is_binary_framed=False)

    def parse_url(self, url: str) -> tuple[pw.PodIdentity, str]:
        # parse url → return (PodIdentity, token)
        ...

    async def init_shell(self, ws, schema: pw.WssSchema) -> None:
        # drain banner, suppress prompt, etc.
        ...

    async def detect_namespace(self, ws, identity: pw.PodIdentity, schema: pw.WssSchema) -> str:
        return identity.namespace or "default"

    async def list_pods(self, token: str, **kwargs) -> list[pw.PodIdentity]:
        raise NotImplementedError

# Use it exactly like a built-in provider
provider = MyProvider()
async with pw.PodSession.from_url(my_url, provider) as s:
    print(await s.run("hostname"))
```
