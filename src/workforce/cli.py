from __future__ import annotations

import json
import os
import subprocess
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import typer
from pydantic import TypeAdapter, ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from workforce import __version__
from workforce.core import isolation
from workforce.core.config import WorkforceConfig
from workforce.core.employees import EMPLOYEES
from workforce.core.hardware import detect_hardware
from workforce.core.llm import OllamaProvider
from workforce.core.schemas import TaskStatus, WorkflowStatus, utc_now
from workforce.execution.direct_executor import DirectCheckoutBranches
from workforce.execution.sandbox_lab import SandboxLabError, run_python
from workforce.execution.sandbox_workspace import SandboxWorkspace, SandboxWorkspaceError
from workforce.orchestration.connector import ProjectConnector
from workforce.orchestration.director import Director
from workforce.orchestration.graph import WorkforceGraph
from workforce.persistence.checkpoints import CheckpointError, RepositoryCheckpoints
from workforce.persistence.conversation import (
    ConversationalIntelligence,
    IntentCategory,
    format_conversation_context,
)
from workforce.persistence.database import Database, RunAlreadyActive
from workforce.training.model_training import ModelTrainer, ModelTrainingError

app = typer.Typer(name="workforce", help="Local autonomous AI software workforce", no_args_is_help=True)
console = Console()


def services() -> tuple[WorkforceConfig, Database, OllamaProvider]:
    config = WorkforceConfig.load()
    try:
        database = Database(config.database_url, legacy_sqlite_path=config.state_dir / "workforce.sqlite3")
    except Exception as exc:
        console.print(
            "[red]PostgreSQL is unavailable or its schema could not initialize. Start it with "
            "`docker compose up -d postgres` and check WORKFORCE_DATABASE_URL "
            f"({type(exc).__name__}).[/red]"
        )
        raise typer.Exit(1) from exc
    return config, database, OllamaProvider(
        config.ollama_base_url, config.ollama_model,
        context_tokens=config.ollama_context_tokens, output_tokens=config.ollama_output_tokens,
        max_input_bytes=config.ollama_max_input_bytes, max_output_bytes=config.ollama_max_output_bytes,
        num_threads=config.ollama_num_threads)


def _confirm_external_access(action: str, details: object) -> bool:
    """Ask separately for each host operation that could make external requests."""
    if action == "host_command":
        console.print(
            "NETWORK ACCESS REQUEST: this host command may download files or contact external services. "
            "Approval applies only to this command.",
            markup=False,
        )
        console.print(Text("Requested argv: " + json.dumps(details, ensure_ascii=False)))
    else:
        console.print(
            "NETWORK ACCESS REQUEST: host tests may download dependencies or contact external services. "
            "Approval applies only to this test operation.",
            markup=False,
        )
        console.print(Text(f"Requested test target: {details}"))
    return typer.confirm("Allow this operation to run on the host?", default=False)


def sandbox_runtime_status(image: str | None) -> tuple[bool, str]:
    try:
        configured = isolation.require_isolated_execution(image)
        runtime = SandboxWorkspace(configured, timeout=20).verify_runtime()
        return True, f"{configured} ({runtime['git']}, pytest available, uid 65534)"
    except (PermissionError, SandboxWorkspaceError, ValueError) as exc:
        return False, str(exc)


def require_project(config: WorkforceConfig) -> Path:
    if config.project_path is None:
        raise typer.BadParameter("Set project_path with `workforce config set project_path /absolute/path` first")
    try:
        path = config.project_path.expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise typer.BadParameter(f"Cannot access configured project_path: {exc}") from exc
    if not path.is_dir() or not (path / ".git").exists():
        raise typer.BadParameter("Configured project_path must be a Git repository")
    return path


def configured_project_path(config: WorkforceConfig) -> Path:
    """Resolve the explicit project directory without requiring Git initialization yet."""
    if config.project_path is None:
        raise typer.BadParameter("Set project_path with `workforce config set project_path /absolute/path` first")
    try:
        path = config.project_path.expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise typer.BadParameter(f"Cannot access configured project_path: {exc}") from exc
    if not path.is_dir():
        raise typer.BadParameter("Configured project_path must be a directory")
    return path


def initialize_empty_project_repository(project: Path) -> None:
    """Initialize an empty project directory and a local baseline commit, never a non-empty tree."""
    if (project / ".git").exists():
        return
    try:
        entries = list(project.iterdir())
    except OSError as exc:
        raise typer.BadParameter(f"Cannot inspect configured project_path: {exc}") from exc
    if entries:
        raise typer.BadParameter(
            "Configured project_path is not a Git repository and is not empty. "
            "Initialize Git yourself or configure a Git repository; Workforce will not adopt existing files."
        )
    init = subprocess.run(
        ["git", "-C", str(project), "init", "--quiet", "--initial-branch=main", "--template=/dev/null"],
        cwd=project, stdin=subprocess.DEVNULL, capture_output=True, check=False, shell=False,
    )
    if init.returncode != 0:
        detail = init.stderr.decode("utf-8", "replace")[:500]
        raise typer.BadParameter(f"Could not initialize the approved empty project repository: {detail}")
    commit = subprocess.run(
        ["git", "-C", str(project), "-c", "core.hooksPath=/dev/null",
         "-c", "user.name=Workforce", "-c", "user.email=workforce@localhost",
         "commit", "--allow-empty", "--quiet", "-m", "Workforce project baseline"],
        cwd=project, stdin=subprocess.DEVNULL, capture_output=True, check=False, shell=False,
    )
    if commit.returncode != 0:
        detail = commit.stderr.decode("utf-8", "replace")[:500]
        raise typer.BadParameter(f"Could not create the approved empty project baseline commit: {detail}")


def _conversation_project_root(config: WorkforceConfig) -> str | None:
    """Use a canonical configured path as the strict boundary between project memories."""
    if config.project_path is None:
        return None
    try:
        return str(config.project_path.expanduser().resolve())
    except (OSError, RuntimeError):
        return str(config.project_path.expanduser().absolute())


def _conversation_context(db: Database, thread: dict | None) -> str:
    if thread is None:
        return ""
    turns = db.conversation_turns(thread["id"], limit=16)
    return format_conversation_context(str(thread.get("summary", "")), turns)


