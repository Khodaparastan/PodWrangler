# PodWrangler — Agent Guidelines

> Operational guidelines for AI agents (Copilot, Claude, GPT, Cursor, Junie, etc.) working
> with or on the `podwrangler` codebase. Read this before writing, editing, or reviewing any
> code that touches this library.

---

## 1. Before You Start

- Read `docs/llms.md` for the full API surface, method signatures, and constraints.
- Read `docs/arch.md` for architectural decisions and design rationale.
- Read `docs/api.md` for usage examples and patterns.
- Do **not** rely solely on your training data — the library is actively evolving.

---

## 2. Core Design Rules (Never Violate)

| Rule                             | Detail                                                                                                                                                                                                |
|----------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| **Provider-agnostic**            | `PodSession` and `PodRegistry` must never contain provider-specific logic. All provider behaviour lives in `ProviderSpec` implementations.                                                            |
| **Frozen models**                | `PodIdentity`, `WssSchema`, `PodEndpoint`, `PodConfig`, `CommandResult` are frozen Pydantic models. Never mutate them; create new instances instead.                                                  |
| **Async-only I/O**               | All network operations are `async`. Never introduce blocking I/O (`requests`, `subprocess`, `time.sleep`) inside session or provider code.                                                            |
| **Structural provider protocol** | `ProviderSpec` is a `Protocol` — no inheritance required. A custom provider only needs to implement the five methods: `build_wss_schema`, `parse_url`, `init_shell`, `detect_namespace`, `list_pods`. |
| **Token secrecy**                | Tokens are stored as `pydantic.SecretStr`. Never log, print, or serialize raw token values. `WssSchema.extra` auto-redacts tokens in `repr()`.                                                        |
| **Single public import path**    | All public symbols are re-exported from `podwrangler/__init__.py`. Never instruct users to import from sub-modules (e.g. `from podwrangler.session import PodSession` is wrong).                      |

---

## 3. What Is and Is Not Implemented

Always check implementation status before generating code that calls these methods:

| Method             | Provider             | Status                                           |
|--------------------|----------------------|--------------------------------------------------|
| `build_wss_schema` | PlainTTY, Kubernetes | ✅ Implemented                                    |
| `parse_url`        | PlainTTY, Kubernetes | ✅ Implemented                                    |
| `init_shell`       | PlainTTY             | ✅ Implemented                                    |
| `detect_namespace` | PlainTTY             | ✅ Implemented (reads serviceaccount file)        |
| `detect_namespace` | Kubernetes           | ✅ Implemented (returns `identity.namespace`)     |
| `init_shell`       | Kubernetes           | ❌ Not implemented — raises `NotImplementedError` |
| `list_pods`        | PlainTTY             | ❌ Not implemented — raises `NotImplementedError` |
| `list_pods`        | Kubernetes           | ❌ Not implemented — raises `NotImplementedError` |

> If a user asks you to use `list_pods` or `KubernetesProvider` sessions, warn them about
> the unimplemented methods before generating code.

---

## 4. Code Generation Rules

### 4.1 Imports

```python
# CORRECT
import podwrangler as pw
pw.PodSession(...)

# WRONG — never import from sub-modules
from podwrangler.session import PodSession
from podwrangler.providers.plaintty import PlainTTYProvider
```

### 4.2 Session Lifecycle

Always use the async context manager unless the user explicitly needs manual lifecycle control:

```python
# PREFERRED
async with pw.PodSession(endpoint) as session:
    result = await session.run("hostname")

# ACCEPTABLE (manual)
session = pw.PodSession(endpoint)
await session.connect()
try:
    result = await session.run("hostname")
finally:
    await session.close()
```

### 4.3 Method Signatures — Do Not Invent Arguments

Only these arguments exist on `session.run()`:

```python
await session.run(
    command: str,          # required
    timeout: float = 30.0,
    check: bool = False,
)
```

Only these arguments exist on `session.run_many()`:

```python
await session.run_many(
    commands: Sequence[str],   # required
    timeout_each: float = 30.0,
    check: bool = False,
    stop_on_error: bool = False,
)
```

### 4.4 PodRegistry Does Not Own Sessions

The registry is a catalogue and factory only. It does not track, pool, or close sessions.
Always manage session lifetime in the calling code:

```python
# CORRECT
async with registry.session("web-1") as s:
    await s.run("uptime")

# WRONG — registry has no .close_all(), .sessions, or .disconnect()
registry.close_all()
```

### 4.5 CommandResult Is Not a String

`CommandResult` is a Pydantic model. Access `.output` explicitly:

```python
result = await session.run("hostname")
print(result.output)          # CORRECT
print(str(result))            # also works — __str__ returns output
print(result)                 # WRONG — prints model repr, not output text
```

### 4.6 PlainTTY `cluster` Field = `service_id`

When constructing `PodIdentity` for PlainTTY manually, the numeric service ID goes in `cluster`:

```python
identity = pw.PodIdentity(
    pod_name="my-app-abc-xyz",
    cluster="45582",   # PlainTTY service_id — NOT a Kubernetes cluster name
)
```

---

## 5. Error Handling Patterns

Always catch the most specific exception first. The full hierarchy:

```
PodClientError
├── PodNotFoundError          (.alias, .available)
├── PodConnectionError        (.pod_label, .reason)
├── PodNotConnectedError      (.pod_label)
├── PodCommandError           (.pod_label, .command, .exit_code, .output)
├── PodCommandTimeoutError    (.pod_label, .command, .timeout)
├── PodConfigValidationError  (.field, .value, .reason)
├── PodURLParseError          (.url, .reason)
└── NamespaceDetectionError   (.reason)
```

