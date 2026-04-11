"""Rich output helpers shared across CLI commands."""

from __future__ import annotations

from typing import Any

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

console = Console()
err_console = Console(stderr=True)


# ── generic helpers ───────────────────────────────────────────────────────────


def success(msg: str) -> None:
    console.print(f"[bold green]✔[/] {msg}")


def error(msg: str) -> None:
    err_console.print(f"[bold red]✘[/] {msg}")


def warn(msg: str) -> None:
    console.print(f"[bold yellow]⚠[/] {msg}")


def info(msg: str) -> None:
    console.print(f"[dim]{msg}[/dim]")


# ── pod table ─────────────────────────────────────────────────────────────────


def pods_table(pods: list[dict[str, Any]]) -> None:
    if not pods:
        warn("No pods registered.")
        return
    t = Table(title="Registered Pods", box=box.ROUNDED, show_lines=True)
    t.add_column("Alias", style="bold cyan", no_wrap=True)
    t.add_column("Provider", style="magenta")
    t.add_column("URL", overflow="fold")
    t.add_column("Namespace", style="dim")
    t.add_column("Created", style="dim")
    for p in pods:
        t.add_row(
            p["alias"],
            p["provider_name"],
            p["url"],
            p.get("namespace") or "—",
            _fmt_dt(p.get("created_at")),
        )
    console.print(t)


def pod_detail(pod: dict[str, Any]) -> None:
    lines = [
        f"[bold]Alias:[/]      {pod['alias']}",
        f"[bold]Provider:[/]   {pod['provider_name']}",
        f"[bold]URL:[/]        {pod['url']}",
        f"[bold]Namespace:[/]  {pod.get('namespace') or '—'}",
        f"[bold]ID:[/]         {pod['id']}",
        f"[bold]Created:[/]    {_fmt_dt(pod.get('created_at'))}",
        f"[bold]Updated:[/]    {_fmt_dt(pod.get('updated_at'))}",
    ]
    console.print(Panel("\n".join(lines), title=f"Pod — {pod['alias']}", border_style="cyan"))


# ── command result helpers ────────────────────────────────────────────────────


def command_result(result: dict[str, Any]) -> None:
    status_color = "green" if result.get("succeeded") else "red"
    status_icon = "✔" if result.get("succeeded") else "✘"
    header = (
        f"[{status_color}]{status_icon}[/] "
        f"[bold]{result['pod_alias']}[/] — exit [bold]{result.get('exit_code')}[/]  "
        f"[dim]{_fmt_dt(result.get('executed_at'))}[/dim]"
    )
    output = result.get("output", "").rstrip()
    body = (
        Syntax(output, "bash", theme="monokai", word_wrap=True)
        if output
        else "[dim](no output)[/dim]"
    )
    console.print(Panel(body, title=header, border_style=status_color))


def multi_command_results(data: dict[str, Any]) -> None:
    for r in data.get("results", []):
        command_result(r)
    for e in data.get("errors", []):
        error(f"[bold]{e['pod_alias']}[/] — {e['error']}")


# ── command history table ─────────────────────────────────────────────────────


def commands_table(records: list[dict[str, Any]]) -> None:
    if not records:
        warn("No command history found.")
        return
    t = Table(title="Command History", box=box.ROUNDED, show_lines=True)
    t.add_column("Pod", style="cyan", no_wrap=True)
    t.add_column("Command", overflow="fold")
    t.add_column("Exit", justify="right")
    t.add_column("OK", justify="center")
    t.add_column("Executed", style="dim")
    for r in records:
        ok = "[green]✔[/]" if r.get("succeeded") else "[red]✘[/]"
        t.add_row(
            r["pod_alias"],
            r["command"],
            str(r.get("exit_code") if r.get("exit_code") is not None else "—"),
            ok,
            _fmt_dt(r.get("executed_at")),
        )
    console.print(t)


# ── internal ──────────────────────────────────────────────────────────────────


def _fmt_dt(value: str | None) -> str:
    if not value:
        return "—"
    # Trim microseconds for readability
    return value[:19].replace("T", " ")
