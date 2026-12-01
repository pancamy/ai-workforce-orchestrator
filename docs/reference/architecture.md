# Architecture

- **CLI** (`workforce.cli`): Typer commands and Rich reports; reads config and constructs injected services.
- **Provider** (`workforce.core.llm`): Ollama-backed model provider, availability checks, strict JSON parsing. Provider protocol allows deterministic test doubles in tests.
- **Director / employees**: Director plans a maximum of five dependency-ordered tasks. Eleven distinct role definitions have scoped tool capabilities and identity-specific instructions. Agents perform bounded observe/act loops and report tool evidence.
- **Orchestrator** (`workforce.orchestration.graph`): LangGraph plans and executes work, runs pytest in the sandbox before code review, commits only after both QA and review pass, and produces a report. Tasks run sequentially. A focused plan may be consolidated into one implementation task because independent review/QA already run in the workflow.
- **Tools** (`workforce.execution.tools`): descriptor-relative direct reads/writes on a private sanitized task snapshot, bounded file access, plus allowlisted Git/pytest actions forwarded to the container.
- **Sandbox workspace** (`workforce.execution.sandbox_workspace`): bounded snapshot archive transfer; validated archive import; fixed Git/pytest supervisor; digest-pinned local Docker image; `network=none`, non-root UID, read-only container root and bounded tmpfs/resources. Original source `.git` is not copied. The source checkout is not bind-mounted.
- **Isolation gate** (`workforce.core.isolation`): requires an immutable digest reference. Graph preflight checks image/runtime before Director planning. This is a practical container defense-in-depth boundary, not a formal or independently audited security guarantee.
- **State** (`workforce.persistence.database`): PostgreSQL in a localhost-only Docker container stores tasks, messages, approvals, events, run locks/cancellation, full checkpoint records, reports, project learning and verified training examples. Existing SQLite state is imported once and retained as a backup. Manual abandonment releases a stale lock; workflow resume is not implemented.
- **Connector**: project path and capabilities are user-configured; target files are not included in the Workforce and never discovered implicitly.

The package groups configuration, contracts, employees, model providers and isolation in `workforce.core`; state and conversation in `workforce.persistence`; execution and tools in `workforce.execution`; snapshots, Git, publishing and investigation in `workforce.repository`; agents, planning, connectors and graph coordination in `workforce.orchestration`; and model training in `workforce.training`. The CLI remains at `workforce.cli`.

Python integrations using the former flat module paths must update their imports to these packages; for example, `workforce.config` is now `workforce.core.config` and `workforce.agent` is now `workforce.orchestration.agent`. The old module paths are not aliases. The `workforce` command and `workforce.cli` entry point are unchanged.

## Flow

The flow snapshots the configured source into a private state directory, initializes task-local Git metadata, and creates sequential `workforce/<UUID>` branches inside that clone. Agent file tools operate only on the private snapshot. Git/test operations transfer the workspace to a networkless Docker tmpfs container; validated output is atomically imported. The workflow runs QA, reviews the diff together with QA evidence, and commits only to task branches after approval. No operation merges or pushes. This workflow passed one live disposable bug-fix run; independent security certification remains outstanding.