def _run_test_only_request(
    objective: str,
    config: WorkforceConfig,
    db: Database,
    project: Path,
    thread: dict | None,
    conversation_context: str,
    intelligence: ConversationalIntelligence,
    test_target: str | None,
) -> None:
    """Run only the fixed pytest operation; never plan or invoke a coding agent."""
    warning = (
        "HOST CODE EXECUTION: pytest will run project-controlled code directly on this machine "
        "with your user privileges. Tests may change repository files, access files or credentials "
        "available to your account, use the network, or start processes. Workforce will not roll back "
        "these effects."
    )
    if not config.allow_tests:
        warning += " allow_tests is disabled; y approves only this invocation and does not change configuration."
    console.print(warning, markup=False)
    if not typer.confirm("Allow the requested test run directly on the host?", default=False):
        console.print("Test execution was not approved; no workflow run was created.")
        return
    conversation_thread = thread or db.create_conversation(str(project.resolve()))
    try:
        run_state, owner_token = db.acquire_run(objective)
    except RunAlreadyActive as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    terminal_status = WorkflowStatus.FAILED
    report_text: str | None = None
    error: str | None = None
    user_saved = False
    assistant_saved = False
    response_text: str | None = None
    try:
        db.add_conversation_turn(conversation_thread["id"], "user", objective,
                                 intent=IntentCategory.TESTING.value, run_id=run_state.id)
        user_saved = True
        console.print(f"Run ID: {run_state.id}")
        console.print("TEST-ONLY HOST EXECUTION: Workforce will not plan or modify source files.", markup=False)
        checkout = DirectCheckoutBranches(project, create_branch=False)
        checkout.preflight()
        execution = checkout.executor
        if execution is None:
            raise RuntimeError("The direct-checkout pytest executor could not be initialized")
        result = execution.run(project, "pytest", target=test_target or ".")
        output = (result.stdout + (b"\n" + result.stderr if result.stderr else b"")).decode(
            "utf-8", "replace").strip()
        passed = result.exit_code == 0 and not result.timed_out
        status_text = "PASSED" if passed else "FAILED"
        detail = output[-12_000:] or "pytest returned no output"
        report_text = (f"Test-only execution: {status_text}\n"
                       f"Target: {test_target or '.'}\n"
                       f"Exit code: {result.exit_code}\n"
                       f"Timed out: {'yes' if result.timed_out else 'no'}\n\n{detail}")
        terminal_status = WorkflowStatus.COMPLETED if passed else WorkflowStatus.FAILED
        error = None if passed else "pytest reported failures or timed out"
        response_text = intelligence.respond(objective, conversation_context, evidence=report_text)
        db.add_conversation_turn(conversation_thread["id"], "assistant", response_text,
                                 intent=IntentCategory.TESTING.value, run_id=run_state.id)
        assistant_saved = True
        intelligence.maybe_summarize(db, conversation_thread["id"])
        console.print(f"\nWorkflow state: {terminal_status}", markup=False)
        console.print(f"Conversation ID: {conversation_thread['id']}", markup=False)
        console.print(Panel(response_text, title="Response"))
        if not passed:
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as exc:
        terminal_status = WorkflowStatus.FAILED
        error = f"{type(exc).__name__}: {exc}"
        report_text = report_text or f"Test-only execution failed: {error}"
        console.print(f"[red]Test execution failed: {type(exc).__name__}: {exc}[/red]")
        raise typer.Exit(1) from exc
    finally:
        if user_saved and not assistant_saved:
            response_text = response_text or intelligence.respond(
                objective, conversation_context,
                evidence=report_text or ("Test execution did not produce results. " + (error or "")),
            )
            try:
                db.add_conversation_turn(conversation_thread["id"], "assistant", response_text,
                                         intent=IntentCategory.TESTING.value, run_id=run_state.id)
                intelligence.maybe_summarize(db, conversation_thread["id"])
            except Exception as exc:  # noqa: BLE001 - preserve run finalization on memory errors
                console.print(f"[yellow]Conversation history could not be updated: {type(exc).__name__}[/yellow]")
        db.finalize_run(run_state.id, owner_token, terminal_status, report=report_text, error=error)


@app.command()
def start() -> None:
    """Check readiness and initialize persistent local state."""
    config, db, model = services()
    ready, detail = model.available()
    sandbox_ready, sandbox_detail = (
        sandbox_runtime_status(config.sandbox_image) if config.sandbox_image
        else (True, "not configured; optional unless you run with --sandbox")
    )
    console.print(Panel(
        f"Local AI Workforce {__version__}\nState: {db.display_target}\nModel: {detail}\n"
        f"Sandbox: {sandbox_detail}", title="Readiness"))
    if not ready or not sandbox_ready:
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
    run_state = db.active_run() or db.latest_run()
    if run_state:
        table.add_row("Run ID", run_state.id)
        table.add_row("Run state", str(run_state.status))
        table.add_row("Cancellation requested", "yes" if run_state.cancellation_requested else "no")
    else:
        table.add_row("Run state", "none")
    table.add_row("Pending tasks", str(sum(t.status in (TaskStatus.PENDING, TaskStatus.ACCEPTED,
        TaskStatus.RUNNING, TaskStatus.REVIEW, TaskStatus.APPROVAL) for t in db.list_tasks())))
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
    sandbox_ready, sandbox_detail = (
        sandbox_runtime_status(cfg.sandbox_image) if cfg.sandbox_image
        else (True, "not configured; optional unless you run with --sandbox")
    )
    console.print(f"Model: {detail}")
    console.print(f"Sandbox image: {sandbox_detail}")
    console.print(f"State database: {db.display_target}")
    console.print(f"Memory: {hardware.memory_bytes or 'unknown'} bytes; CPUs: {hardware.cpu_count or 'unknown'}")
    console.print(f"Configured concurrency: {cfg.max_concurrency}; actual workflow concurrency: 1")
    console.print("Sandbox isolation is defense in depth, not a security validation claim.")
    if not ready or not sandbox_ready:
        raise typer.Exit(1)


@app.command("sandbox-check")
def sandbox_check(image: str = typer.Argument(..., help="Trusted local Python image pinned by sha256 digest")) -> None:
    """Run experimental synthetic probes; this does not enable the workforce."""
    probe = '''import json, os, socket
result = {"uid": os.getuid()}
try:
    open("/workforce-sandbox-probe", "w").write("x")
    result["root_write"] = True
except OSError:
    result["root_write"] = False
try:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.connect(("192.0.2.1", 9))
    result["external_route"] = True
except OSError:
    result["external_route"] = False
print(json.dumps(result))
'''
    try:
        result = run_python(probe, image, timeout=20)
        if result.timed_out or result.exit_code != 0 or result.cleanup_error:
            raise SandboxLabError("Container probe failed or cleanup did not complete")
        response = json.loads(result.stdout)
        if response != {"uid": 65534, "root_write": False, "external_route": False}:
            raise SandboxLabError("Container probe did not meet expected restrictions")
    except (SandboxLabError, ValueError, UnicodeDecodeError) as exc:
        console.print(f"[red]Sandbox diagnostic failed: {exc}[/red]")
        raise typer.Exit(1) from exc
    console.print("Experimental probes passed; this is not security validation and does not configure "
                  "the production sandbox image.")


