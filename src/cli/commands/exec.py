"""CLI commands for executing commands on pods and viewing history."""

from __future__ import annotations

import typer

from cli import client, output

app = typer.Typer(help="Execute commands on pods and view history.")


@app.command("run")
def run_command(
    alias: str = typer.Argument(..., help="Pod alias to run the command on."),
    command: str = typer.Argument(..., help="Shell command to execute."),
    timeout: float = typer.Option(60.0, "--timeout", "-T", help="Timeout in seconds."),
    check: bool = typer.Option(False, "--check", help="Raise error on non-zero exit code."),
    insecure: bool = typer.Option(False, "--insecure", "-k", help="Skip TLS certificate verification."),
    api_url: str | None = typer.Option(None, "--api-url", "-u", envvar="PODWRANGLER_API_URL"),
):
    """Run a shell command on a single pod."""
    try:
        if insecure:
            client.update_pod(alias, {"insecure": True}, base_url=api_url)
        with output.console.status(f"Running on [cyan]{alias}[/]…", spinner="dots"):
            result = client.exec_pod(alias, command, timeout=timeout, check=check, base_url=api_url)
        output.command_result(result)
        if not result.get("succeeded"):
            raise typer.Exit(1)
    except RuntimeError as exc:
        output.error(str(exc))
        raise typer.Exit(1)


@app.command("run-many")
def run_many(
    aliases: str = typer.Option(
        ..., "--aliases", "-a", help="Comma-separated list of pod aliases."
    ),
    command: str = typer.Argument(..., help="Shell command to execute on all pods."),
    timeout: float = typer.Option(60.0, "--timeout", "-T", help="Timeout in seconds."),
    check: bool = typer.Option(False, "--check", help="Raise error on non-zero exit code."),
    insecure: bool = typer.Option(False, "--insecure", "-k", help="Skip TLS certificate verification."),
    api_url: str | None = typer.Option(None, "--api-url", "-u", envvar="PODWRANGLER_API_URL"),
):
    """Run a shell command on multiple pods in parallel."""
    alias_list = [a.strip() for a in aliases.split(",") if a.strip()]
    if not alias_list:
        output.error("No aliases provided.")
        raise typer.Exit(1)
    try:
        if insecure:
            for a in alias_list:
                client.update_pod(a, {"insecure": True}, base_url=api_url)
        with output.console.status(f"Running on {len(alias_list)} pod(s)…", spinner="dots"):
            data = client.exec_multi(
                alias_list, command, timeout=timeout, check=check, base_url=api_url
            )
        output.multi_command_results(data)
        if data.get("errors"):
            raise typer.Exit(1)
    except RuntimeError as exc:
        output.error(str(exc))
        raise typer.Exit(1)


@app.command("history")
def history(
    alias: str | None = typer.Argument(None, help="Filter history by pod alias (omit for all)."),
    api_url: str | None = typer.Option(None, "--api-url", "-u", envvar="PODWRANGLER_API_URL"),
):
    """Show command execution history."""
    try:
        records = client.list_commands(alias=alias, base_url=api_url)
        output.commands_table(records)
    except RuntimeError as exc:
        output.error(str(exc))
        raise typer.Exit(1)
