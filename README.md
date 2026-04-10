# PodWrangler

An async Python library for executing shell commands inside Kubernetes pods over WebSocket connections. Provider-agnostic — the same session and registry API works with RunFlare, native Kubernetes, or any custom provider.

## Features

- **Async-first** — built on `asyncio` and `websockets`
- **Provider-agnostic** — swap RunFlare, Kubernetes, or a custom provider without changing application code
- **Registry** — alias-based catalogue for managing multiple pod endpoints
- **Auto-reconnect** — optional exponential-backoff reconnection on connection loss
- **Structured results** — every command returns a `CommandResult` with output, exit code, and error
- **Token safety** — auth tokens are automatically redacted from `repr()` and serialisation output
- **Typed models** — all data models are frozen Pydantic v2 models

## Requirements

- Python ≥ 3.13
- `websockets` ≥ 16.0
- `pydantic` ≥ 2.10

## Installation

```bash
pip install podwrangler
```

Or with Poetry:

```bash
poetry add podwrangler
```

## Quick Start

```python
import asyncio
import podwrangler as pw

async def main():
    provider = pw.RunFlareProvider()
    wss_url = "wss://stream.runflare.com/exec/45582/?token=<JWT>&cols=220&pod=my-app-abc-xyz"

    async with pw.PodSession.from_url(wss_url, provider) as session:
        result = await session.run("hostname")
        print(result.output)

asyncio.run(main())
```

## Usage

### Providers

#### RunFlare

```python
provider = pw.RunFlareProvider(cols=220)
```

#### Kubernetes

```python
provider = pw.KubernetesProvider(
    host="k8s.example.com:6443",
    use_tls=True,
    shell_cmd=["/bin/sh"],
)
```

> **Note:** `KubernetesProvider.init_shell` and `list_pods` are not yet implemented.

---

### Single Pod Session

```python
async with pw.PodSession.from_url(wss_url, provider) as session:
    # Run a single command
    result = await session.run("ls -la /app")
    print(result.output)

    # Run with timeout and strict exit-code check
    result = await session.run("make test", timeout=120.0, check=True)

    # Run a sequence of commands
    results = await session.run_many(
        ["cd /app", "git pull", "pip install -r requirements.txt"],
        timeout_each=60.0,
        stop_on_error=True,
    )
    for r in results:
        print("✓" if r.succeeded else "✗", r.command)
```

---

### Registry — Multiple Pods

```python
registry = pw.PodRegistry()
registry.register_from_url("web-1", WSS_URL_1, provider)
registry.register_from_url("web-2", WSS_URL_2, provider)

print(registry.aliases)   # ['web-1', 'web-2']

async with registry.session("web-1") as s:
    result = await s.run("uptime")
    print(result.output)
```

---

### Parallel Execution

```python
async def run_on(alias, registry, cmd):
    async with registry.session(alias) as s:
        return await s.run(cmd)

results = await asyncio.gather(
    run_on("web-1", registry, "hostname"),
    run_on("web-2", registry, "hostname"),
)
for r in results:
    print(r.pod_label, "→", r.output.strip())
```

---

### Error Handling

```python
try:
    result = await session.run("ls /missing", check=True)
except pw.PodCommandTimeoutError as e:
    print(f"Timed out after {e.timeout}s")
except pw.PodCommandError as e:
    print(f"Exit {e.exit_code}: {e.output}")
except pw.PodConnectionError as e:
    print(f"Connection error: {e.reason}")
```

---

### Auto-Reconnect

```python
session = pw.PodSession(endpoint, auto_reconnect=True, connect_timeout=20.0)
await session.connect()
result = await session.run("echo hello")   # reconnects automatically if needed
await session.close()
```

---

### Manual Endpoint Construction

```python
provider = pw.RunFlareProvider(cols=220)

identity = pw.PodIdentity(
    pod_name="my-app-deploy-abc12-xyz99",
    service="my-app-deploy",
    deployment="abc12",
    cluster="45582",   # RunFlare service_id
    cols=220,
)

endpoint = pw.PodEndpoint(identity=identity, provider=provider, token="<JWT>")

async with pw.PodSession(endpoint, namespace="production") as s:
    r = await s.run("env | grep K8S")
    print(r.output)
```

---

### Custom Provider

Any class that satisfies the `ProviderSpec` protocol can be used as a provider — no inheritance required:

```python
class MyProvider:
    name = "myprovider"

    def build_wss_schema(self, identity: pw.PodIdentity, token: str) -> pw.WssSchema:
        url = f"wss://my.service.com/exec/{identity.pod_name}?token={token}"
        return pw.WssSchema(url=url, is_binary_framed=False)

    def parse_url(self, url: str) -> tuple[pw.PodIdentity, str]:
        ...

    async def init_shell(self, ws, schema: pw.WssSchema) -> None:
        ...

    async def detect_namespace(self, ws, identity, schema) -> str:
        return identity.namespace or "default"

    async def list_pods(self, token: str, **kwargs) -> list[pw.PodIdentity]:
        raise NotImplementedError

async with pw.PodSession.from_url(my_url, MyProvider()) as s:
    print(await s.run("hostname"))
```

## API Reference

See [`docs/api.md`](docs/api.md) for the full API reference.

## Architecture

See [`docs/arch.md`](docs/arch.md) for architecture notes.

## Exceptions

All exceptions inherit from `PodClientError`:

| Exception | When raised |
|---|---|
| `PodNotFoundError` | Alias not in registry |
| `PodConnectionError` | WebSocket connect/network failure |
| `PodNotConnectedError` | Operation on disconnected session |
| `PodCommandError` | Non-zero exit code with `check=True` |
| `PodCommandTimeoutError` | Command exceeded timeout |
| `PodConfigValidationError` | Invalid config field value |
| `PodURLParseError` | URL doesn't match provider schema |
| `NamespaceDetectionError` | Namespace auto-detection failed |

## Default Constants

| Constant | Value |
|---|---|
| `DEFAULT_TERMINAL_COLS` | `220` |
| `DEFAULT_CONNECT_TIMEOUT` | `15.0 s` |
| `DEFAULT_COMMAND_TIMEOUT` | `30.0 s` |
| `MAX_RECONNECT_ATTEMPTS` | `3` |
| `RECONNECT_BACKOFF_BASE` | `2.0 s` |

## License

MIT — see [LICENSE](LICENSE) for details.

## Author

Mohammad Khodaparastan — [mohammad@khodaparastan.com](mailto:mohammad@khodaparastan.com)