def _render_progress(event: dict) -> None:
    """Print live workflow progress without exposing source file contents."""
    kind = event.get("event")
    task = str(event.get("task", event.get("title", "")))
    role = str(event.get("role", event.get("employee", "")))

    def role_label(role_id: str) -> str:
        employee = EMPLOYEES.get(role_id)
        return f"{role_id} — {employee.title}" if employee else role_id

    if kind == "plan_started":
        console.print("\n[Planning] Director is preparing the task plan.", markup=False)
    elif kind == "plan_fallback":
        console.print(
            "[Planning] Model plan format was invalid after retries; using one conservative task "
            f"with the original objective. Validation error: {event.get('reason', '')}",
            markup=False,
        )
    elif kind == "plan_ready":
        console.print("\n[Plan] Proposed task breakdown:", markup=False)
        table = Table(show_header=True, header_style="bold")
        table.add_column("#", width=3)
        table.add_column("Task")
        table.add_column("Assigned role")
        table.add_column("Plan")
        table.add_column("Dependencies")
        for index, item in enumerate(event.get("tasks", []), start=1):
            dependencies = ", ".join(str(value) for value in item.get("dependencies", [])) or "none"
            table.add_row(str(index), Text(str(item.get("title", ""))),
                          Text(role_label(str(item.get("role", "")))),
                          Text(str(item.get("description", ""))),
                          Text(dependencies))
        console.print(table)
    elif kind == "task_started":
        position = f"{event.get('task_index')}/{event.get('total_tasks')}"
        console.print(f"\n[Task {position}] {role_label(role)} assigned: {task}", markup=False)
        console.print(f"  Branch: {event.get('branch', 'not available')}", markup=False)
        if event.get("dependencies"):
            console.print(f"  Depends on: {', '.join(map(str, event['dependencies']))}", markup=False)
    elif kind == "attempt_started":
        console.print(f"  [Attempt {event.get('attempt')}/{event.get('max_attempts')}] "
                  f"{role_label(role)} working.",
                      markup=False)
    elif kind == "agent_step":
        limit = event.get("max_steps") or "unlimited"
        console.print(f"    [{role_label(role)}] step {event.get('step')}/{limit}: "
                  "requesting next action.", markup=False)
    elif kind == "tool_started":
        arguments = event.get("arguments", {})
        suffix = f" {arguments}" if arguments else ""
        console.print(f"    [{role_label(role)}] -> {event.get('tool')}{suffix}", markup=False)
    elif kind == "tool_finished":
        status = "OK" if event.get("ok") else "FAILED"
        console.print(f"    [{role_label(role)}] <- {event.get('tool')}: {status}", markup=False)
        if event.get("result"):
            console.print(Text("      " + str(event["result"])))
    elif kind == "tool_denied" or kind == "tool_blocked":
        console.print(f"    [{role_label(role)}] {event.get('tool')} blocked: "
                  f"{event.get('reason', '')}", markup=False)
    elif kind == "agent_result":
        changed = ", ".join(event.get("files_changed", [])) or "none"
        console.print(f"  Agent result ({event.get('status')}); files changed: {changed}", markup=False)
        if event.get("summary"):
            console.print(Text(f"    {event['summary']}"))
    elif kind == "consultation_routed":
        console.print(
            f"  [Discussion {event.get('consultation')}/{event.get('limit')}] "
            f"{role_label(str(event.get('employee', '')))} asks "
            f"{role_label(str(event.get('recipient', '')))}: {event.get('question', '')}",
            markup=False,
        )
    elif kind == "consultation_started":
        console.print(f"  [Discussion] {role_label(str(event.get('employee', '')))} is consulting "
                      f"{role_label(str(event.get('recipient', '')))}.", markup=False)
    elif kind == "consultation_finished":
        console.print(f"  [Discussion] {role_label(str(event.get('recipient', '')))} replied "
                      f"({'OK' if event.get('ok') else 'without a verified answer'}).", markup=False)
        if event.get("answer"):
            console.print(Text("    " + str(event["answer"])))
    elif kind == "consultation_rejected":
        console.print(f"  [Discussion] Consultation request rejected: {event.get('reason', '')}", markup=False)
    elif kind == "agent_failed":
        console.print(f"  Agent failed: {event.get('reason', '')}", markup=False)
    elif kind == "diff_ready":
        console.print(f"\n[Changes] {task}:", markup=False)
        if not event.get("has_changes"):
            console.print("  No diff produced.", markup=False)
        else:
            diff = str(event.get("diff", ""))
            console.print(Text(diff[:8000]))
            if event.get("truncated") or len(diff) > 8000:
                console.print("  ... diff truncated for terminal display", markup=False)
    elif kind == "qa_started":
        console.print(f"\n[QA] {role} checking {task}.", markup=False)
    elif kind == "qa_finished":
        console.print(f"[QA] {'PASSED' if event.get('ok') else 'FAILED'}", markup=False)
        if event.get("output"):
            console.print(Text(str(event["output"])))
    elif kind == "review_started":
        console.print(f"\n[Review] {role} reviewing {task}.", markup=False)
    elif kind == "review_finished":
        console.print(f"[Review] {'APPROVED' if event.get('approved') else 'CHANGES REQUIRED'}",
                      markup=False)
        if event.get("findings"):
            console.print(Text(str(event["findings"])))
    elif kind == "revision_requested":
        console.print(f"[Revision] Returning to {role}; attempt {event.get('attempt')}.", markup=False)
    elif kind == "commit_started":
        console.print(f"[Git] Committing verified changes on {event.get('branch')}.", markup=False)
    elif kind == "commit_finished":
        console.print(f"[Git] Commit {'created' if event.get('ok') else 'failed'}.", markup=False)
        if event.get("output"):
            console.print(Text(str(event["output"])))
    elif kind == "task_completed":
        console.print(f"\n[Task {event.get('task_index')}/{event.get('total_tasks')}] COMPLETED: {task}",
                      markup=False)
        branch_note = "active checkout" if event.get("direct_checkout") else "linked worktree"
        console.print(f"  Role: {role_label(role)}; review approved; QA passed; "
                      f"branch: {event.get('branch')} ({branch_note})",
                      markup=False)
    elif kind == "task_failed":
        console.print(f"\n[Task {event.get('task_index')}/{event.get('total_tasks')}] FAILED: {task}",
                      markup=False)
        console.print(Text(f"  Role: {role_label(role)}; {event.get('reason', '')}"))
    elif kind == "source_publish_ready":
        console.print("[Publish] Opt-in enabled. Source tracked worktree is clean; capturing base commit.",
                      markup=False)
    elif kind == "source_branch_published":
        console.print(f"[Publish] Created local branch {event.get('branch')} at {event.get('commit')}.",
                      markup=False)
        console.print("[Publish] Source checkout was not switched, merged, or pushed.", markup=False)
    elif kind == "source_branch_publish_failed":
        console.print(f"[Publish] Branch was not created: {event.get('reason', '')}", markup=False)
    elif kind == "source_branch_not_published":
        console.print(f"[Publish] Not publishing: {event.get('reason', '')}", markup=False)
    elif kind == "direct_worktree_ready":
        console.print(f"[Direct] Linked worktree will start at {event.get('base_commit')}.", markup=False)
        if event.get("source_changes_excluded"):
            console.print("[Direct] Existing tracked edits in the active checkout are left untouched "
                          "and are not included in this branch.", markup=False)
    elif kind == "direct_checkout_ready":
        if event.get("create_branch"):
            console.print(f"[Direct] Will create a new branch from {event.get('base_commit')} in the "
                          f"configured checkout (currently {event.get('current_branch')}).", markup=False)
        else:
            console.print(f"[Direct] Will stay on active branch {event.get('current_branch')} "
                          f"at {event.get('base_commit')}; no new branch requested.", markup=False)
        if event.get("source_changes_present"):
            console.print("[Direct] Existing data/output/sensitive paths are filtered from agent staging; "
                          "review the final git status before using the branch.", markup=False)
    elif kind == "direct_checkout_branch_created":
        console.print(f"[Direct] Created and checked out {event.get('branch')} in the configured repo; "
                      "the active branch has changed.", markup=False)
    elif kind == "checkpoint_created":
        console.print(f"[Checkpoint] Saved {event.get('checkpoint_id')} on {event.get('branch')} "
                      f"at {event.get('head')}. Resume with --resume-checkpoint {event.get('checkpoint_id')}.",
                      markup=False)
    elif kind == "checkpoint_failed":
        console.print(f"[Checkpoint] Could not save repository checkpoint: {event.get('reason', '')}",
                      markup=False)


