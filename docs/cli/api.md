# PodWrangler CLI — Complete Usage Documentation

> **Version:** 0.1.0 · **Python:** ≥ 3.13 · **Requires:** PodWrangler REST API (local or remote)

The PodWrangler CLI is a Rich-powered terminal interface for managing pods and executing commands via the PodWrangler REST API. It can connect to a remote API instance or spin up a local embedded server automatically.

---

## Installation

```bash
poetry install
```

The `podwrangler` script entry point is registered automatically:

```bash
podwrangler --help
# or
python -m cli.main --help
```

---

## Configuration

The CLI resolves the API base URL in the following priority order:

1. `--api-url` / `-u` option on the individual command
2. `PODWRANGLER_API_URL` environment variable
3. `api_url` key in `~/.podwrangler.toml`
4. Default: `http://127.0.0.1:8000`

An optional Bearer token can be set via `PODWRANGLER_API_KEY` for authenticated deployments.

### `~/.podwrangler.toml` example

```toml
api_url = "https://podwrangler.example.com"
```

---

## Global Options

These options are available on the root `podwrangler` command:

| Option          | Short | Default         | Description                                              |
|-----------------|-------|-----------------|----------------------------------------------------------|
| `--local`       | `-L`  | `false`         | Auto-start a local API server before running the command |
| `--local-host`  |       | `127.0.0.1`     | Host for the embedded local server                       |
| `--local-port`  |       | `8000`          | Port for the embedded local server                       |

### `--local` flag

When `--local` is passed, the CLI:

1. Checks if `127.0.0.1:8000` is already accepting connections.
2. If not, starts a uvicorn server in a **daemon thread** (max 10 s wait).
3. Injects `PODWRANGLER_API_URL` so all sub-commands use the local server.

```bash
podwrangler --local pod list
podwrangler --local exec run prod-web "uptime"
```

---

## Top-level Commands

### `health`

Check whether the API is reachable and healthy.

```bash
podwrangler health [--api-url URL]
```

**Output (success):**

```
✔ API is ok  —  http://127.0.0.1:8000
```

**Output (failure):**

```
✖ API unreachable: Connection refused
```

---

### `serve`

Start the PodWrangler API server in the **foreground** (useful for development).

```bash
podwrangler serve [--host HOST] [--port PORT]
```

| Option   | Short | Default     | Description   |
|----------|-------|-------------|---------------|
| `--host` | `-H`  | `127.0.0.1` | Bind address  |
| `--port` | `-p`  | `8000`      | Bind port     |

---

## `pod` — Pod Management

```bash
podwrangler pod [COMMAND]
```

### `pod list`

List all registered pods in a Rich table.

```bash
podwrangler pod list [--api-url URL]
```

**Example output:**

```
 Alias       Provider    Namespace    URL
 prod-web    plaintty    production   wss://k8s.provider.com/exec/12345/
 staging     plaintty    staging      wss://k8s.provider.com/exec/67890/
```

---

### `pod show`

Show full details for a single pod.

```bash
podwrangler pod show ALIAS [--api-url URL]
```

| Argument | Description      |
|----------|------------------|
| `ALIAS`  | Pod alias to show |

---

### `pod add`

Register a new pod.

```bash
podwrangler pod add \
  --alias ALIAS \
  --provider PROVIDER \
  --url URL \
  [--token TOKEN] \
  [--namespace NAMESPACE] \
  [--api-url URL]
```

| Option        | Short | Required | Description                              |
|---------------|-------|----------|------------------------------------------|
| `--alias`     | `-a`  | ✔        | Unique alias for the pod                 |
| `--provider`  | `-p`  | ✔        | Provider name: `plaintty` or `kubernetes`|
| `--url`       |       | ✔        | WebSocket URL for the pod                |
| `--token`     | `-t`  | —        | Auth token (default: `""`)               |
| `--namespace` | `-n`  | —        | Namespace override                       |

**Example:**

```bash
podwrangler pod add \
  --alias prod-web \
  --provider plaintty \
  --url "wss://k8s.provider.com/exec/12345/" \
  --token "my-secret-token" \
  --namespace production
```

---

### `pod update`

Update an existing pod's connection details. Only provided fields are changed.

```bash
podwrangler pod update ALIAS \
  [--url URL] \
  [--token TOKEN] \
  [--namespace NAMESPACE] \
  [--api-url URL]
```