Recommended pattern:

```python
try:
    result = await session.run(cmd, check=True)
except pw.PodCommandTimeoutError as e:
    # e.timeout, e.command
except pw.PodCommandError as e:
    # e.exit_code, e.output, e.command
except pw.PodConnectionError as e:
    # e.reason
except pw.PodClientError:
    # catch-all for any other pod error
```

---

## 6. Adding a New Provider

Follow this checklist when implementing a new `ProviderSpec`:

- [ ] Define a plain class (no inheritance needed) with `name: str` attribute.
- [ ] Implement all five protocol methods: `build_wss_schema`, `parse_url`, `init_shell`, `detect_namespace`, `list_pods`.
- [ ] If a method is not yet supported, raise `NotImplementedError` with a descriptive message — never silently return `None` or an empty result.
- [ ] `build_wss_schema` must return a `WssSchema` instance (frozen Pydantic model).
- [ ] `parse_url` must return `tuple[PodIdentity, str]` — `(identity, token)`.
- [ ] `init_shell` receives the live websocket and `WssSchema`; it must drain any banner and leave the shell in a clean, prompt-free state.
- [ ] `detect_namespace` must return a non-empty string; raise `NamespaceDetectionError` on failure.
- [ ] Do **not** add provider-specific logic to `PodSession` or `PodRegistry`.
- [ ] Export the new provider class from `podwrangler/__init__.py` and add it to `__all__`.

---

## 7. Modifying Existing Code

### Session (`session.py`)
- The command execution lock (`_lock`) is per-session. Do not remove it — concurrent `run()` calls must be serialised.
- `auto_reconnect` uses exponential backoff with `MAX_RECONNECT_ATTEMPTS` and `RECONNECT_BACKOFF_BASE` from `consts.py`. Do not hardcode retry values.
- State transitions must follow: `DISCONNECTED → CONNECTING → CONNECTED → CLOSING → CLOSED`.

### Models (`models.py`)
- All models are frozen. If a new field is needed, add it with a default so existing construction sites don't break.
- Tokens must use `pydantic.SecretStr` — never `str`.
- `WssSchema.extra` is `dict[str, Any]`; token values stored there must be redacted in `model_serializer`.

### Constants (`consts.py`)
- All magic numbers (timeouts, limits, regex patterns, file paths) live here. Never hardcode them in session or provider code.

### Exceptions (`exceptions.py`)
- All exceptions inherit from `PodClientError`. Never raise a bare `Exception` or `RuntimeError` from library code.
- Each exception class carries structured attributes (not just a message string) — preserve this pattern when adding new exceptions.

---

## 8. Testing Guidelines

- All tests must be async (`pytest-asyncio`).
- Mock the WebSocket layer (`websockets.connect`) — never open real network connections in unit tests.
- Provider tests should cover: valid URL round-trip (`build_wss_schema` → `parse_url`), invalid URL rejection (`PodURLParseError`), and `init_shell` banner-drain logic.
- Session tests should cover: connect/close lifecycle, `run()` timeout, `run()` with `check=True` on non-zero exit, and `auto_reconnect` retry logic.
- Use `PodIdentity` and `WssSchema` fixtures — do not construct raw dicts and bypass Pydantic validation.

---

## 9. Things Agents Must Never Do

- ❌ Call `list_pods()` on `PlainTTYProvider` or `KubernetesProvider` — it raises `NotImplementedError`.
- ❌ Use `KubernetesProvider` for a full session (connect + run) — `init_shell` is not implemented.
- ❌ Import from sub-modules (`podwrangler.session`, `podwrangler.models`, etc.).
- ❌ Mutate frozen model instances — always construct new ones.
- ❌ Log or print raw token strings — use `.get_secret_value()` only when strictly necessary and never in logs.
- ❌ Add `await asyncio.sleep()` or blocking calls inside `PodSession` or provider methods.
- ❌ Invent method names like `session.execute()`, `session.send()`, `registry.close_all()`, `registry.sessions` — they do not exist.
- ❌ Assume `session.namespace` is set before `connect()` is called — it is `None` until connection completes.
- ❌ Assume `CommandResult` is a string — always access `.output`.
- ❌ Raise bare `Exception` or `RuntimeError` from library code — use the appropriate `PodClientError` subclass.

---

## 10. Quick Reference

```python
import podwrangler as pw

# --- Providers ---
provider = pw.PlainTTYProvider(cols=220)
provider = pw.KubernetesProvider(host="k8s.example.com:6443", use_tls=True)

# --- Session from URL ---
async with pw.PodSession.from_url(wss_url, provider) as s:
    r = await s.run("hostname")
    print(r.output)

# --- Session from endpoint ---
identity = pw.PodIdentity(pod_name="my-pod", cluster="45582")
endpoint = pw.PodEndpoint(identity=identity, provider=provider, token="<JWT>")
async with pw.PodSession(endpoint, namespace="prod") as s:
    r = await s.run("uptime", timeout=10.0, check=True)

# --- Registry ---
registry = pw.PodRegistry()
registry.register_from_url("web-1", wss_url, provider)
async with registry.session("web-1") as s:
    r = await s.run("ls /app")

# --- run_many ---
results = await s.run_many(["cd /app", "git pull"], timeout_each=60.0, stop_on_error=True)

# --- Error handling ---
try:
    await s.run("bad-cmd", check=True)
except pw.PodCommandError as e:
    print(e.exit_code, e.output)
except pw.PodCommandTimeoutError as e:
    print(e.timeout)
```