@app.command()
def run(
    objective: str = typer.Argument(..., help="Software maintenance objective"),
    publish_branch: bool = typer.Option(
        False,
        "--publish-branch",
        help="After all tasks pass QA and review, create a local branch in the configured source repository.",
    ),
    direct_worktree: bool = typer.Option(
        False,
        "--direct-worktree",
        help=("Use a linked worktree in the configured repository and run pytest/Git on the host. "
              "Trusted repositories only; this is not sandboxed."),
    ),
    direct_checkout: bool = typer.Option(
        False,
        "--direct-checkout",
        help="Run in the configured active checkout/branch, without creating a branch or worktree; host is not sandboxed.",
    ),
    sandbox_mode: bool = typer.Option(
        False,
        "--sandbox",
        help="Opt into a disposable Docker snapshot instead of the default active checkout.",
    ),
    dynamic_analysis: bool = typer.Option(
        False,
        "--dynamic-analysis",
          help=("Run detected project tests during investigation. With --sandbox they run in disposable "
              "network-disabled copies; without --sandbox, require allow_tests=true and explicit y/n "
              "confirmation before host execution."),
    ),
    direct_timeout: int = typer.Option(
        600,
        "--direct-timeout",
        min=1,
        max=900,
        help="Per-operation timeout in seconds for host Git/pytest/argv commands in direct mode.",
    ),
    direct_test_target: str | None = typer.Option(
        None,
        "--direct-test-target",
        help="Relative pytest file/directory for automatic QA in direct mode; omit to run the full suite.",
    ),
    resume_checkpoint: str | None = typer.Option(
        None,
        "--resume-checkpoint",
        help="Continue conversation context from a repository checkpoint UUID (direct-checkout mode only).",
    ),
    conversation_id: str | None = typer.Option(
        None,
        "--conversation-id",
        help="Continue a specific persisted conversation thread in the configured project.",
    ),
    new_conversation: bool = typer.Option(
        False,
        "--new-conversation",
        help="Start a separate persisted thread instead of continuing the latest one.",
    ),
) -> None:
    config, db, model = services()
    selected_modes = sum((direct_worktree, direct_checkout, publish_branch, sandbox_mode))
    if selected_modes > 1:
        console.print("[red]Choose only one of --direct-worktree, --direct-checkout, --sandbox, or --publish-branch.[/red]")
        raise typer.Exit(2)
    if selected_modes == 0:
        direct_checkout = True
    direct_mode = direct_worktree or direct_checkout
    if direct_test_target is not None and not direct_mode:
        console.print("[red]--direct-test-target requires --direct-worktree or --direct-checkout.[/red]")
        raise typer.Exit(2)
    if resume_checkpoint is not None and not direct_checkout:
        console.print("[red]--resume-checkpoint requires --direct-checkout.[/red]")
        raise typer.Exit(2)
    if dynamic_analysis and not sandbox_mode and not direct_checkout:
        raise typer.BadParameter(
            "Choose --sandbox for isolated dynamic tests or the configured active checkout "
            "(default/--direct-checkout) for explicitly confirmed host tests"
        )
    if sandbox_mode:
        try:
            isolation.require_isolated_execution(config.sandbox_image)
        except PermissionError as exc:
            console.print(f"[red]Cannot run: {exc}[/red]")
            raise typer.Exit(1) from exc
    if conversation_id and new_conversation:
        raise typer.BadParameter("Choose either --conversation-id or --new-conversation")
    project_scope = _conversation_project_root(config)
    thread = (db.get_conversation(conversation_id, project_scope) if conversation_id
              else None if new_conversation else db.latest_conversation(project_scope))
    if conversation_id and thread is None:
        raise typer.BadParameter("Conversation ID was not found in the configured project scope")
    conversation_context = _conversation_context(db, thread)
    ready, detail = model.available()
    if not ready:
        console.print(f"[red]Cannot run: {detail}[/red]")
        raise typer.Exit(1)
    run_model = model.for_run(config)
    intelligence = ConversationalIntelligence(run_model)
    classification = intelligence.classify(objective, conversation_context)
    intent = classification.category
    if dynamic_analysis and not intelligence.is_investigative(intent):
        raise typer.BadParameter("--dynamic-analysis is only available for repository investigation requests")
    dynamic_analysis_host = dynamic_analysis and not sandbox_mode
    if dynamic_analysis_host:
        require_project(config)
        if not config.allow_tests:
            console.print("[red]Host dynamic analysis requires allow_tests=true in Workforce configuration.[/red]")
            raise typer.Exit(1)
        console.print(
            "HOST CODE EXECUTION WARNING: detected project tests will run in the configured repository "
            "with your user privileges and inherited environment. They may change files, use credentials, "
            "access the network, or start processes. Workforce will not sandbox or automatically roll back "
            "these effects.",
            markup=False,
        )
        if not typer.confirm("Allow these project tests to run directly on the host?", default=False):
            console.print("Dynamic tests were not run; no workflow was started.")
            return
    if intelligence.is_conversational(intent):
        if thread is None:
            thread = db.create_conversation(project_scope)
        db.add_conversation_turn(thread["id"], "user", objective, intent=intent.value)
        response_text = intelligence.respond(objective, conversation_context)
        db.add_conversation_turn(thread["id"], "assistant", response_text, intent=intent.value)
        intelligence.maybe_summarize(db, thread["id"])
        console.print(f"Conversation ID: {thread['id']}", markup=False)
        console.print(Panel(response_text, title="Response"))
        return

    if intent is IntentCategory.TESTING:
        if not direct_checkout:
            raise typer.BadParameter(
                "Test-only requests currently require the configured active checkout; "
                "use the default mode or --direct-checkout"
            )
        project = require_project(config)
        _run_test_only_request(objective, config, db, project, thread, conversation_context,
                               intelligence, direct_test_target)
        return

    read_only_request = (intelligence.is_investigative(intent)
                         or Director.is_read_only_objective(objective))
    execution_config = config
    project: Path | None = None
    if direct_mode:
        project = configured_project_path(config)
        missing_permissions = [name for name, enabled in (
            ("allow_write", config.allow_write), ("allow_git", config.allow_git),
            ("allow_tests", config.allow_tests),
        ) if not enabled and not read_only_request]
        if read_only_request and not config.allow_read:
            missing_permissions.append("allow_read")
        initialize_git = (not (project / ".git").exists() and not read_only_request
                          and not any(project.iterdir()))
        if (not (project / ".git").exists() and not initialize_git):
            require_project(config)
        if missing_permissions or initialize_git:
            grant_text = ", ".join(missing_permissions) if missing_permissions else "none"
            bootstrap_text = (
                " The configured target is empty; this run will initialize a local Git repository "
                "and create an empty baseline commit."
                if initialize_git else ""
            )
            console.print(
                "ONE-RUN HOST PERMISSION REQUEST: this direct mode runs on the configured repository "
                "with your user privileges. Requested capabilities to enable for this invocation only: "
                f"{grant_text}. Test commands may execute project code, modify files, access available "
                "credentials/network, or start processes; Workforce will not roll back host side effects."
                + bootstrap_text,
                markup=False,
            )
            if not typer.confirm("Allow the requested host workflow for this run?", default=False):
                console.print("Run was not approved; no workflow run was created.")
                return
            updates = {name: True for name in missing_permissions}
            if updates:
                execution_config = config.model_copy(update=updates)
            if initialize_git:
                try:
                    initialize_empty_project_repository(project)
                except typer.BadParameter as exc:
                    console.print(f"[red]Cannot initialize project target: {exc}[/red]")
                    raise typer.Exit(1) from exc
        console.print(
            ("READ-ONLY HOST INSPECTION: agents receive read-only tools for this analysis request. "
             "No writes, tests, commands, staging, or commits are allowed."
             if read_only_request else
             "ACTIVE CHECKOUT HOST MODE: task code/tests run with your user privileges. "
             "No Docker isolation; use only a repository you trust."),
            markup=False,
        )
    if project is None:
        project = require_project(config)
    checkpoint_record = None
    if resume_checkpoint is not None:
        try:
            checkpoint_record = RepositoryCheckpoints(project, db).load(resume_checkpoint)
            if checkpoint_record.get("status") != "completed":
                raise CheckpointError("Only completed-task checkpoints can be resumed safely")
        except CheckpointError as exc:
            console.print(f"[red]Cannot resume checkpoint: {exc}[/red]")
            raise typer.Exit(1) from exc
    else:
        try:
            checkpoint_record = RepositoryCheckpoints(project, db).latest()
            if checkpoint_record is not None:
                console.print(
                    f"Loaded recent project context from checkpoint "
                    f"{checkpoint_record.get('checkpoint_id')}; it is context only.",
                    markup=False,
                )
        except (CheckpointError, OSError, ValueError) as exc:
            console.print(f"[yellow]Project context unavailable: {exc}[/yellow]", markup=False)
    if not execution_config.allow_write:
        console.print("[yellow]Read-only by default. Configure allow_write=true to permit changes.[/yellow]")
    try:
        run_state, owner_token = db.acquire_run(objective)
    except RunAlreadyActive as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    terminal_status = WorkflowStatus.FAILED
    report_text = None
    error = None
    conversation_thread = thread
    conversation_user_saved = False
    conversation_assistant_saved = False
    response_text = None
    try:
        if conversation_thread is None:
            conversation_thread = db.create_conversation(str(project.resolve()))
        db.add_conversation_turn(conversation_thread["id"], "user", objective,
                                 intent=intent.value, run_id=run_state.id)
        conversation_user_saved = True
        console.print(f"Run ID: {run_state.id}")
        console.print(f"Objective: {objective}", markup=False)
        try:
            connector = ProjectConnector(
                execution_config,
                execution_config.state_dir / "worktrees",
                external_access_approval=_confirm_external_access,
            )
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        graph = WorkforceGraph(Director(run_model), run_model, connector, db,
                               execution_config.state_dir / "worktrees", execution_config.max_agent_steps,
                               execution_config.max_revisions,
                               _render_progress)
        graph.publish_to_source = publish_branch
        graph.direct_worktree = direct_worktree
        graph.direct_checkout = direct_checkout
        graph.direct_timeout_seconds = direct_timeout
        graph.direct_test_target = direct_test_target
        graph.project_learning_enabled = execution_config.project_learning_enabled
        graph.max_consultations_per_task = execution_config.max_consultations_per_task
        graph.requested_read_only_mode = read_only_request
        graph.dynamic_analysis = dynamic_analysis
        graph.dynamic_analysis_host = dynamic_analysis_host
        graph.conversation_context = conversation_context
        if checkpoint_record is not None:
            if resume_checkpoint is not None:
                graph.resume_checkpoint = checkpoint_record
                graph.resume_context = str(checkpoint_record.get("continuation_context", ""))
            else:
                graph.resume_context = RepositoryCheckpoints.reference_context(checkpoint_record)
            console.print(
                f"Using project context from checkpoint {checkpoint_record.get('checkpoint_id')}.",
                markup=False,
            )
        graph.run_id = run_state.id
        if db.cancellation_requested(run_state.id):
            terminal_status = WorkflowStatus.CANCELLED
            console.print("Cancellation acknowledged before workflow invocation.")
            return
        result = graph.invoke(objective)
        report_text = result.get("report", "No report produced")
        # A graph integration must explicitly acknowledge cancellation; a request
        # arriving too late (or ignored by the graph) is not itself cancellation.
        results = result.get("results")
        valid_results = (isinstance(results, list) and bool(results)
                         and all(isinstance(item, dict) and item.get("status") == "completed"
                                 for item in results))
        terminal_status = (WorkflowStatus.CANCELLED if result.get("cancelled") is True
                           else WorkflowStatus.COMPLETED if valid_results
                           else WorkflowStatus.FAILED)
        console.print(f"\nWorkflow state: {terminal_status}", markup=False)
        response_text = intelligence.respond(
            objective, conversation_context, evidence=report_text,
            evidence_only=intelligence.is_investigative(intent),
        )
        db.add_conversation_turn(conversation_thread["id"], "assistant", response_text,
                     intent=intent.value, run_id=run_state.id)
        conversation_assistant_saved = True
        intelligence.maybe_summarize(db, conversation_thread["id"])
        console.print(f"Conversation ID: {conversation_thread['id']}", markup=False)
        console.print(Panel(response_text, title="Response"))
        if terminal_status == WorkflowStatus.COMPLETED and db.cancellation_requested(run_state.id):
            console.print("Cancellation was requested but not acknowledged by the workflow.")
        if terminal_status == WorkflowStatus.FAILED:
            error = "One or more tasks did not complete successfully"
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as exc:
        terminal_status = WorkflowStatus.FAILED
        error = f"{type(exc).__name__}: {exc}"
        db.event("workflow_error", {"error": str(exc)})
        console.print(f"[red]Workflow failed: {exc}[/red]")
        raise typer.Exit(1) from exc
    except BaseException as exc:
        terminal_status = WorkflowStatus.FAILED
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        if conversation_user_saved and not conversation_assistant_saved and conversation_thread is not None:
            if response_text is None:
                if report_text:
                    response_text = intelligence.respond(
                        objective, conversation_context, evidence=report_text,
                        evidence_only=intelligence.is_investigative(intent),
                    )
                elif terminal_status == WorkflowStatus.CANCELLED:
                    response_text = "Run dibatalkan sebelum menghasilkan temuan; tidak ada hasil yang diverifikasi."
                else:
                    response_text = ("Run tidak selesai. " + (error or "Tidak ada hasil terverifikasi."))[:8_000]
            try:
                db.add_conversation_turn(conversation_thread["id"], "assistant", response_text,
                                         intent=intent.value, run_id=run_state.id)
                intelligence.maybe_summarize(db, conversation_thread["id"])
            except Exception as conversation_error:  # noqa: BLE001 - chat persistence cannot mask run finalization
                console.print(f"[yellow]Conversation history could not be updated: "
                              f"{type(conversation_error).__name__}[/yellow]")
        db.finalize_run(run_state.id, owner_token, terminal_status, report=report_text, error=error)


