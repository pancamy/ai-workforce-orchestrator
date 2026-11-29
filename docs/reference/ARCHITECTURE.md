# Architecture

- **CLI** (`workforce.cli`): Typer commands and Rich reports; reads config and constructs injected services.
- **Provider** (`workforce.llm`): Ollama-backed model provider, availability checks, strict JSON parsing. Provider protocol allows deterministic test doubles in tests.
- **Director / employees**: Director plans a maximum of five dependency-ordered tasks. Eleven distinct role definitions have scoped tool capabilities and identity-specific instructions. Agents perform bounded observe/act loops and report tool evidence.
- **Orchestrator** (`workforce.graph`): LangGraph plans and executes work, records review and QA stages, and produces a report. Tasks run sequentially under the concurrency limit of one by default. Dependencies are checked before assignment. Review and QA are performed inline; the graph's review and QA nodes primarily record stage events rather than running independent agents.
- **Tools** (`workforce.tools`): workspace path confinement, bounded reads/writes, pytest-only test execution, and restricted Git commands. There is no general shell tool.
- **Isolation** (`workforce.git_worktree`): one task-scoped `workforce/<id>` worktree branch. The repository's checked-out branch is not edited by agents. Worktrees are intentionally retained for human review; no merge/delete operation exists.
- **State** (`workforce.database`): SQLite task, message, approval, and event history, persisted across process restarts.
- **Connector**: project path and capabilities are user-configured; target files are not included in the Workforce and never discovered implicitly.

## Flow

A user objective is sent to the Director model. Validated task plans become persistent records. Each task is assigned to its employee, which receives a bounded set of allowed tools. Review and QA are carried out inline, with QA invoking pytest in the task worktree. Only a task with reviewer approval and successful test evidence is marked completed. Failures are retained and surfaced; the system does not report fabricated success.