| Argument      | Description              |
|---------------|--------------------------|
| `ALIAS`       | Pod alias to update      |

| Option        | Short | Description              |
|---------------|-------|--------------------------|
| `--url`       |       | New WebSocket URL        |
| `--token`     | `-t`  | New auth token           |
| `--namespace` | `-n`  | New namespace override   |

---

### `pod remove`

Unregister a pod. Prompts for confirmation unless `--yes` is passed.

```bash
podwrangler pod remove ALIAS [--yes] [--api-url URL]
```

| Argument | Description           |
|----------|-----------------------|
| `ALIAS`  | Pod alias to remove   |

| Option  | Short | Description              |
|---------|-------|--------------------------|
| `--yes` | `-y`  | Skip confirmation prompt |

---

## `exec` — Command Execution

```bash
podwrangler exec [COMMAND]
```

### `exec run`

Run a shell command on a **single pod** and display the result.

```bash
podwrangler exec run ALIAS COMMAND \
  [--timeout SECONDS] \
  [--check] \
  [--api-url URL]
```

| Argument  | Description                    |
|-----------|--------------------------------|
| `ALIAS`   | Pod alias to run the command on|
| `COMMAND` | Shell command to execute       |

| Option      | Short | Default | Description                         |
|-------------|-------|---------|-------------------------------------|
| `--timeout` | `-T`  | `60.0`  | Timeout in seconds                  |
| `--check`   |       | `false` | Exit with code 1 on non-zero result |

**Example:**

```bash
podwrangler exec run prod-web "df -h /"
```

**Example output:**

```
Pod:      prod-web
Command:  df -h /
Exit:     0  ✔
─────────────────────────────────────────
Filesystem      Size  Used Avail Use% Mounted on
/dev/sda1        50G   12G   38G  24% /
```

---

### `exec run-many`

Run a shell command on **multiple pods in parallel** and display all results.

```bash
podwrangler exec run-many \
  --aliases ALIAS1,ALIAS2,... \
  COMMAND \
  [--timeout SECONDS] \
  [--check] \
  [--api-url URL]
```

| Option      | Short | Required | Description                              |
|-------------|-------|----------|------------------------------------------|
| `--aliases` | `-a`  | ✔        | Comma-separated list of pod aliases      |
| `--timeout` | `-T`  | `60.0`   | Per-pod timeout in seconds               |
| `--check`   |       | `false`  | Exit with code 1 if any pod has errors   |

**Example:**

```bash
podwrangler exec run-many --aliases prod-web,prod-worker "uptime"
```

Exits with code `1` if the `errors` array in the response is non-empty.

---

### `exec history`

Show command execution history. Optionally filter by pod alias.

```bash
podwrangler exec history [ALIAS] [--api-url URL]
```

| Argument | Description                                    |
|----------|------------------------------------------------|
| `ALIAS`  | (optional) Filter history to this pod alias    |

**Example output:**

```
 Time                  Pod         Command   Exit  OK
 2024-01-01 12:00:00   prod-web    uptime    0     ✔
 2024-01-01 11:55:00   prod-web    df -h /   0     ✔
 2024-01-01 11:50:00   staging     uptime    1     ✖
```

---

## Environment Variables

| Variable               | Description                                              |
|------------------------|----------------------------------------------------------|
| `PODWRANGLER_API_URL`  | API base URL (overrides config file and default)         |
| `PODWRANGLER_API_KEY`  | Bearer token sent as `Authorization: Bearer <key>`       |

---

## Exit Codes

| Code | Meaning                                                  |
|------|----------------------------------------------------------|
| `0`  | Success                                                  |
| `1`  | Command failed, API error, or pod not found              |

---

## Typical Workflows

### Local development (embedded server)

```bash
# Start server + register a pod + run a command — all in one session
podwrangler --local pod add --alias dev --provider plaintty \
  --url "wss://k8s.provider.com/exec/99999/"
podwrangler --local exec run dev "hostname"
```

### Remote production instance

```bash
export PODWRANGLER_API_URL=https://podwrangler.example.com

podwrangler pod list
podwrangler exec run prod-web "systemctl status nginx"
podwrangler exec run-many --aliases prod-web,prod-worker "uptime"
podwrangler exec history prod-web
```

### Quick health check

```bash
podwrangler health --api-url https://podwrangler.example.com
```