def _decide_task_approvals(db: Database, task_id: str, decision: str) -> None:
    """Atomically decide pending requests and update the task while no run is active."""
    with closing(db.connect()) as connection, connection:
        connection.lock_workflow_changes()
        if connection.execute("SELECT 1 FROM workflow_runs WHERE status='running'").fetchone():
            raise typer.BadParameter("Cannot decide approvals while a workflow run is active")
        task = connection.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
        if task is None:
            raise typer.BadParameter("Unknown task ID")
        if task["status"] != TaskStatus.APPROVAL:
            raise typer.BadParameter("Task is not awaiting approval")
        approvals = connection.execute(
            "SELECT id, action FROM approvals WHERE task_id=? AND decision='pending'", (task_id,)
        ).fetchall()
        if not approvals:
            raise typer.BadParameter("No pending approval exists for this task")
        if decision == "approved" and any(a["action"] != "manual_qa_verification" for a in approvals):
            raise typer.BadParameter("Only manual QA verification can be accepted by this command")
        connection.execute("UPDATE approvals SET decision=? WHERE task_id=? AND decision='pending'",
                           (decision, task_id))
        status = TaskStatus.FAILED if decision == "approved" else TaskStatus.REJECTED
        error = ("Manual verification accepted; automated QA was not run and completion is unverified"
                 if decision == "approved" else "Manual approval rejected")
        connection.execute("UPDATE tasks SET status=?, error=?, updated_at=? WHERE id=?",
                           (status, error, utc_now().isoformat(), task_id))
        kind = "human_approval" if decision == "approved" else "human_rejection"
        details = {"decision": decision, "approval_ids": [a["id"] for a in approvals]}
        connection.execute("INSERT INTO events(task_id,kind,details) VALUES(?,?,?)",
                           (task_id, kind, json.dumps(details)))


