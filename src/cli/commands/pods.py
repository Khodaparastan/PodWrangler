"""CLI commands for pod management."""

from __future__ import annotations

import typer

from cli import client, output

app = typer.Typer(help="Manage pods (list, add, show, update, remove).")


@app.command("list")
def list_pods(
    api_url: str | None = typer.Option(
        None, "--api-url", "-u", envvar="PODWRANGLER_API_URL", help="Override API base URL."
    ),
):
    """List all registered pods."""
    try:
        pods = client.list_pods(base_url=api_url)
        output.pods_table(pods)
    except RuntimeError as exc:
        output.error(str(exc))
        raise typer.Exit(1)


@app.command("show")
def show_pod(
    alias: str = typer.Argument(..., help="Pod alias."),
    url_only: bool = typer.Option(
        False, "--url", is_flag=True, help="Print only the raw WebSocket URL."
    ),
    api_url: str | None = typer.Option(None, "--api-url", "-u", envvar="PODWRANGLER_API_URL"),
):
    """Show details for a single pod."""
    try:
        if url_only:
            result = client.get_pod_url(alias, base_url=api_url)
            typer.echo(result["url"])
        else:
            pod = client.get_pod(alias, base_url=api_url)
            output.pod_detail(pod)
    except RuntimeError as exc:
        output.error(str(exc))
        raise typer.Exit(1)


@app.command("add")
def add_pod(
    alias: str = typer.Option(..., "--alias", "-a", help="Unique alias for the pod."),
    provider: str = typer.Option(
        ..., "--provider", "-p", help="Provider name (plaintty / kubernetes)."
    ),
    url: str = typer.Option(..., "--url", help="WebSocket URL for the pod."),
    token: str = typer.Option("", "--token", "-t", help="Auth token."),
    namespace: str | None = typer.Option(None, "--namespace", "-n", help="Namespace override."),
    insecure: bool = typer.Option(False, "--insecure", "-k", help="Skip TLS certificate verification."),
    api_url: str | None = typer.Option(None, "--api-url", "-u", envvar="PODWRANGLER_API_URL"),
):
    """Register a new pod."""
    payload = {
        "alias": alias,
        "provider_name": provider,
        "url": url,
        "token": token,
        "namespace": namespace,
        "insecure": insecure,
    }
    try:
        pod = client.create_pod(payload, base_url=api_url)
        output.success(f"Pod [bold cyan]{pod['alias']}[/] registered.")
        output.pod_detail(pod)
    except RuntimeError as exc:
        output.error(str(exc))
        raise typer.Exit(1)


@app.command("update")
def update_pod(
    alias: str = typer.Argument(..., help="Pod alias to update."),
    url: str | None = typer.Option(None, "--url", help="New WebSocket URL."),
    token: str | None = typer.Option(None, "--token", "-t", help="New auth token."),
    namespace: str | None = typer.Option(None, "--namespace", "-n", help="New namespace."),
    insecure: bool | None = typer.Option(None, "--insecure/--no-insecure", "-k", help="Skip TLS certificate verification."),
    api_url: str | None = typer.Option(None, "--api-url", "-u", envvar="PODWRANGLER_API_URL"),
):
    """Update an existing pod's connection details."""
    payload = {
        k: v
        for k, v in {"url": url, "token": token, "namespace": namespace, "insecure": insecure}.items()
        if v is not None
    }
    if not payload:
        output.warn("Nothing to update — provide at least one of --url, --token, --namespace.")
        raise typer.Exit(0)
    try:
        pod = client.update_pod(alias, payload, base_url=api_url)
        output.success(f"Pod [bold cyan]{pod['alias']}[/] updated.")
        output.pod_detail(pod)
    except RuntimeError as exc:
        output.error(str(exc))
        raise typer.Exit(1)


@app.command("remove")
def remove_pod(
    alias: str = typer.Argument(..., help="Pod alias to remove."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
    api_url: str | None = typer.Option(None, "--api-url", "-u", envvar="PODWRANGLER_API_URL"),
):
    """Unregister a pod."""
    if not yes:
        typer.confirm(f"Remove pod '{alias}'?", abort=True)
    try:
        client.delete_pod(alias, base_url=api_url)
        output.success(f"Pod [bold cyan]{alias}[/] removed.")
    except RuntimeError as exc:
        output.error(str(exc))
        raise typer.Exit(1)
