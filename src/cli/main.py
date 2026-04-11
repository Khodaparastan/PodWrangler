"""PodWrangler CLI entrypoint."""

from __future__ import annotations

import socket
import threading
import time

import typer
from rich.console import Console

from cli import client, output
from cli.commands import exec as exec_cmd
from cli.commands import pods as pods_cmd

console = Console()

app = typer.Typer(
    name="podwrangler",
    help="PodWrangler — manage and execute commands on pods across providers.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)

app.add_typer(pods_cmd.app, name="pod")
app.add_typer(exec_cmd.app, name="exec")


# ── local server helpers ──────────────────────────────────────────────────────


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _start_local_server(host: str, port: int) -> None:
    """Start uvicorn in a daemon thread."""
    import uvicorn

    from api.app import create_app

    server_app = create_app()
    config = uvicorn.Config(server_app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()

    # Wait until the port is accepting connections (max 10 s)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if _port_open(host, port):
            return
        time.sleep(0.1)
    output.error("Local API server did not start in time.")
    raise typer.Exit(1)


# ── top-level commands ────────────────────────────────────────────────────────


@app.command("health")
def health_check(
    api_url: str | None = typer.Option(None, "--api-url", "-u", envvar="PODWRANGLER_API_URL"),
):
    """Check API health."""
    try:
        data = client.health(base_url=api_url)
        output.success(
            f"API is [bold green]{data.get('status', 'ok')}[/]  —  {api_url or 'http://127.0.0.1:8000'}"
        )
    except Exception as exc:
        output.error(f"API unreachable: {exc}")
        raise typer.Exit(1)


@app.command("serve")
def serve(
    host: str = typer.Option("127.0.0.1", "--host", "-H", help="Bind host."),
    port: int = typer.Option(8000, "--port", "-p", help="Bind port."),
):
    """Start the PodWrangler API server locally (foreground)."""
    import uvicorn

    from api.app import create_app

    output.info(f"Starting PodWrangler API on http://{host}:{port} …")
    uvicorn.run(create_app(), host=host, port=port)


# ── callback: --local flag wires all sub-commands to an embedded server ───────


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    local: bool = typer.Option(
        False,
        "--local",
        "-L",
        help="Spin up a local API server automatically before running the command.",
        is_eager=False,
    ),
    local_host: str = typer.Option("127.0.0.1", "--local-host", hidden=True),
    local_port: int = typer.Option(8000, "--local-port", hidden=True),
) -> None:
    """
    [bold cyan]PodWrangler[/bold cyan] CLI

    Set [bold]PODWRANGLER_API_URL[/bold] (or use [bold]--api-url[/bold]) to point at a remote instance.
    Use [bold]--local[/bold] to auto-start a local API server for the duration of the command.
    """
    if ctx.invoked_subcommand is None:
        return

    if local:
        url = f"http://{local_host}:{local_port}"
        if _port_open(local_host, local_port):
            output.info(f"Local server already running at {url}")
        else:
            output.info(f"Starting local API server at {url} …")
            _start_local_server(local_host, local_port)
            output.success(f"Local API server ready at {url}")
        # Inject the URL so every sub-command picks it up via env
        import os

        os.environ["PODWRANGLER_API_URL"] = url


def run() -> None:
    app()


if __name__ == "__main__":
    run()