@app.command()
def approve(task_id: str = typer.Argument(..., help="Task ID with pending approval")) -> None:
    _, db, _ = services()
    _decide_task_approvals(db, task_id, "approved")
    console.print(f"Recorded manual acceptance for {task_id}; automated completion remains unverified. No merge was performed.")


@app.command()
def reject(task_id: str = typer.Argument(..., help="Task ID to reject")) -> None:
    _, db, _ = services()
    _decide_task_approvals(db, task_id, "rejected")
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


@app.command("conversations")
def conversations(limit: int = typer.Option(20, min=1, max=100, help="Maximum threads to show.")) -> None:
    """List persisted conversation threads for the currently configured project."""
    config, db, _ = services()
    entries = db.list_conversations(_conversation_project_root(config), limit)
    if not entries:
        console.print("No conversations found for this project scope.")
        return
    table = Table(title="Persisted conversations")
    table.add_column("ID", style="cyan")
    table.add_column("Updated")
    table.add_column("Context summary")
    for entry in entries:
        summary = " ".join(str(entry.get("summary", "")).split())
        table.add_row(str(entry["id"]), str(entry["updated_at"]), summary[:120] or "(not summarized)")
    console.print(table)


@app.command("forget-conversations")
def forget_conversations(
    conversation_id: str | None = typer.Option(None, "--conversation-id", help="Exact thread UUID to erase."),
    all_conversations: bool = typer.Option(False, "--all", help="Erase all threads in this project scope."),
) -> None:
    """Erase conversation history only in the currently configured project scope."""
    if bool(conversation_id) == all_conversations:
        raise typer.BadParameter("Specify exactly one of --conversation-id or --all")
    config, db, _ = services()
    project_scope = _conversation_project_root(config)
    if conversation_id:
        if not db.get_conversation(conversation_id, project_scope):
            raise typer.BadParameter("Conversation ID was not found in the configured project scope")
        if not typer.confirm(f"Permanently erase conversation {conversation_id}?"):
            console.print("No conversation history was erased.")
            return
        erased = int(db.delete_conversation(conversation_id, project_scope))
    else:
        count = len(db.list_conversations(project_scope, limit=100))
        if not count:
            console.print("No conversations found for this project scope.")
            return
        if not typer.confirm(f"Permanently erase {count} conversation(s) in this project scope?"):
            console.print("No conversation history was erased.")
            return
        erased = db.clear_conversations(project_scope)
    console.print(f"Erased {erased} conversation(s) from the configured project scope.")


