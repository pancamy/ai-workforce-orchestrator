from __future__ import annotations

from pathlib import Path

import typer
from pydantic import TypeAdapter
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from workforce import __version__
from workforce.config import WorkforceConfig
from workforce.connector import ProjectConnector
from workforce.database import Database
from workforce.director import Director
from workforce.employees import EMPLOYEES
from workforce.graph import WorkforceGraph
from workforce.hardware import detect_hardware
from workforce.llm import OllamaProvider
from workforce.schemas import TaskStatus

app = typer.Typer(name="workforce", help="Local autonomous AI software workforce", no_args_is_help=True)
console = Console()


def services() -> tuple[WorkforceConfig, Database, OllamaProvider]:
    config = WorkforceConfig.load()
    return config, Database(config.state_dir / "workforce.sqlite3"), OllamaProvider(
        config.ollama_base_url, config.ollama_model,
        context_tokens=config.ollama_context_tokens, output_tokens=config.ollama_output_tokens,
        max_input_bytes=config.ollama_max_input_bytes, max_output_bytes=config.ollama_max_output_bytes)


def require_project(config: WorkforceConfig) -> Path:
    if config.project_path is None:
        raise typer.BadParameter("Set project_path with `workforce config set project_path /absolute/path` first")
    path = config.project_path.expanduser().resolve(strict=True)
    if not path.is_dir() or not (path / ".git").exists():
        raise typer.BadParameter("Configured project_path must be a Git repository")
    return path


@app.command()
def start() -> None:
    """Check readiness and initialize persistent local state."""
    _config, db, model = services()
    ready, detail = model.available()
    console.print(Panel(f"Local AI Workforce {__version__}\nState: {db.path}\nModel: {detail}", title="Readiness"))
    if not ready:
        raise typer.Exit(1)


@app.command()
def status() -> None:
    config, db, model = services()
    ready, detail = model.available()
    table = Table(title="Workforce status")
    table.add_column("Component"); table.add_column("Status")
    table.add_row("Model", "ready" if ready else "unavailable")
    table.add_row("Details", detail)
    table.add_row("Project", str(config.project_path or "not configured"))
    table.add_row("Pending tasks", str(sum(t.status in (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.REVIEW) for t in db.list_tasks())))
    table.add_row("Approval requests", str(len(db.pending_approvals())))
    console.print(table)


@app.command()
def employees() -> None:
    table = Table(title="AI Workforce employees")
    table.add_column("Identity"); table.add_column("Role"); table.add_column("Tool access")
    for employee in EMPLOYEES.values():
        table.add_row(employee.id, employee.title, ", ".join(employee.tools))
    console.print(table)


@app.command()
def tasks() -> None:
    _, db, _ = services()
    table = Table(title="Persistent tasks")
    table.add_column("ID", style="cyan"); table.add_column("Status"); table.add_column("Role"); table.add_column("Title")
    for task in db.list_tasks():
        table.add_row(task.id, str(task.status), task.role, task.title)
    console.print(table)


@app.command()
def health() -> None:
    """Check local inference availability, state storage, and detected resources."""
    cfg, db, model = services()
    hardware = detect_hardware()
    ready, detail = model.available()
    console.print(f"Model: {detail}")
    console.print(f"State database: {db.path}")
    console.print(f"Memory: {hardware.memory_bytes or 'unknown'} bytes; CPUs: {hardware.cpu_count or 'unknown'}")
    console.print(f"Configured concurrency: {cfg.max_concurrency}; actual workflow concurrency: 1")
    if not ready:
        raise typer.Exit(1)


@app.command()
def run(objective: str = typer.Argument(..., help="Software maintenance objective")) -> None:
    config, db, model = services()
    require_project(config)
    ready, detail = model.available()
    if not ready:
        console.print(f"[red]Cannot run: {detail}[/red]")
        raise typer.Exit(1)
    if not config.allow_write:
        console.print("[yellow]Read-only by default. Configure allow_write=true to permit changes.[/yellow]")
    try:
        connector = ProjectConnector(config, config.state_dir / "worktrees")
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    graph = WorkforceGraph(Director(model), model, connector, db,
                           config.state_dir / "worktrees", config.max_agent_steps, config.max_revisions)
    try:
        result = graph.invoke(objective)
    except Exception as exc:
        db.event("workflow_error", {"error": str(exc)})
        console.print(f"[red]Workflow failed: {exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(Panel(result.get("report", "No report produced"), title="Run report"))


@app.command()
def approve(task_id: str = typer.Argument(..., help="Task ID with pending approval")) -> None:
    _, db, _ = services()
    task = db.get_task(task_id)
    if task is None:
        raise typer.BadParameter("Unknown task ID")
    approvals = [approval for approval in db.pending_approvals() if approval["task_id"] == task_id]
    if not approvals:
        raise typer.BadParameter("No pending approval exists for this task")
    for approval in approvals:
        db.decide_approval(approval["id"], "approved")
    db.event("human_approval", {"decision": "approved", "approval_ids": [a["id"] for a in approvals]}, task_id)
    # Acceptance of a manual check is not evidence that the automated workflow passed QA.
    task.status = TaskStatus.FAILED
    task.error = "Manual verification accepted; automated QA was not run and completion is unverified"
    db.save_task(task)
    console.print(f"Recorded manual acceptance for {task_id}; automated completion remains unverified. No merge was performed.")


@app.command()
def reject(task_id: str = typer.Argument(..., help="Task ID to reject")) -> None:
    _, db, _ = services()
    task = db.get_task(task_id)
    if task is None:
        raise typer.BadParameter("Unknown task ID")
    task.status = TaskStatus.REJECTED
    db.save_task(task)
    for approval in [item for item in db.pending_approvals() if item["task_id"] == task_id]:
        db.decide_approval(approval["id"], "rejected")
    db.event("human_rejection", {"decision": "rejected"}, task_id)
    console.print(f"Rejected task {task_id}.")


@app.command()
def report() -> None:
    _, db, _ = services()
    events = db.recent_events()
    if not events:
        console.print("No execution events recorded.")
        return
    table = Table(title="Recent workforce events")
    table.add_column("When"); table.add_column("Task"); table.add_column("Event"); table.add_column("Details")
    for event in reversed(events):
        table.add_row(event["created_at"], (event["task_id"] or "-")[:8], event["kind"], event["details"][:160])
    console.print(table)


@app.command()
def config(action: str = typer.Argument("show"), key: str | None = typer.Argument(None), value: str | None = typer.Argument(None)) -> None:
    """Show configuration, or set a field: workforce config set KEY VALUE."""
    cfg = WorkforceConfig.load()
    if action == "show":
        for field_name, field_value in cfg.model_dump(mode="json").items():
            console.print(f"{field_name} = {field_value}")
        return
    if action != "set" or key is None or value is None:
        raise typer.BadParameter("Use `workforce config` or `workforce config set KEY VALUE`")
    allowed = set(WorkforceConfig.model_fields)
    if key not in allowed:
        raise typer.BadParameter(f"Unknown config field. Allowed: {', '.join(sorted(allowed))}")
    current = cfg.model_dump()
    field = WorkforceConfig.model_fields[key]
    try:
        parsed = TypeAdapter(field.annotation).validate_python(value)
    except (TypeError, ValueError):
        parsed = value
    current[key] = parsed
    updated = WorkforceConfig.model_validate(current)
    console.print(f"Saved {updated.save()}")


@app.command()
def stop() -> None:
    """Stop is a no-op for the synchronous CLI; no background worker is launched."""
    console.print("No background workforce process is running. Active CLI runs cannot be stopped from another invocation.")


if __name__ == "__main__":
    app()