@app.command("checkpoints")
def checkpoints(limit: int = typer.Option(20, min=1, max=100, help="Maximum checkpoints to show.")) -> None:
    """List repository-local direct-checkout conversation checkpoints."""
    config, db, _ = services()
    project = require_project(config)
    try:
        entries = RepositoryCheckpoints(project, db).list(limit=limit)
    except (CheckpointError, OSError, ValueError) as exc:
        console.print(f"[red]Cannot list checkpoints: {exc}[/red]")
        raise typer.Exit(1) from exc
    if not entries:
        console.print("No repository checkpoints found.")
        return
    console.print("Checkpoint IDs (copy exactly):", markup=False)
    for entry in entries:
        console.print(str(entry.get("checkpoint_id", "")), markup=False, soft_wrap=True)
    table = Table(title="Repository conversation checkpoints")
    table.add_column("ID", style="cyan")
    table.add_column("Created")
    table.add_column("Status")
    table.add_column("Branch")
    table.add_column("Objective")
    for entry in entries:
        table.add_row(str(entry.get("checkpoint_id", "")), str(entry.get("created_at", "")),
                      str(entry.get("status", "")), str(entry.get("branch", "")),
                      str(entry.get("objective", ""))[:80])
    console.print(table)


@app.command("learning")
def learning(
    action: str = typer.Argument("status", help="Use 'status', 'train', or 'forget' for this project."),
    checkpoint_id: str | None = typer.Argument(None, help="Optional checkpoint UUID for manual training."),
) -> None:
    """Show, manually learn from a checkpoint, or forget this project's learning data."""
    config, db, _ = services()
    project = require_project(config)
    if action == "status":
        count = db.project_experience_count(str(project.resolve()))
        training_count = db.model_training_example_count(str(project.resolve()))
        console.print(f"Project learning: {'enabled' if config.project_learning_enabled else 'disabled'}")
        console.print(f"Stored project task examples: {count}")
        console.print(f"Verified model-training examples: {training_count}")
        try:
            has_checkpoint = RepositoryCheckpoints(project, db).latest() is not None
        except (CheckpointError, OSError, ValueError):
            has_checkpoint = False
        console.print(f"Recent checkpoint context: {'available' if has_checkpoint else 'none'}")
        console.print("Examples contain objectives, task descriptions, and bounded result summaries; no diffs or source files.")
        console.print("Automatic learning follows WORKFORCE_AUTO_TRAIN; task examples do not change model weights.")
        return
    if action == "train":
        store = RepositoryCheckpoints(project, db)
        try:
            checkpoint = store.load(checkpoint_id) if checkpoint_id else store.latest()
        except (CheckpointError, OSError, ValueError) as exc:
            console.print(f"[red]Cannot use checkpoint for manual learning: {exc}[/red]")
            raise typer.Exit(1) from exc
        if checkpoint is None:
            console.print("No project checkpoint is available to learn from.")
            raise typer.Exit(1)
        if checkpoint.get("status") != "completed":
            console.print("Only completed checkpoints can be used as verified training references.")
            raise typer.Exit(1)
        objective = str(checkpoint.get("objective", ""))
        imported = 0
        for item in checkpoint.get("tasks", []):
            if not isinstance(item, dict) or not item.get("task_id") or not item.get("title"):
                continue
            task_status = str(item.get("status", "unverified"))
            outcome = "verified" if task_status == "completed" else (
                "failed" if task_status in {"failed", "rejected"} else "unverified")
            db.record_project_experience(
                project_root=str(project.resolve()), task_id=str(item["task_id"]),
                run_id=str(checkpoint.get("run_id") or "") or None,
                employee=str(item.get("role", "project_context")), objective=objective,
                title=str(item["title"]), description=str(item.get("description", item["title"])),
                outcome=outcome, summary=str(item.get("result", "")),
            )
            imported += 1
        console.print(f"Imported {imported} task examples from checkpoint {checkpoint['checkpoint_id']}.")
        console.print("These become contextual references only; Ollama model weights were not modified.")
        return
    if action != "forget":
        raise typer.BadParameter("Use `workforce learning status`, `workforce learning train [CHECKPOINT_ID]`, or `workforce learning forget`")
    removed = db.clear_project_experiences(str(project.resolve()))
    removed_training = db.clear_model_training_examples(str(project.resolve()))
    try:
        removed_checkpoints = RepositoryCheckpoints(project, db).clear()
    except (CheckpointError, OSError, ValueError) as exc:
        console.print(f"[red]Learned examples cleared ({removed}), but checkpoints could not be cleared: {exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"Forgot {removed} learned examples, {removed_training} training examples, "
                  f"{removed_checkpoints} SQLite checkpoints, and project checkpoint files.")


@app.command("model-training")
def model_training(
    action: str = typer.Argument("status", help="status, export, train, evaluate, or promote"),
    min_examples: int = typer.Option(20, "--min-examples", min=1, max=1000,
                                    help="Minimum verified examples required before export."),
    base_model: str | None = typer.Option(None, "--base-model", help="MLX-compatible Hugging Face model or local directory."),
    candidate_id: str | None = typer.Option(None, "--candidate-id", help="Exact candidate UUID for evaluation or promotion."),
    candidate_name: str | None = typer.Option(None, "--candidate-name", help="Ollama name for the candidate."),
    dataset: Path | None = typer.Option(None, "--dataset", help="Directory with train.jsonl and valid.jsonl."),
    iters: int = typer.Option(120, "--iters", min=1),
    batch_size: int = typer.Option(1, "--batch-size", min=1),
    num_layers: int = typer.Option(4, "--num-layers", min=1),
    max_loss_increase: float = typer.Option(0.0, "--max-loss-increase", min=0.0,
                                             help="Maximum absolute test-loss increase vs baseline."),
) -> None:
    """Export examples, train and evaluate MLX candidates, and explicitly promote to Ollama."""
    config, db, _ = services()
    project = require_project(config)
    project_root = str(project.resolve())
    count = db.model_training_example_count(project_root)
    if action == "status":
        console.print(f"Verified fine-tuning examples: {count}")
        console.print(f"Manual dataset export threshold: {min_examples}")
        try:
            candidates = ModelTrainer(project, "unused", "workforce-trained").status()
        except (ModelTrainingError, OSError) as exc:
            raise typer.BadParameter(str(exc)) from exc
        for candidate in candidates:
            console.print(f"Candidate {candidate['candidate_id']}: {candidate['candidate_name']} "
                          f"evaluated={candidate.get('evaluated', False)} "
                          f"passed={candidate.get('evaluation_passed', False)} "
                          f"promoted={candidate.get('promoted', False)}", markup=False)
        console.print("Status does not train or activate model weights.")
        return
    if action in {"train", "evaluate", "promote"}:
        if action == "train" and not base_model:
            raise typer.BadParameter("Training requires --base-model (a Hugging Face model or local MLX directory)")
        if action != "train" and not candidate_id:
            raise typer.BadParameter(f"{action} requires --candidate-id")
        try:
            trainer = ModelTrainer(project, base_model or "unused", "workforce-trained",
                                   iters=iters, batch_size=batch_size, num_layers=num_layers)
            if action == "train":
                RepositoryCheckpoints(project, db).latest()
                result = trainer.train(dataset or project / ".workforce" / "training", candidate_name)
                console.print(f"Trained candidate {result['candidate_id']}: {result['candidate_name']}", markup=False)
                console.print(f"Evaluation split: {result['evaluation_split']}", markup=False)
            elif action == "evaluate":
                result = trainer.evaluate({"candidate_id": candidate_id}, max_loss_increase)
                console.print(f"Baseline loss: {result['baseline_loss']}; candidate loss: {result['candidate_loss']}; "
                              f"passed: {result['evaluation_passed']}; split: {result['evaluation_split']}")
                if not result["evaluation_passed"]:
                    raise typer.Exit(1)
            else:
                candidate = trainer.get(candidate_id or "")
                console.print(f"Ollama create may replace an existing model named {candidate['candidate_name']}.", markup=False)
                typer.confirm("Promote this evaluated candidate?", abort=True)
                result = trainer.promote(candidate)
                console.print(f"Created Ollama model {result['ollama_name']}; configured model unchanged.", markup=False)
        except (CheckpointError, ModelTrainingError, OSError) as exc:
            console.print(f"Model training error: {exc}", markup=False)
            raise typer.Exit(1) from exc
        return
    if action != "export":
        raise typer.BadParameter("Use status, export, train, evaluate, or promote")
    required_examples = max(min_examples, 5)
    if count < required_examples:
        console.print(f"Not enough verified examples: {count}/{required_examples}.")
        raise typer.Exit(1)
    examples = db.model_training_examples(project_root, limit=1000)
    RepositoryCheckpoints(project, db).latest()  # initializes private storage and the local Git exclusion
    private_root = project / ".workforce"
    output_dir = project / ".workforce" / "training"
    private_root.mkdir(mode=0o700, exist_ok=True)
    private_root_info = private_root.lstat()
    if (not private_root.is_dir() or private_root.is_symlink()
            or private_root_info.st_uid != os.geteuid()
            or private_root_info.st_mode & 0o077):
        raise typer.BadParameter("Project .workforce directory must be user-owned and mode 0700")
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory_info = output_dir.lstat()
    if (not output_dir.is_dir() or output_dir.is_symlink()
            or directory_info.st_uid != os.geteuid() or directory_info.st_mode & 0o077):
        raise typer.BadParameter("Training export directory must be user-owned and mode 0700")
    def write_jsonl(filename: str, selected: list[dict]) -> Path:
        output_path = output_dir / filename
        temporary_path = output_dir / f".{filename}.{uuid.uuid4()}.tmp"
        descriptor = os.open(temporary_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                for example in selected:
                    record = {"messages": [
                        {"role": "user", "content": example["prompt"]},
                        {"role": "assistant", "content": example["completion"]},
                    ]}
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, output_path)
            os.chmod(output_path, 0o600)
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise
        return output_path

    split_index = max(1, int(len(examples) * 0.8))
    train_path = write_jsonl("train.jsonl", examples[:split_index])
    valid_path = write_jsonl("valid.jsonl", examples[split_index:])
    console.print(f"Exported {split_index} train and {len(examples) - split_index} validation examples.")
    console.print(f"Train: {train_path}\nValidation: {valid_path}", markup=False)
    console.print("This prepares data only. Train a candidate separately, evaluate it, then explicitly promote it.")


@app.command()
def config(action: str = typer.Argument("show"), key: str | None = typer.Argument(None), value: str | None = typer.Argument(None)) -> None:
    """Show configuration, or set a field: workforce config set KEY VALUE."""
    cfg = WorkforceConfig.load()
    if action == "show":
        for field_name, field_value in cfg.model_dump(mode="json").items():
            if field_name == "database_url":
                parsed = urlsplit(str(field_value))
                host = parsed.hostname or "localhost"
                port = f":{parsed.port}" if parsed.port else ""
                field_value = f"{parsed.scheme}://{host}{port}/{parsed.path.lstrip('/')} (credentials hidden)"
            console.print(f"{field_name} = {field_value}")
        return
    if action != "set" or key is None or value is None:
        raise typer.BadParameter("Use `workforce config` or `workforce config set KEY VALUE`")
    allowed = set(WorkforceConfig.model_fields) - {"database_url"}
    if key not in allowed:
        raise typer.BadParameter(f"Unknown config field. Allowed: {', '.join(sorted(allowed))}")
    current = cfg.model_dump()
    field = WorkforceConfig.model_fields[key]
    try:
        parsed = TypeAdapter(field.annotation).validate_python(value)
    except (TypeError, ValueError):
        parsed = value
    current[key] = parsed
    try:
        updated = WorkforceConfig.model_validate(current)
    except ValidationError as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(f"Saved {updated.save()}")


@app.command()
def stop() -> None:
    """Request cooperative cancellation; blocking operations are not interrupted."""
    _, db, _ = services()
    run_state = db.request_cancellation()
    if run_state is None:
        console.print("No active workflow run.")
        return
    console.print(f"Cancellation requested for run {run_state.id}. "
                  "It must be acknowledged at a cooperative boundary; blocking calls are not interrupted.")


@app.command()
def recover(run_id: str = typer.Argument(..., help="Exact ID of the run to abandon")) -> None:
    """Manually abandon a run only after verifying all its work has stopped."""
    _, db, _ = services()
    run_state = db.active_run()
    if run_state is None or run_state.id != run_id:
        raise typer.BadParameter("That run is not active")
    console.print(f"Run {run_state.id}: recorded PID {run_state.owner_pid} on {run_state.owner_host}. "
                  "PID and host do not prove process identity. Verify the owner and all work "
                  "it started have stopped; otherwise recovery can cause concurrent execution.")
    typer.confirm("Abandon this run and release its lock?", abort=True)
    if not db.abandon_run(run_id):
        console.print("The run is no longer active; no lock was released.")
        raise typer.Exit(1)
    console.print(f"Run {run_id} marked abandoned; its lock was released.")


if __name__ == "__main__":
    app()
